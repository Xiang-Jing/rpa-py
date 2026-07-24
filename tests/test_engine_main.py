from __future__ import annotations

import json
import io
import logging
import subprocess
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

from rpa import cli, engine_main
from rpa.engine_main import build_self_command
from rpa.ui import toolbar


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def write_script(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def run_engine(
    script: Path,
    job_dir: Path,
    params_rows: list[dict] | None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "rpa.engine_main",
            "run-job",
            "--script",
            str(script),
            "--job-dir",
            str(job_dir),
        ],
        cwd=PROJECT_ROOT,
        input=json.dumps({"params": params_rows}, ensure_ascii=False),
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )


class EngineEntryPointTests(unittest.TestCase):
    def test_configures_engine_logging_and_removes_expired_log_at_startup(self) -> None:
        with tempfile.TemporaryDirectory() as raw_root:
            log_dir = Path(raw_root) / "logs"
            log_dir.mkdir()
            expired = log_dir / "engine-2000-01-01.log"
            expired.write_text("old", encoding="utf-8")
            config = replace(engine_main.EngineConfig.load(), log_dir=log_dir)

            handler = engine_main._configure_engine_logging(config)
            try:
                self.assertFalse(expired.exists())
                self.assertEqual("engine", handler.prefix)
                self.assertEqual(log_dir.resolve(), handler.log_dir)
            finally:
                logging.getLogger("rpa").removeHandler(handler)
                handler.close()

    def test_engine_logging_still_configures_when_cleanup_fails(self) -> None:
        with tempfile.TemporaryDirectory() as raw_root:
            config = replace(
                engine_main.EngineConfig.load(), log_dir=Path(raw_root) / "logs"
            )
            with patch(
                "rpa.engine_main.delete_dated_logs",
                side_effect=PermissionError("locked"),
            ):
                handler = engine_main._configure_engine_logging(config)
            try:
                self.assertEqual("engine", handler.prefix)
            finally:
                logging.getLogger("rpa").removeHandler(handler)
                handler.close()

    def test_no_arguments_open_toolbar(self) -> None:
        with patch("rpa.ui.toolbar.main", return_value=0) as toolbar:
            self.assertEqual(0, engine_main.main([]))
        toolbar.assert_called_once_with()

    def test_explicit_gui_opens_toolbar(self) -> None:
        with patch("rpa.ui.toolbar.main", return_value=0) as toolbar:
            self.assertEqual(0, engine_main.main(["gui"]))
        toolbar.assert_called_once_with()

    def test_source_cli_commands_are_forwarded_unchanged(self) -> None:
        for argv in (
            ["record", "-g"],
            ["generate", "recording.json"],
            ["enrich", "recording.json"],
        ):
            with self.subTest(argv=argv), patch("rpa.cli.main", return_value=7) as main:
                self.assertEqual(7, engine_main.main(argv))
                main.assert_called_once_with(argv)

    def test_frozen_self_command_reuses_engine_executable(self) -> None:
        command = build_self_command(
            ["record", "-g"],
            frozen=True,
            executable=Path(r"D:\RpaPortable\app\RpaEngine.exe"),
        )
        self.assertEqual(
            [r"D:\RpaPortable\app\RpaEngine.exe", "record", "-g"],
            command,
        )

    def test_source_self_command_uses_module_entry(self) -> None:
        command = build_self_command(
            ["record"], frozen=False, executable=Path(sys.executable)
        )
        self.assertEqual(
            [sys.executable, "-m", "rpa.engine_main", "record"], command
        )

    def test_record_parser_leaves_default_output_to_engine_config(self) -> None:
        args = cli.build_parser().parse_args(["record"])
        self.assertIsNone(args.out)

    def test_frozen_cli_restores_inherited_output_before_dispatch(self) -> None:
        inherited_stdin = io.StringIO("")
        inherited_stdout = io.StringIO()
        inherited_stderr = io.StringIO()
        streams = iter((inherited_stdin, inherited_stdout, inherited_stderr))

        def command_main(argv: list[str]) -> int:
            if sys.stdout is not inherited_stdout:
                return 91
            sys.stdout.write("录制子命令输出\n")
            return 0

        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "stdin", None),
            patch.object(sys, "stdout", None),
            patch.object(sys, "stderr", None),
            patch(
                "rpa.engine_main._open_windows_standard_stream",
                side_effect=lambda *_args, **_kwargs: next(streams),
                create=True,
            ) as open_stream,
            patch("rpa.cli.main", side_effect=command_main),
        ):
            self.assertEqual(0, engine_main.main(["record"]))

        self.assertEqual(3, open_stream.call_count)
        self.assertIn("录制子命令输出", inherited_stdout.getvalue())

    def test_windows_stream_bridge_duplicates_handle_before_crt_ownership(self) -> None:
        class FakeKernel32:
            def __init__(self) -> None:
                self.closed: list[int] = []
                self.duplicate_args = None

            def GetStdHandle(self, _std_handle):
                return 123

            def GetCurrentProcess(self):
                return 999

            def DuplicateHandle(self, *args):
                self.duplicate_args = args
                args[3]._obj.value = 456
                return 1

            def CloseHandle(self, handle):
                self.closed.append(handle)
                return 1

        kernel32 = FakeKernel32()
        stream = io.StringIO()
        open_osfhandle = Mock(return_value=17)
        fdopen = Mock(return_value=stream)

        opener = getattr(engine_main, "_open_windows_standard_stream", None)
        self.assertTrue(callable(opener))
        result = opener(
            -11,
            "w",
            kernel32=kernel32,
            open_osfhandle=open_osfhandle,
            fdopen=fdopen,
        )

        self.assertIs(stream, result)
        self.assertIsNotNone(kernel32.duplicate_args)
        self.assertEqual(123, kernel32.duplicate_args[1])
        self.assertFalse(kernel32.duplicate_args[5])
        self.assertEqual(2, kernel32.duplicate_args[6])
        open_osfhandle.assert_called_once()
        self.assertEqual(456, open_osfhandle.call_args.args[0])
        self.assertEqual([], kernel32.closed)


class EngineRunJobTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.script = self.root / "package" / "run.py"
        self.job_dir = self.root / "job"
        self.output = self.root / "output.json"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_run_job_appends_stdout_and_stderr_to_utf8_log(self) -> None:
        write_script(
            self.script,
            "import sys\n"
            "def run():\n"
            "    print('标准输出')\n"
            "    print('标准错误', file=sys.stderr)\n",
        )
        self.job_dir.mkdir()
        log_path = self.job_dir / "replay.log"
        log_path.write_text("已有日志\n", encoding="utf-8")

        result = run_engine(self.script, self.job_dir, None)

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("", result.stdout)
        self.assertEqual("", result.stderr)
        log = log_path.read_text(encoding="utf-8")
        self.assertTrue(log.startswith("已有日志\n"))
        self.assertIn("标准输出", log)
        self.assertIn("标准错误", log)

    def test_run_job_calls_parameter_rows_in_order_without_touching_params_file(self) -> None:
        write_script(
            self.script,
            "import json\n"
            "from pathlib import Path\n"
            f"OUTPUT = Path({str(self.output)!r})\n"
            "def run_once(value):\n"
            "    rows = json.loads(OUTPUT.read_text(encoding='utf-8')) if OUTPUT.exists() else []\n"
            "    rows.append(value)\n"
            "    OUTPUT.write_text(json.dumps(rows, ensure_ascii=False), encoding='utf-8')\n",
        )
        params_file = self.script.with_name("params.json")
        original = b'[\n  {"value": "original"}\n]\n'
        params_file.write_bytes(original)

        result = run_engine(
            self.script,
            self.job_dir,
            [{"value": "甲"}, {"value": "乙"}],
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(
            ["甲", "乙"], json.loads(self.output.read_text(encoding="utf-8"))
        )
        self.assertEqual(original, params_file.read_bytes())
        log = (self.job_dir / "replay.log").read_text(encoding="utf-8")
        self.assertIn("执行参数行 1/2", log)
        self.assertIn("执行参数行 2/2", log)
        self.assertNotIn("甲", log)

    def test_run_job_logs_signature_mismatch_and_returns_one(self) -> None:
        write_script(self.script, "def run_once(required):\n    return required\n")

        result = run_engine(self.script, self.job_dir, [{"wrong": 1}])

        self.assertEqual(1, result.returncode)
        log = (self.job_dir / "replay.log").read_text(encoding="utf-8")
        self.assertIn("TypeError", log)
        self.assertIn("required", log)

    def test_run_job_returns_130_for_keyboard_interrupt(self) -> None:
        write_script(self.script, "def run():\n    raise KeyboardInterrupt('stop')\n")

        result = run_engine(self.script, self.job_dir, None)

        self.assertEqual(130, result.returncode)
        log = (self.job_dir / "replay.log").read_text(encoding="utf-8")
        self.assertIn("回放已停止", log)

    def test_frozen_run_job_restores_inherited_pipe_before_reading_payload(self) -> None:
        write_script(self.script, "def run():\n    print('桥接成功')\n")
        inherited_stdin = io.StringIO('{"params": null}')
        inherited_stdout = io.StringIO()
        inherited_stderr = io.StringIO()
        streams = iter((inherited_stdin, inherited_stdout, inherited_stderr))

        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "stdin", None),
            patch.object(sys, "stdout", None),
            patch.object(sys, "stderr", None),
            patch(
                "rpa.engine_main._open_windows_standard_stream",
                side_effect=lambda *_args, **_kwargs: next(streams),
                create=True,
            ) as open_stream,
        ):
            result = engine_main.main(
                [
                    "run-job",
                    "--script",
                    str(self.script),
                    "--job-dir",
                    str(self.job_dir),
                ]
            )

        self.assertEqual(0, result)
        self.assertEqual(3, open_stream.call_count)
        log = (self.job_dir / "replay.log").read_text(encoding="utf-8")
        self.assertIn("桥接成功", log)

    def test_frozen_run_job_replaces_preexisting_gbk_stdin_with_utf8(self) -> None:
        write_script(
            self.script,
            "import json\n"
            "from pathlib import Path\n"
            f"OUTPUT = Path({str(self.output)!r})\n"
            "def run_once(value):\n"
            "    OUTPUT.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')\n",
        )
        payload = json.dumps(
            {"params": [{"value": "每股股利(税前) / 人民币 / 𠀀"}]},
            ensure_ascii=False,
        ).encode("utf-8")
        legacy_stdin = io.TextIOWrapper(
            io.BytesIO(payload), encoding="gbk", errors="surrogateescape"
        )
        utf8_stdin = io.TextIOWrapper(
            io.BytesIO(payload), encoding="utf-8", errors="strict"
        )
        inherited_stdout = io.StringIO()
        inherited_stderr = io.StringIO()
        streams = iter((utf8_stdin, inherited_stdout, inherited_stderr))

        with (
            patch.object(sys, "frozen", True, create=True),
            patch.object(sys, "stdin", legacy_stdin),
            patch.object(sys, "stdout", io.StringIO()),
            patch.object(sys, "stderr", io.StringIO()),
            patch(
                "rpa.engine_main._open_windows_standard_stream",
                side_effect=lambda *_args, **_kwargs: next(streams),
            ) as open_stream,
        ):
            result = engine_main.main(
                [
                    "run-job",
                    "--script",
                    str(self.script),
                    "--job-dir",
                    str(self.job_dir),
                ]
            )

        self.assertEqual(0, result)
        self.assertEqual(3, open_stream.call_count)
        self.assertEqual(
            "每股股利(税前) / 人民币 / 𠀀",
            json.loads(self.output.read_text(encoding="utf-8")),
        )


