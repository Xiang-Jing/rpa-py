from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import rpa_api.instance as instance_module
from rpa_api.instance import InstanceController, ShutdownMonitor


class FakeProcess:
    def __init__(
        self,
        pid: int,
        executable: Path,
        create_time: float,
        *,
        running: bool = True,
    ) -> None:
        self.pid = pid
        self._executable = executable
        self._create_time = create_time
        self.running = running
        self.terminated = False
        self.killed = False
        self.children_terminated = False

    def exe(self) -> str:
        return str(self._executable)

    def create_time(self) -> float:
        return self._create_time

    def is_running(self) -> bool:
        return self.running

    def children(self, recursive: bool = True) -> list[FakeProcess]:
        return []

    def terminate(self) -> None:
        self.terminated = True
        self.running = False

    def kill(self) -> None:
        self.killed = True
        self.running = False

    def wait(self, timeout: float | None = None) -> int:
        if self.running:
            raise TimeoutError
        return 0


class InstanceControllerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.api_exe = self.root / "app" / "RpaApi.exe"
        self.other_exe = self.root / "other.exe"
        self.api_exe.parent.mkdir(parents=True)
        self.api_exe.touch()
        self.other_exe.touch()
        self.processes: dict[int, FakeProcess] = {
            100: FakeProcess(100, self.api_exe, 10.5),
            101: FakeProcess(101, self.api_exe, 11.0),
        }
        self.controller = InstanceController(
            self.root / "var",
            host="0.0.0.0",
            port=8123,
            version="1.2.3",
            executable=self.api_exe,
            pid=100,
            process_create_time=10.5,
            process_factory=self.processes.__getitem__,
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_acquire_rejects_live_matching_instance(self) -> None:
        first = self.controller.acquire()
        second = InstanceController(
            self.root / "var",
            host="0.0.0.0",
            port=8123,
            version="1.2.3",
            executable=self.api_exe,
            pid=101,
            process_create_time=11.0,
            process_factory=self.processes.__getitem__,
        )

        with self.assertRaisesRegex(RuntimeError, "已经运行"):
            second.acquire()

        self.assertEqual(first.token, self.controller.read_instance().token)

    def test_live_instance_is_rejected_even_if_lock_file_was_removed(self) -> None:
        self.controller.acquire()
        self.controller.lock_path.unlink()
        second = InstanceController(
            self.root / "var",
            host="0.0.0.0",
            port=8123,
            version="1.2.3",
            executable=self.api_exe,
            pid=101,
            process_create_time=11.0,
            process_factory=self.processes.__getitem__,
        )

        with self.assertRaisesRegex(RuntimeError, "已经运行"):
            second.acquire()

        self.assertEqual(100, self.controller.read_instance().pid)

    def test_default_executable_uses_actual_process_image_not_python_launcher(self) -> None:
        controller = InstanceController(
            self.root / "actual-process-var",
            host="127.0.0.1",
            port=8123,
            version="1.2.3",
            pid=100,
            process_create_time=10.5,
            process_factory=self.processes.__getitem__,
        )

        self.assertEqual(self.api_exe.resolve(), controller.executable)

    def test_acquire_replaces_stale_instance_file(self) -> None:
        self.controller.instance_path.parent.mkdir(parents=True)
        self.controller.instance_path.write_text(
            json.dumps(
                {
                    "pid": 999,
                    "process_create_time": 1.0,
                    "executable": str(self.other_exe),
                    "token": "stale-token",
                    "started_at": "2026-07-17T10:00:00+08:00",
                    "host": "127.0.0.1",
                    "port": 8000,
                    "version": "old",
                }
            ),
            encoding="utf-8",
        )

        info = self.controller.acquire()

        self.assertEqual(100, info.pid)
        self.assertNotEqual("stale-token", info.token)

    def test_concurrent_acquire_allows_exactly_one_owner(self) -> None:
        other = InstanceController(
            self.root / "var",
            host="0.0.0.0",
            port=8123,
            version="1.2.3",
            executable=self.api_exe,
            pid=101,
            process_create_time=11.0,
            process_factory=self.processes.__getitem__,
        )
        barrier = threading.Barrier(2)
        original_write = instance_module._write_json_atomic

        def delayed_write(path, value):
            try:
                barrier.wait(timeout=0.2)
            except threading.BrokenBarrierError:
                pass
            original_write(path, value)

        outcomes: list[str] = []

        def acquire(controller: InstanceController) -> None:
            try:
                controller.acquire()
                outcomes.append("acquired")
            except RuntimeError:
                outcomes.append("rejected")

        with patch.object(instance_module, "_write_json_atomic", delayed_write):
            threads = [
                threading.Thread(target=acquire, args=(controller,))
                for controller in (self.controller, other)
            ]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=2)

        self.assertEqual(["acquired", "rejected"], sorted(outcomes))

    def test_stop_writes_token_matched_shutdown_request(self) -> None:
        info = self.controller.acquire()

        result = self.controller.request_stop(grace_seconds=0)

        request = json.loads(
            self.controller.shutdown_request_path.read_text(encoding="utf-8")
        )
        self.assertEqual("requested", result.state)
        self.assertEqual(info.token, request["token"])

    def test_stop_never_targets_reused_pid(self) -> None:
        self.controller.acquire()
        self.processes[100] = FakeProcess(100, self.other_exe, 99.0)

        result = self.controller.request_stop(grace_seconds=0)

        self.assertEqual("stale", result.state)
        self.assertFalse(self.processes[100].terminated)
        self.assertFalse(self.processes[100].killed)

    def test_status_reports_address_version_and_repository_state(self) -> None:
        self.controller.acquire()

        class Repository:
            def service_state(self):
                return "job-123", 4

        status = self.controller.status(repository=Repository())

        self.assertEqual("running", status.state)
        self.assertEqual(100, status.pid)
        self.assertEqual("http://127.0.0.1:8123", status.url)
        self.assertEqual("1.2.3", status.version)
        self.assertEqual("job-123", status.current_job_id)
        self.assertEqual(4, status.queue_length)

    def test_release_removes_only_instance_owned_by_same_token(self) -> None:
        self.controller.acquire()
        original_token = self.controller.token
        payload = json.loads(self.controller.instance_path.read_text(encoding="utf-8"))
        payload["token"] = "replacement"
        self.controller.instance_path.write_text(json.dumps(payload), encoding="utf-8")

        self.controller.release()

        self.assertTrue(self.controller.instance_path.exists())
        self.assertTrue(self.controller.lock_path.exists())
        self.assertEqual(original_token, self.controller.token)

    def test_shutdown_monitor_ignores_wrong_token_and_accepts_owner_token(self) -> None:
        info = self.controller.acquire()
        stopped = threading.Event()
        monitor = ShutdownMonitor(
            self.controller, on_stop=stopped.set, poll_interval=0.01
        )
        monitor.start()
        try:
            self.controller.shutdown_request_path.write_text(
                json.dumps({"token": "wrong"}), encoding="utf-8"
            )
            time.sleep(0.05)
            self.assertFalse(stopped.is_set())
            self.controller.shutdown_request_path.write_text(
                json.dumps({"token": info.token}), encoding="utf-8"
            )
            self.assertTrue(stopped.wait(1))
        finally:
            monitor.stop(1)


if __name__ == "__main__":
    unittest.main()
