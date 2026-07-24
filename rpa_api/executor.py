from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

from rpa_api.config import ApiConfig
from rpa_api.models import ExecutionResult, ReplayJob


def build_engine_command(config: ApiConfig, job: ReplayJob) -> list[str]:
    if config.engine_executable.is_file():
        prefix = [str(config.engine_executable)]
    elif bool(getattr(sys, "frozen", False)):
        raise RuntimeError(
            f"找不到打包所需的 RpaEngine.exe: {config.engine_executable}"
        )
    else:
        prefix = [sys.executable, "-m", "rpa.engine_main"]
    return [
        *prefix,
        "run-job",
        "--script",
        str(job.script_path),
        "--job-dir",
        str(job.log_path.parent),
    ]


class ProcessExecutor:
    def __init__(self, config: ApiConfig) -> None:
        self.config = config

    def execute(
        self,
        job: ReplayJob,
        stop_reason: Callable[[], str | None],
    ) -> ExecutionResult:
        job.log_path.parent.mkdir(parents=True, exist_ok=True)
        _write_control_atomic(job.control_path, stop=False)
        env = os.environ.copy()
        env["RPA_CONTROL_FILE"] = str(job.control_path)
        env["RPA_JOB_DIR"] = str(job.log_path.parent)
        env["RPA_ARTIFACTS_DIR"] = str(job.log_path.parent / "artifacts")
        env["PYTHONUTF8"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        command = build_engine_command(self.config, job)
        popen_options: dict[str, object] = {}
        if os.name == "nt":
            creationflags = subprocess.CREATE_NEW_PROCESS_GROUP
            if command[0] == str(self.config.engine_executable):
                creationflags |= subprocess.CREATE_NO_WINDOW
            popen_options["creationflags"] = creationflags
        else:
            popen_options["start_new_session"] = True

        payload = json.dumps({"params": job.params_rows}, ensure_ascii=False)
        with job.log_path.open("a", encoding="utf-8", newline="") as log:
            process = subprocess.Popen(
                command,
                cwd=str(self.config.portable_root),
                env=env,
                stdin=subprocess.PIPE,
                stdout=log,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                **popen_options,
            )
            if process.stdin is None:
                raise RuntimeError("无法打开回放子进程 stdin")
            try:
                process.stdin.write(payload)
                process.stdin.close()
            except BrokenPipeError:
                process.stdin.close()

            started_at = time.monotonic()
            stop_started_at: float | None = None
            final_reason: str | None = None
            forced = False
            while process.poll() is None:
                reason = stop_reason()
                elapsed = time.monotonic() - started_at
                if reason is None and elapsed >= self.config.job_timeout_seconds:
                    reason = "timeout"
                if reason is not None and stop_started_at is None:
                    final_reason = reason
                    stop_started_at = time.monotonic()
                    _write_control_atomic(job.control_path, stop=True)
                if (
                    stop_started_at is not None
                    and time.monotonic() - stop_started_at
                    >= self.config.cancel_grace_seconds
                ):
                    _terminate_process_tree(process)
                    forced = True
                time.sleep(0.05)
            exit_code = process.wait()
        return ExecutionResult(
            exit_code=exit_code,
            stop_reason=final_reason,
            forced=forced,
        )


def _write_control_atomic(path: Path, *, stop: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps({"paused": False, "stop": stop}),
        encoding="utf-8",
    )
    os.replace(temporary, path)


def _terminate_process_tree(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=10,
        )
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)
