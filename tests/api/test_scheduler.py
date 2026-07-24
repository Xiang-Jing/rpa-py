from __future__ import annotations

import tempfile
import threading
import time
import unittest
from pathlib import Path

from rpa_api.config import ApiConfig
from rpa_api.models import ExecutionResult, JobStatus
from rpa_api.repository import JobRepository
from rpa_api.scheduler import ReplayScheduler


class FakeExecutor:
    def __init__(self) -> None:
        self.started_ids: list[str] = []
        self.results: dict[str, ExecutionResult] = {}
        self.wait_for_stop: set[str] = set()
        self.gates: dict[str, threading.Event] = {}
        self.active = 0
        self.max_concurrency = 0
        self._lock = threading.Lock()

    def execute(self, job, stop_reason):
        with self._lock:
            self.started_ids.append(job.id)
            self.active += 1
            self.max_concurrency = max(self.max_concurrency, self.active)
        try:
            gate = self.gates.get(job.id)
            if gate is not None:
                gate.wait(timeout=5)
            if job.id in self.wait_for_stop:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    reason = stop_reason()
                    if reason is not None:
                        return ExecutionResult(0, reason, False)
                    time.sleep(0.01)
                raise AssertionError("scheduler did not expose a stop reason")
            return self.results.get(job.id, ExecutionResult(0, None, False))
        finally:
            with self._lock:
                self.active -= 1


class SchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        self.config = ApiConfig(
            portable_root=Path(__file__).resolve().parents[2],
            config_path=self.root / "config.json",
            host="127.0.0.1",
            port=8000,
            default_script_root=self.scripts,
            allowed_script_roots=(self.scripts,),
            engine_executable=(
                Path(__file__).resolve().parents[2] / "app" / "RpaEngine.exe"
            ),
            data_dir=self.root / "data",
            cancel_grace_seconds=0.2,
            shutdown_grace_seconds=2.0,
            job_timeout_seconds=5,
            max_queue_size=20,
            max_params_rows=20,
            job_retention_days=15,
            log_retention_days=15,
        )
        self.repo = JobRepository(self.root / "jobs.sqlite3")
        self.repo.initialize()
        self.executor = FakeExecutor()
        self.scheduler = ReplayScheduler(
            self.config,
            self.repo,
            self.executor,
            idle_wait_seconds=0.02,
        )
        self.scheduler.start()

    def tearDown(self) -> None:
        if self.scheduler is not None:
            self.scheduler.stop(timeout=2)
        self._temp.cleanup()

    def create_job(self, job_id: str):
        script = self.scripts / job_id / "run.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("def run():\n    return None\n", encoding="utf-8")
        job_dir = self.root / "job-data" / job_id
        job = self.repo.create_job(
            job_id=job_id,
            script_path=script,
            params_rows=None,
            log_path=job_dir / "replay.log",
            control_path=job_dir / "control.json",
            max_queue_size=20,
        )
        self.scheduler.notify()
        return job

    def wait_for_status(self, job_id: str, statuses: set[JobStatus], timeout: float = 5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            job = self.repo.get_job(job_id)
            if job.status in statuses:
                return job
            time.sleep(0.01)
        self.fail(f"job {job_id} did not reach {statuses}")

    def test_scheduler_runs_fifo_with_maximum_concurrency_one(self) -> None:
        jobs = [self.create_job(str(index)) for index in range(3)]

        for job in jobs:
            self.wait_for_status(job.id, {JobStatus.SUCCEEDED})

        self.assertEqual([job.id for job in jobs], self.executor.started_ids)
        self.assertEqual(1, self.executor.max_concurrency)

    def test_scheduler_maps_process_failure_and_timeout(self) -> None:
        self.executor.results["failed"] = ExecutionResult(9, None, False)
        self.executor.results["timeout"] = ExecutionResult(1, "timeout", True)

        self.create_job("failed")
        self.create_job("timeout")

        failed = self.wait_for_status("failed", {JobStatus.FAILED})
        timed_out = self.wait_for_status("timeout", {JobStatus.FAILED})
        self.assertEqual("SCRIPT_FAILED", failed.error_code)
        self.assertEqual(9, failed.exit_code)
        self.assertEqual("JOB_TIMEOUT", timed_out.error_code)

    def test_running_cancel_reaches_executor_and_becomes_cancelled(self) -> None:
        self.executor.wait_for_stop.add("cancel")
        self.create_job("cancel")
        self.wait_for_status("cancel", {JobStatus.RUNNING})

        self.repo.request_cancel("cancel")
        self.scheduler.notify()

        cancelled = self.wait_for_status("cancel", {JobStatus.CANCELLED})
        self.assertEqual(0, cancelled.exit_code)

    def test_script_is_revalidated_after_waiting_in_queue(self) -> None:
        gate = threading.Event()
        self.executor.gates["first"] = gate
        self.create_job("first")
        self.wait_for_status("first", {JobStatus.RUNNING})
        second = self.create_job("second")
        second.script_path.unlink()

        gate.set()

        invalid = self.wait_for_status("second", {JobStatus.FAILED})
        self.assertEqual("SCRIPT_NOT_FOUND", invalid.error_code)
        self.assertNotIn("second", self.executor.started_ids)

    def test_graceful_stop_marks_current_job_interrupted(self) -> None:
        self.executor.wait_for_stop.add("running")
        self.create_job("running")
        self.wait_for_status("running", {JobStatus.RUNNING})

        self.scheduler.stop(timeout=2)
        self.scheduler = None

        interrupted = self.repo.get_job("running")
        self.assertEqual(JobStatus.INTERRUPTED, interrupted.status)
        self.assertEqual("SERVICE_STOPPED", interrupted.error_code)

    def test_start_recovers_rows_left_by_a_previous_service(self) -> None:
        self.scheduler.stop(timeout=2)
        self.scheduler = None
        stale = self.create_job_without_notify("stale")
        self.repo.claim_next()
        queued = self.create_job_without_notify("queued")
        replacement = ReplayScheduler(
            self.config, self.repo, self.executor, idle_wait_seconds=0.02
        )

        replacement.start()
        try:
            recovered = self.repo.get_job(stale.id)
            self.assertEqual(JobStatus.INTERRUPTED, recovered.status)
            self.assertEqual("SERVICE_RESTARTED", recovered.error_code)
            queued_after_restart = self.wait_for_status(
                queued.id, {JobStatus.SUCCEEDED}
            )
            self.assertEqual(JobStatus.SUCCEEDED, queued_after_restart.status)
        finally:
            replacement.stop(timeout=2)

    def create_job_without_notify(self, job_id: str):
        script = self.scripts / job_id / "run.py"
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text("def run():\n    return None\n", encoding="utf-8")
        job_dir = self.root / "job-data" / job_id
        return self.repo.create_job(
            job_id=job_id,
            script_path=script,
            params_rows=None,
            log_path=job_dir / "replay.log",
            control_path=job_dir / "control.json",
            max_queue_size=20,
        )


if __name__ == "__main__":
    unittest.main()
