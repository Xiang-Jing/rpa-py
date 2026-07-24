from __future__ import annotations

import logging
import shutil
import threading
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from rpa.logging_utils import delete_dated_logs
from rpa_api.config import ApiConfig
from rpa_api.repository import JobRepository


LOGGER = logging.getLogger(__name__)


class RetentionWorker:
    def __init__(
        self,
        config: ApiConfig,
        repository: JobRepository,
        *,
        logger: logging.Logger | None = None,
    ) -> None:
        self.config = config
        self.repository = repository
        self.logger = logger or LOGGER
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None
        self._lifecycle_lock = threading.Lock()

    def run_once(self, now: datetime | None = None) -> None:
        try:
            self._run_once(now)
        except Exception:
            self.logger.exception("任务与日志保留清理轮次失败")

    def _run_once(self, now: datetime | None) -> None:
        current = now or datetime.now().astimezone()
        if current.tzinfo is None or current.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        cutoff = _local_midnight_cutoff(current, self.config.job_retention_days)
        try:
            jobs = self.repository.list_terminal_before(cutoff)
        except Exception:
            self.logger.exception("查询到期任务失败")
            jobs = []

        try:
            jobs_root = (self.config.data_dir / "jobs").resolve()
        except Exception:
            self.logger.exception("解析任务目录清理边界失败")
            jobs_root = None
        if jobs_root is not None:
            deletable_ids: list[str] = []
            for job in jobs:
                try:
                    job_dir = job.log_path.parent.resolve()
                    relative = job_dir.relative_to(jobs_root)
                    if len(relative.parts) < 2 or job_dir == jobs_root:
                        raise ValueError(f"任务目录越过清理边界: {job_dir}")
                    if job_dir.exists():
                        shutil.rmtree(job_dir)
                    deletable_ids.append(job.id)
                except Exception:
                    self.logger.exception("清理任务目录失败: job_id=%s", job.id)

            if deletable_ids:
                try:
                    self.repository.delete_terminal_jobs(deletable_ids)
                except Exception:
                    self.logger.exception("删除到期任务记录失败")

            self._remove_empty_date_directories(jobs_root)
        try:
            delete_dated_logs(
                self.config.data_dir / "logs",
                "api",
                self.config.log_retention_days,
                now=current,
            )
        except Exception:
            self.logger.exception("清理 API 日志失败")

    def start(self) -> None:
        with self._lifecycle_lock:
            if self._thread is not None:
                raise RuntimeError("RetentionWorker 不能重复启动")
            self._shutdown.clear()
            self._run_safely()
            self._thread = threading.Thread(
                target=self._run,
                name="rpa-retention-worker",
                daemon=True,
            )
            self._thread.start()

    def stop(self, timeout: float) -> None:
        with self._lifecycle_lock:
            thread = self._thread
        if thread is None:
            return
        self._shutdown.set()
        thread.join(timeout=timeout)
        if thread.is_alive():
            raise RuntimeError("RetentionWorker 未能在限定时间内停止")

    def _run(self) -> None:
        while not self._shutdown.is_set():
            now = datetime.now().astimezone()
            tomorrow = datetime.combine(
                now.date() + timedelta(days=1), time.min
            ).astimezone()
            if self._shutdown.wait(max(0.1, (tomorrow - now).total_seconds())):
                return
            self._run_safely()

    def _run_safely(self) -> None:
        try:
            self.run_once()
        except Exception:
            self.logger.exception("任务与日志保留清理轮次意外失败")

    def _remove_empty_date_directories(self, jobs_root: Path) -> None:
        try:
            if not jobs_root.is_dir():
                return
            paths = list(jobs_root.iterdir())
        except Exception:
            self.logger.exception("枚举任务日期目录失败: %s", jobs_root)
            return
        for path in paths:
            try:
                resolved = path.resolve()
                if resolved.parent != jobs_root or not resolved.is_dir():
                    continue
                resolved.rmdir()
            except OSError:
                continue
            except Exception:
                self.logger.exception("清理空任务日期目录失败: %s", path)


def _local_midnight_cutoff(now: datetime, retention_days: int) -> datetime:
    local_now = now.astimezone()
    local_midnight = datetime.combine(
        local_now.date() - timedelta(days=retention_days),
        time.min,
    ).astimezone()
    return local_midnight.astimezone(timezone.utc)