class ToolbarReplayLogTests(unittest.TestCase):
    def test_current_engine_log_path_uses_requested_calendar_date(self) -> None:
        with tempfile.TemporaryDirectory() as raw_root:
            config = replace(toolbar.ENGINE_CONFIG, log_dir=Path(raw_root))
            with patch.object(toolbar, "ENGINE_CONFIG", config):
                path = toolbar.current_engine_log_path(date(2026, 7, 17))

        self.assertEqual("engine-2026-07-17.log", path.name)

    def test_forwarded_child_output_switches_engine_log_at_midnight(self) -> None:
        class Clock:
            value = date(2026, 7, 17)

            def today(self):
                return self.value

        class MidnightStream:
            def __init__(self, clock) -> None:
                self.clock = clock
                self.closed = False

            def __iter__(self):
                yield "before midnight\n"
                self.clock.value = date(2026, 7, 18)
                yield "after midnight\n"

            def close(self) -> None:
                self.closed = True

        with tempfile.TemporaryDirectory() as raw_root:
            clock = Clock()
            stream = MidnightStream(clock)
            writer = toolbar.DatedOutputWriter(
                Path(raw_root), date_provider=clock.today
            )

            toolbar._forward_process_output(stream, writer)

            first = (Path(raw_root) / "engine-2026-07-17.log").read_text("utf-8")
            second = (Path(raw_root) / "engine-2026-07-18.log").read_text("utf-8")
            self.assertIn("before midnight", first)
            self.assertNotIn("after midnight", first)
            self.assertIn("after midnight", second)
            self.assertTrue(stream.closed)

    def test_popen_merges_output_and_reaps_forwarding_thread(self) -> None:
        with tempfile.TemporaryDirectory() as raw_root:
            app = object.__new__(toolbar.ToolbarApp)
            app._log_writer = toolbar.DatedOutputWriter(Path(raw_root))
            app._output_threads = {}
            app._output_coordinators = {}
            app._output_threads_lock = threading.RLock()

            process = app._popen(
                [
                    sys.executable,
                    "-c",
                    "import sys; print('child stdout'); "
                    "print('child stderr', file=sys.stderr)",
                ]
            )
            self.assertEqual(0, process.wait(timeout=5))
            app._join_output_thread(process)

            text = next(Path(raw_root).glob("engine-*.log")).read_text("utf-8")
            self.assertIn("child stdout", text)
            self.assertIn("child stderr", text)
            self.assertEqual({}, app._output_threads)
            self.assertTrue(process.stdout.closed)

    def test_poll_copies_replay_log_and_reports_nonzero_exit(self) -> None:
        with tempfile.TemporaryDirectory() as raw_root:
            root = Path(raw_root)
            replay_log = root / "replay.log"
            old = "old replay output\n".encode("utf-8")
            replay_log.write_bytes(old + "本次 traceback\n".encode("utf-8"))
            toolbar_log = root / "engine-2026-07-17.log"

            process = Mock(returncode=7)
            process.poll.return_value = 7
            app = object.__new__(toolbar.ToolbarApp)
            app.record_proc = None
            app.play_proc = process
            app._output_threads = {}
            app._output_coordinators = {}
            app._output_threads_lock = threading.RLock()
            app.play_log_path = replay_log
            app.play_log_offset = len(old)
            app.root = Mock()
            app._write_control = Mock()
            app._set_state = Mock()
            app._show_after_run = Mock()
            app._info = Mock()

            with patch.object(
                toolbar, "current_engine_log_path", return_value=toolbar_log
            ):
                app._poll()

            self.assertTrue(toolbar_log.is_file())
            visible_log = toolbar_log.read_text(encoding="utf-8")
            self.assertIn("本次 traceback", visible_log)
            self.assertNotIn("old replay output", visible_log)
            self.assertIn("退出码 7", visible_log)
            app._info.assert_called_once()

    def test_poll_waits_for_reader_before_appending_replay_summary(self) -> None:
        process = Mock(returncode=0)
        process.poll.return_value = 0
        app = object.__new__(toolbar.ToolbarApp)
        app.record_proc = None
        app.play_proc = process
        app._output_threads = {}
        app.play_log_path = Path("replay.log")
        app.play_log_offset = 12
        app.root = Mock()
        app._write_control = Mock()
        app._set_state = Mock()
        app._show_after_run = Mock()
        app._info = Mock()
        app._reap_output_threads = Mock()
        app._finalize_process_output = Mock(side_effect=[False, True])

        with patch("rpa.ui.toolbar._append_manual_replay_log") as append:
            app._poll()
            append.assert_not_called()
            self.assertIs(process, app.play_proc)

            app._poll()
            append.assert_called_once_with(Path("replay.log"), 12, 0)
            self.assertIsNone(app.play_proc)

    def test_close_drains_tail_output_and_escalates_stuck_process(self) -> None:
        class InputStream:
            def __init__(self) -> None:
                self.closed = False

            def close(self) -> None:
                self.closed = True

        class TailStream:
            def __init__(self, release: threading.Event, text: str) -> None:
                self.release = release
                self.text = text
                self.closed = False

            def __iter__(self):
                self.release.wait(2.0)
                yield self.text

            def close(self) -> None:
                self.closed = True
                self.release.set()

        class FakeProcess:
            _next_pid = 100

            def __init__(self, tail: str, wait_failures: int) -> None:
                self.pid = self._next_pid
                type(self)._next_pid += 1
                self.returncode = None
                self.release = threading.Event()
                self.stdin = InputStream()
                self.stdout = TailStream(self.release, tail)
                self.wait_failures = wait_failures
                self.wait_calls: list[float] = []
                self.terminate_calls = 0
                self.kill_calls = 0

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                self.wait_calls.append(timeout)
                if self.wait_failures:
                    self.wait_failures -= 1
                    raise subprocess.TimeoutExpired("fake", timeout)
                self.returncode = 0 if self.kill_calls == 0 else -9
                self.release.set()
                return self.returncode

            def terminate(self) -> None:
                self.terminate_calls += 1

            def kill(self) -> None:
                self.kill_calls += 1

        with tempfile.TemporaryDirectory() as raw_root:
            record = FakeProcess("record tail\n", wait_failures=0)
            play = FakeProcess("play tail\n", wait_failures=2)
            app = object.__new__(toolbar.ToolbarApp)
            app.hotkey_handle = None
            app.record_proc = record
            app.play_proc = play
            app._log_writer = toolbar.DatedOutputWriter(Path(raw_root))
            app._output_threads = {}
            app._output_coordinators = {}
            app._output_threads_lock = threading.RLock()
            app._closing = False
            app._write_control = Mock()
            app.root = Mock()
            output_threads = []
            for process in (record, play):
                thread = threading.Thread(
                    target=toolbar._forward_process_output,
                    args=(process.stdout, app._log_writer),
                    daemon=True,
                )
                app._output_threads[process] = thread
                output_threads.append(thread)
                thread.start()
            keyboard = Mock()

            with patch.dict(sys.modules, {"keyboard": keyboard}):
                app._on_close()

            text = next(Path(raw_root).glob("engine-*.log")).read_text("utf-8")
            self.assertIn("record tail", text)
            self.assertIn("play tail", text)
            keyboard.send.assert_called_once_with(toolbar.STOP_HOTKEY)
            app._write_control.assert_called_once_with(paused=False, stop=True)
            self.assertEqual(0, record.terminate_calls)
            self.assertEqual(0, record.kill_calls)
            self.assertEqual([toolbar.PROCESS_STOP_TIMEOUT_SECONDS], record.wait_calls)
            self.assertEqual(1, play.terminate_calls)
            self.assertEqual(1, play.kill_calls)
            self.assertEqual(
                [
                    toolbar.PROCESS_STOP_TIMEOUT_SECONDS,
                    toolbar.PROCESS_TERMINATE_TIMEOUT_SECONDS,
                    toolbar.PROCESS_KILL_TIMEOUT_SECONDS,
                ],
                play.wait_calls,
            )
            self.assertTrue(record.stdin.closed)
            self.assertTrue(play.stdin.closed)
            self.assertTrue(record.stdout.closed)
            self.assertTrue(play.stdout.closed)
            self.assertEqual({}, app._output_threads)
            self.assertFalse(any(thread.is_alive() for thread in output_threads))
            self.assertIsNone(app.record_proc)
            self.assertIsNone(app.play_proc)
            app.root.destroy.assert_called_once_with()

    def test_close_delegates_live_reader_cleanup_to_one_background_coordinator(
        self,
    ) -> None:
        class BlockingStream:
            def __init__(self, process_exited: threading.Event) -> None:
                self.process_exited = process_exited
                self.reading = threading.Event()
                self.closed = False
                self.close_thread_ids: list[int] = []

            def __iter__(self):
                self.reading.set()
                self.process_exited.wait()
                yield "late tail\n"

            def close(self) -> None:
                self.close_thread_ids.append(threading.get_ident())
                self.process_exited.wait()
                self.closed = True

        class FakeProcess:
            pid = 200

            def __init__(self) -> None:
                self.process_exited = threading.Event()
                self.returncode = None
                self.stdin = None
                self.stdout = BlockingStream(self.process_exited)
                self.terminate_calls = 0
                self.kill_calls = 0

            def poll(self):
                if self.process_exited.is_set():
                    self.returncode = -9
                return self.returncode

            def wait(self, timeout=None):
                delay = 0.05 if timeout is None else min(timeout, 0.05)
                if not self.process_exited.wait(delay):
                    raise subprocess.TimeoutExpired("fake", timeout)
                self.returncode = -9
                return self.returncode

            def terminate(self) -> None:
                self.terminate_calls += 1

            def kill(self) -> None:
                self.kill_calls += 1

        with tempfile.TemporaryDirectory() as raw_root:
            process = FakeProcess()
            app = object.__new__(toolbar.ToolbarApp)
            app.hotkey_handle = None
            app.record_proc = None
            app.play_proc = process
            app._log_writer = toolbar.DatedOutputWriter(Path(raw_root))
            app._output_threads = {}
            app._output_coordinators = {}
            app._output_threads_lock = threading.RLock()
            app._closing = False
            app._write_control = Mock()
            app.root = Mock()

            reader = threading.Thread(
                target=toolbar._forward_process_output,
                args=(process.stdout, app._log_writer),
                daemon=True,
            )
            app._output_threads[process] = reader
            reader.start()
            self.assertTrue(process.stdout.reading.wait(1.0))

            close_finished = threading.Event()
            close_thread_ids: list[int] = []

            def close_toolbar() -> None:
                close_thread_ids.append(threading.get_ident())
                try:
                    app._on_close()
                finally:
                    close_finished.set()

            close_thread = threading.Thread(target=close_toolbar, daemon=True)
            close_thread.start()
            workers: list[threading.Thread] = []
            coordinator = None
            try:
                self.assertTrue(
                    close_finished.wait(0.5),
                    "toolbar close blocked while closing a stream being read",
                )
                self.assertEqual([], process.stdout.close_thread_ids)

                app._on_close()
                errors: list[BaseException] = []

                def touch_tracking() -> None:
                    try:
                        app._reap_output_threads()
                        app._start_output_coordinator(process)
                    except BaseException as exc:
                        errors.append(exc)

                workers = [
                    threading.Thread(target=touch_tracking) for _ in range(8)
                ]
                for worker in workers:
                    worker.start()
                for worker in workers:
                    worker.join(1.0)

                self.assertEqual([], errors)
                with app._output_threads_lock:
                    self.assertIs(reader, app._output_threads.get(process))
                    self.assertEqual(1, len(app._output_coordinators))
                    coordinator = app._output_coordinators[process]
                self.assertFalse(coordinator.daemon)
                self.assertTrue(coordinator.is_alive())
                app.root.destroy.assert_called_once_with()
            finally:
                process.process_exited.set()
                close_thread.join(2.0)
                reader.join(2.0)
                for worker in workers:
                    worker.join(2.0)
                if coordinator is not None:
                    coordinator.join(2.0)

            self.assertFalse(close_thread.is_alive())
            self.assertFalse(reader.is_alive())
            self.assertIsNotNone(coordinator)
            self.assertFalse(coordinator.is_alive())
            self.assertNotIn(close_thread_ids[0], process.stdout.close_thread_ids)
            self.assertTrue(process.stdout.closed)
            with app._output_threads_lock:
                self.assertEqual({}, app._output_threads)
                self.assertEqual({}, app._output_coordinators)
            text = next(Path(raw_root).glob("engine-*.log")).read_text("utf-8")
            self.assertIn("late tail", text)

    def test_background_coordinator_stops_at_deadline_without_closing_reader(
        self,
    ) -> None:
        class BlockingStream:
            def __init__(self, process_exited: threading.Event) -> None:
                self.process_exited = process_exited
                self.reading = threading.Event()
                self.closed = False
                self.close_calls = 0

            def __iter__(self):
                self.reading.set()
                self.process_exited.wait()
                yield from ()

            def close(self) -> None:
                self.close_calls += 1
                self.process_exited.wait()
                self.closed = True

        class NeverExitProcess:
            pid = 300

            def __init__(self) -> None:
                self.process_exited = threading.Event()
                self.returncode = None
                self.stdin = None
                self.stdout = BlockingStream(self.process_exited)

            def poll(self):
                if self.process_exited.is_set():
                    self.returncode = -9
                return self.returncode

            def wait(self, timeout=None):
                delay = 0.02 if timeout is None else min(timeout, 0.02)
                if not self.process_exited.wait(delay):
                    raise subprocess.TimeoutExpired("fake", timeout)
                self.returncode = -9
                return self.returncode

        with tempfile.TemporaryDirectory() as raw_root:
            process = NeverExitProcess()
            app = object.__new__(toolbar.ToolbarApp)
            app._log_writer = toolbar.DatedOutputWriter(Path(raw_root))
            app._output_threads = {}
            app._output_coordinators = {}
            app._output_threads_lock = threading.RLock()

            reader = threading.Thread(
                target=toolbar._forward_process_output,
                args=(process.stdout, app._log_writer),
                daemon=True,
            )
            app._output_threads[process] = reader
            reader.start()
            self.assertTrue(process.stdout.reading.wait(1.0))

            coordinator = None
            try:
                with (
                    patch.object(
                        toolbar,
                        "OUTPUT_COORDINATOR_DEADLINE_SECONDS",
                        0.15,
                    ),
                    patch.object(toolbar, "OUTPUT_COORDINATOR_WAIT_SECONDS", 0.02),
                ):
                    coordinator = app._start_output_coordinator(process)
                    coordinator.join(0.5)

                self.assertFalse(coordinator.is_alive())
                self.assertFalse(coordinator.daemon)
                self.assertEqual(0, process.stdout.close_calls)
                with app._output_threads_lock:
                    self.assertIs(reader, app._output_threads.get(process))
                    self.assertEqual({}, app._output_coordinators)
                warning = next(Path(raw_root).glob("engine-*.log")).read_text(
                    "utf-8"
                )
                self.assertIn("best-effort", warning)
                self.assertIn("deadline", warning)
            finally:
                process.process_exited.set()
                reader.join(2.0)
                if coordinator is not None:
                    coordinator.join(2.0)
                app._reap_output_threads()


if __name__ == "__main__":
    unittest.main()
