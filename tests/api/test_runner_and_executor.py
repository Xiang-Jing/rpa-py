from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rpa.engine_runner import run_script as engine_run_script
from rpa_api.config import ApiConfig
from rpa_api.executor import ProcessExecutor, build_engine_command
from rpa_api.models import JobStatus, ReplayJob
from rpa_api.runner import run_script as compatibility_run_script


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def write_script(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


def run_runner(script: Path, params_rows: list[dict] | None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "rpa_api.runner", str(script)],
        cwd=PROJECT_ROOT,
        input=json.dumps({"params": params_rows}, ensure_ascii=False),
        text=True,
        capture_output=True,
        encoding="utf-8",
        timeout=10,
        check=False,
    )


class RunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.script = self.root / "package" / "run.py"
        self.output = self.root / "output.json"

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_api_runner_delegates_to_engine_runner(self) -> None:
        self.assertIs(engine_run_script, compatibility_run_script)

    def test_runner_calls_no_parameter_run(self) -> None:
        write_script(
            self.script,
            "from pathlib import Path\n"
            f"OUTPUT = Path({str(self.output)!r})\n"
            "def run():\n"
            "    OUTPUT.write_text('done', encoding='utf-8')\n",
        )

        result = run_runner(self.script, None)

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual("done", self.output.read_text(encoding="utf-8"))

    def test_runner_calls_run_once_in_order_without_touching_params_file(self) -> None:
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
        original = b'[{"value":"original"}]'
        params_file.write_bytes(original)

        result = run_runner(self.script, [{"value": "甲"}, {"value": "乙"}])

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(["甲", "乙"], json.loads(self.output.read_text(encoding="utf-8")))
        self.assertEqual(original, params_file.read_bytes())
        self.assertNotIn("甲", result.stdout + result.stderr)

    def test_runner_reports_signature_mismatch(self) -> None:
        write_script(self.script, "def run_once(required):\n    return required\n")

        result = run_runner(self.script, [{"required": 1}, {"wrong": 2}])

        self.assertEqual(1, result.returncode)
        self.assertIn("required", result.stderr)
        self.assertNotIn("wrong", result.stderr)

    def test_runner_returns_130_for_keyboard_interrupt(self) -> None:
        write_script(self.script, "def run():\n    raise KeyboardInterrupt('stop')\n")

        result = run_runner(self.script, None)

        self.assertEqual(130, result.returncode)


class ExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.allowed = self.root / "scripts"
        self.allowed.mkdir()
        self.config = ApiConfig(
            portable_root=PROJECT_ROOT,
            config_path=self.root / "config.json",
            host="127.0.0.1",
            port=8000,
            default_script_root=self.allowed,
            allowed_script_roots=(self.allowed,),
            engine_executable=self.root / "app" / "RpaEngine.exe",
            data_dir=self.root / "data",
            cancel_grace_seconds=0.3,
            shutdown_grace_seconds=2.0,
            job_timeout_seconds=2.0,
            max_queue_size=10,
            max_params_rows=10,
            job_retention_days=15,
            log_retention_days=15,
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def make_job(self, name: str, source: str, params_rows: list[dict] | None = None) -> ReplayJob:
        script = write_script(self.allowed / name / "run.py", source)
        job_dir = self.root / "jobs" / name
        now = datetime.now(timezone.utc)
        return ReplayJob(
            sequence=1,
            id=name,
            script_path=script,
            status=JobStatus.RUNNING,
            params_rows=params_rows,
            created_at=now,
            started_at=now,
            finished_at=None,
            exit_code=None,
            error_code=None,
            error_message=None,
            log_path=job_dir / "replay.log",
            control_path=job_dir / "control.json",
            cancel_requested_at=None,
        )

    def test_packaged_command_uses_configured_engine_executable(self) -> None:
        job = self.make_job("packaged", "def run():\n    pass\n")
        self.config.engine_executable.parent.mkdir(parents=True)
        self.config.engine_executable.write_bytes(b"MZ")

        command = build_engine_command(self.config, job)

        self.assertEqual(str(self.config.engine_executable), command[0])
        self.assertEqual("run-job", command[1])
        self.assertNotIn("rpa_api.runner", command)

    def test_source_mode_falls_back_to_engine_module(self) -> None:
        job = self.make_job("source", "def run():\n    pass\n")

        with patch.object(sys, "frozen", False, create=True):
            command = build_engine_command(self.config, job)

        self.assertEqual([sys.executable, "-m", "rpa.engine_main"], command[:3])

    def test_frozen_mode_rejects_missing_engine(self) -> None:
        job = self.make_job("missing", "def run():\n    pass\n")

        with patch.object(sys, "frozen", True, create=True):
            with self.assertRaisesRegex(RuntimeError, "RpaEngine.exe"):
                build_engine_command(self.config, job)

    def test_executor_runs_with_same_python_and_appends_utf8_log(self) -> None:
        job = self.make_job(
            "success",
            "import sys\n"
            "def run():\n"
            "    print('执行成功')\n"
            "    print(sys.executable)\n",
        )
        job.log_path.parent.mkdir(parents=True)
        job.log_path.write_text("metadata header\n", encoding="utf-8")

        result = ProcessExecutor(self.config).execute(job, lambda: None)

        self.assertEqual(0, result.exit_code)
        self.assertIsNone(result.stop_reason)
        log = job.log_path.read_text(encoding="utf-8")
        self.assertTrue(log.startswith("metadata header\n"))
        self.assertIn("执行成功", log)
        self.assertIn(str(Path(sys.executable)), log)

    def test_executors_use_distinct_job_control_and_artifact_paths(self) -> None:
        source = (
            "import json, os\n"
            "def run():\n"
            "    keys = ['RPA_CONTROL_FILE', 'RPA_JOB_DIR', 'RPA_ARTIFACTS_DIR']\n"
            "    print(json.dumps({key: os.environ[key] for key in keys}, sort_keys=True))\n"
        )
        first = self.make_job("first", source)
        second = self.make_job("second", source)

        first_result = ProcessExecutor(self.config).execute(first, lambda: None)
        second_result = ProcessExecutor(self.config).execute(second, lambda: None)

        self.assertEqual(0, first_result.exit_code)
        self.assertEqual(0, second_result.exit_code)
        first_env = json.loads(first.log_path.read_text(encoding="utf-8").splitlines()[-1])
        second_env = json.loads(second.log_path.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(str(first.control_path), first_env["RPA_CONTROL_FILE"])
        self.assertEqual(str(first.log_path.parent), first_env["RPA_JOB_DIR"])
        self.assertEqual(
            str(first.log_path.parent / "artifacts"),
            first_env["RPA_ARTIFACTS_DIR"],
        )
        self.assertEqual(str(second.control_path), second_env["RPA_CONTROL_FILE"])
        self.assertEqual(str(second.log_path.parent), second_env["RPA_JOB_DIR"])
        self.assertEqual(
            str(second.log_path.parent / "artifacts"),
            second_env["RPA_ARTIFACTS_DIR"],
        )
        self.assertNotEqual(first_env, second_env)

    def test_executor_requests_cooperative_cancel_through_job_control_file(self) -> None:
        job = self.make_job(
            "cancel",
            "import json, os, time\n"
            "from pathlib import Path\n"
            "def run():\n"
            "    control = Path(os.environ['RPA_CONTROL_FILE'])\n"
            "    while not json.loads(control.read_text(encoding='utf-8')).get('stop'):\n"
            "        time.sleep(0.02)\n",
        )
        started = time.monotonic()

        result = ProcessExecutor(self.config).execute(
            job,
            lambda: "cancel" if time.monotonic() - started > 0.15 else None,
        )

        self.assertEqual("cancel", result.stop_reason)
        self.assertFalse(result.forced)
        self.assertEqual(0, result.exit_code)

    def test_executor_force_terminates_script_that_ignores_timeout(self) -> None:
        config = ApiConfig(
            **{
                **self.config.__dict__,
                "cancel_grace_seconds": 0.2,
                "job_timeout_seconds": 0.2,
            }
        )
        job = self.make_job("timeout", "import time\ndef run():\n    time.sleep(60)\n")
        started = time.monotonic()

        result = ProcessExecutor(config).execute(job, lambda: None)

        self.assertEqual("timeout", result.stop_reason)
        self.assertTrue(result.forced)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNotNone(result.exit_code)


if __name__ == "__main__":
    unittest.main()
