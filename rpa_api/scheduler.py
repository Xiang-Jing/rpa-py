from __future__ import annotations

import threading
import traceback
from typing import Protocol

from rpa_api.config import ApiConfig
from rpa_api.errors import ApiError
from rpa_api.models import ExecutionResult, JobStatus, ReplayJob
from rpa_api.path_resolver import resolve_script, validate_script_request
from rpa_api.repository import JobRepository


class Executor(Protocol):
    def execute(self, job: ReplayJob, stop_reason) -> ExecutionResult:
        """Execute one claimed job and return its process outcome."""


class ReplayScheduler:
    def __init__(
        self,
        config: ApiConfig,
        repository: JobRepository,
        executor: Executor,
        *,
        idle_wait_seconds: float = 0.2,
    ) -> None:
        self.config = config
        self.repository = repository
        self.executor = executor
        self.idle_wait_seconds = idle_wait_seconds
        self._shutdown = threading.Event()
        self._wakeup = threading.Event()
        self._thread: threading.Thread | None = None
        self._current_job_id: str | None = None
        self._crash_message: str | None = None
        self._lifecycle_lock = threading.Lock()

    @property
    def crash_message(self) -> str | None:
        return self._crash_message

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None:
                raise RuntimeError("ReplayScheduler 不能重复启动")
            self.repository.recover_interrupted()
            self._shutdown.clear()
            self._wakeup.clear()
            self._thread = threading.Thread(
                target=self._run,
                name="rpa-replay-scheduler",
                daemon=True,
            )
            self._thread.start()

    def stop(self, *, timeout: float) -> None:
        with self._lifecycle_lock:
            thread = self._thread
        if thread is None:
            return
        self._shutdown.set()
        self._wakeup.set()
        thread.join(timeout=timeout)
        if thread.is_alive():
            raise RuntimeError("回放调度线程未能在限定时间内停止")

    def notify(self) -> None:
        self._wakeup.set()

    def is_alive(self) -> bool:
        thread = self._thread
        return bool(thread is not None and thread.is_alive() and self._crash_message is None)

    def _run(self) -> None:
        try:
            while not self._shutdown.is_set():
                job = self.repository.claim_next()
                if job is None:
                    self._wakeup.wait(self.idle_wait_seconds)
                    self._wakeup.clear()
                    continue
                self._current_job_id = job.id
                try:
                    self._run_job(job)
                finally:
                    self._current_job_id = None
        except BaseException:
            self._crash_message = traceback.format_exc()

    def _run_job(self, job: ReplayJob) -> None:
        try:
            contract = resolve_script(str(job.script_path), self.config)
            validate_script_request(contract, job.params_rows)
            result = self.executor.execute(job, lambda: self._stop_reason(job.id))
            self._finish_from_result(job.id, result)
        except ApiError as exc:
            self._finish_after_error(job.id, exc.code, exc.message)
        except BaseException as exc:
            self._finish_after_error(job.id, "SCHEDULER_ERROR", repr(exc))

    def _stop_reason(self, job_id: str) -> str | None:
        if self._shutdown.is_set():
            return "shutdown"
        status = self.repository.get_job(job_id).status
        if status == JobStatus.CANCELLING:
            return "cancel"
        return None

    def _finish_from_result(self, job_id: str, result: ExecutionResult) -> None:
        if result.stop_reason == "cancel":
            self.repository.finish_job(
                job_id, JobStatus.CANCELLED, exit_code=result.exit_code
            )
        elif result.stop_reason == "timeout":
            self.repository.finish_job(
                job_id,
                JobStatus.FAILED,
                exit_code=result.exit_code,
                error_code="JOB_TIMEOUT",
                error_message="回放超过配置的执行时限",
            )
        elif result.stop_reason == "shutdown":
            self.repository.finish_job(
                job_id,
                JobStatus.INTERRUPTED,
                exit_code=result.exit_code,
                error_code="SERVICE_STOPPED",
                error_message="服务停止，回放已中断",
            )
        elif result.stop_reason is not None:
            self.repository.finish_job(
                job_id,
                JobStatus.FAILED,
                exit_code=result.exit_code,
                error_code="UNKNOWN_STOP_REASON",
                error_message=f"未知停止原因: {result.stop_reason}",
            )
        elif result.exit_code == 0:
            self.repository.finish_job(
                job_id, JobStatus.SUCCEEDED, exit_code=result.exit_code
            )
        else:
            self.repository.finish_job(
                job_id,
                JobStatus.FAILED,
                exit_code=result.exit_code,
                error_code="SCRIPT_FAILED",
                error_message=f"回放子进程退出码为 {result.exit_code}",
            )

    def _finish_after_error(self, job_id: str, code: str, message: str) -> None:
        try:
            self.repository.finish_job(
                job_id,
                JobStatus.FAILED,
                exit_code=None,
                error_code=code,
                error_message=message[:2000],
            )
        except ApiError as finish_error:
            if finish_error.code != "JOB_STATE_CONFLICT":
                raise
