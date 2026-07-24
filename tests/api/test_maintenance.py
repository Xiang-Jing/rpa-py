from __future__ import annotations

import sqlite3
import logging
import threading
import tempfile
import unittest
import warnings
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from starlette.exceptions import StarletteDeprecationWarning

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
    category=StarletteDeprecationWarning,
)

from fastapi.testclient import TestClient

from rpa_api.config import ApiConfig
from rpa_api.app import create_app
from rpa_api.maintenance import RetentionWorker
from rpa_api.models import JobStatus
from rpa_api.repository import JobRepository
from rpa_api.scheduler import ReplayScheduler
from rpa.logging_utils import DatedFileHandler


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class RetentionWorkerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.data_dir = self.root / "var" / "rpa_api"
        scripts = self.root / "flows"
        scripts.mkdir(parents=True)
        self.config = ApiConfig(
            portable_root=self.root,
            config_path=self.root / "config" / "rpa_api.json",
            host="127.0.0.1",
            port=8000,
            default_script_root=scripts,
            allowed_script_roots=(scripts,),
            engine_executable=PROJECT_ROOT / "app" / "RpaEngine.exe",
            data_dir=self.data_dir,
            cancel_grace_seconds=0.2,
            shutdown_grace_seconds=1.0,
            job_timeout_seconds=5.0,
            max_queue_size=20,
            max_params_rows=20,
            job_retention_days=15,
            log_retention_days=15,
        )
        self.repo = JobRepository(self.data_dir / "jobs.sqlite3")
        self.repo.initialize()
        self.now = datetime(2026, 7, 17, 12, tzinfo=timezone.utc)
        local_now = self.now.astimezone()
        local_cutoff = datetime.combine(
            local_now.date() - timedelta(days=15),
            datetime.min.time(),
            tzinfo=local_now.tzinfo,
        )
        self.cutoff = local_cutoff.astimezone(timezone.utc)
        logger = logging.getLogger(f"retention-test-{id(self)}")
        logger.handlers = [logging.NullHandler()]
        logger.propagate = False
        self.worker = RetentionWorker(self.config, self.repo, logger=logger)

    def tearDown(self) -> None:
        self._temp.cleanup()

    def create_job(
        self,
        job_id: str,
        status: JobStatus,
        finished_at: datetime,
        *,
        log_path: Path | None = None,
    ):
        job_dir = self.data_dir / "jobs" / "2026-07-01" / job_id
        job_dir.mkdir(parents=True, exist_ok=True)
        (job_dir / "replay.log").write_text("private-free", encoding="utf-8")
        job = self.repo.create_job(
            job_id=job_id,
            script_path=self.root / "flows" / job_id / "run.py",
            params_rows=[{"secret": job_id}],
            log_path=log_path or job_dir / "replay.log",
            control_path=job_dir / "control.json",
            max_queue_size=20,
        )
        connection = sqlite3.connect(self.repo.db_path)
        try:
            connection.execute(
                "UPDATE replay_jobs SET status = ?, finished_at = ? WHERE id = ?",
                (status.value, finished_at.isoformat(), job_id),
            )
            connection.commit()
        finally:
            connection.close()
        return self.repo.get_job(job.id)

    def test_run_once_removes_only_old_terminal_rows_and_job_directories(self) -> None:
        old_ids = []
        for status in (
            JobStatus.SUCCEEDED,
            JobStatus.FAILED,
            JobStatus.CANCELLED,
            JobStatus.INTERRUPTED,
        ):
            job = self.create_job(
                f"old-{status.value}", status, self.cutoff - timedelta(seconds=1)
            )
            old_ids.append(job.id)
        boundary = self.create_job("boundary", JobStatus.SUCCEEDED, self.cutoff)
        recent = self.create_job(
            "recent", JobStatus.FAILED, self.cutoff + timedelta(seconds=1)
        )
        queued = self.create_job(
            "queued-old", JobStatus.QUEUED, self.cutoff - timedelta(days=30)
        )
        running = self.create_job(
            "running-old", JobStatus.RUNNING, self.cutoff - timedelta(days=30)
        )
        generated = self.root / "generated" / "keep"
        flows = self.root / "flows" / "keep"
        generated.mkdir(parents=True)
        flows.mkdir(parents=True)
        (generated / "sentinel.txt").write_text("keep", encoding="utf-8")
        (flows / "sentinel.txt").write_text("keep", encoding="utf-8")

        self.worker.run_once(now=self.now)

        for job_id in old_ids:
            self.assertIsNone(self.repo.find_job(job_id))
            self.assertFalse(
                (self.data_dir / "jobs" / "2026-07-01" / job_id).exists()
            )
        for job in (boundary, recent, queued, running):
            self.assertIsNotNone(self.repo.find_job(job.id))
            self.assertTrue(job.log_path.parent.exists())
        self.assertTrue((generated / "sentinel.txt").is_file())
        self.assertTrue((flows / "sentinel.txt").is_file())

    def test_run_once_rejects_job_directory_outside_jobs_boundary(self) -> None:
        outside = self.root / "do-not-delete"
        outside.mkdir()
        (outside / "replay.log").write_text("keep", encoding="utf-8")
        job = self.create_job(
            "unsafe",
            JobStatus.SUCCEEDED,
            self.cutoff - timedelta(seconds=1),
            log_path=outside / "replay.log",
        )

        self.worker.run_once(now=self.now)

        self.assertTrue(outside.is_dir())
        self.assertTrue((outside / "replay.log").is_file())
        self.assertIsNotNone(self.repo.find_job(job.id))

    def test_run_once_deletes_expired_api_logs_and_keeps_cutoff_day(self) -> None:
        logs = self.data_dir / "logs"
        logs.mkdir(parents=True)
        old_day = self.now.astimezone().date() - timedelta(days=16)
        cutoff_day = self.now.astimezone().date() - timedelta(days=15)
        old_log = logs / f"api-{old_day.isoformat()}.log"
        cutoff_log = logs / f"api-{cutoff_day.isoformat()}.log"
        old_log.write_text("old", encoding="utf-8")
        cutoff_log.write_text("keep", encoding="utf-8")

        self.worker.run_once(now=self.now)

        self.assertFalse(old_log.exists())
        self.assertTrue(cutoff_log.is_file())

    def test_app_lifespan_starts_and_stops_retention_worker(self) -> None:
        app = create_app(self.config)

        with TestClient(app) as client:
            worker = client.app.state.retention_worker
            self.assertTrue(worker._thread.is_alive())

        self.assertFalse(worker._thread.is_alive())

    def test_create_app_writes_exact_api_date_log(self) -> None:
        with TestClient(create_app(self.config)):
            pass

        expected = (
            self.data_dir
            / "logs"
            / f"api-{datetime.now().astimezone().date().isoformat()}.log"
        )
        self.assertTrue(expected.is_file())
        self.assertIn("RPA API configured", expected.read_text(encoding="utf-8"))

    def test_lifespan_reattaches_dated_handler_after_uvicorn_logging_config(self) -> None:
        app = create_app(self.config)
        handler = next(
            item
            for item in logging.getLogger("rpa_api").handlers
            if isinstance(item, DatedFileHandler)
        )
        for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
            logger = logging.getLogger(name)
            if handler in logger.handlers:
                logger.removeHandler(handler)

        with TestClient(app):
            for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
                self.assertIn(handler, logging.getLogger(name).handlers)

    def test_directory_enumeration_failure_does_not_prevent_app_startup(self) -> None:
        jobs_root = self.config.data_dir / "jobs"
        jobs_root.mkdir(parents=True)
        original_iterdir = Path.iterdir

        def failing_iterdir(path: Path):
            if path.resolve() == jobs_root.resolve():
                raise PermissionError("jobs directory is temporarily unavailable")
            return original_iterdir(path)

        with patch.object(Path, "iterdir", failing_iterdir):
            with TestClient(create_app(self.config)) as client:
                self.assertTrue(client.app.state.scheduler.is_alive())
                self.assertTrue(client.app.state.retention_worker._thread.is_alive())

    def test_jobs_root_resolution_failure_still_cleans_api_logs(self) -> None:
        logs = self.data_dir / "logs"
        logs.mkdir(parents=True)
        old_day = self.now.astimezone().date() - timedelta(days=16)
        old_log = logs / f"api-{old_day.isoformat()}.log"
        old_log.write_text("old", encoding="utf-8")
        jobs_root = self.config.data_dir / "jobs"
        path_type = type(jobs_root)
        original_resolve = path_type.resolve
        failed = False

        def failing_resolve(path: Path, *args, **kwargs):
            nonlocal failed
            if path == jobs_root:
                failed = True
                raise PermissionError("cannot resolve jobs root")
            return original_resolve(path, *args, **kwargs)

        with patch.object(path_type, "resolve", failing_resolve):
            self.worker.run_once(now=self.now)

        self.assertTrue(failed)
        self.assertFalse(old_log.exists())

    def test_background_worker_continues_after_one_cleanup_round_raises(self) -> None:
        reached_next_round = threading.Event()
        calls = 0

        def run_once(*_args, **_kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("unexpected cleanup failure")
            if calls == 3:
                reached_next_round.set()
                self.worker._shutdown.set()

        with (
            patch.object(self.worker, "run_once", side_effect=run_once),
            patch.object(self.worker._shutdown, "wait", return_value=False),
        ):
            self.worker.start()
            self.assertTrue(reached_next_round.wait(1.0))
            self.worker.stop(1.0)

        self.assertGreaterEqual(calls, 3)

    def test_lifespan_stops_scheduler_when_retention_start_raises(self) -> None:
        app = create_app(self.config)
        handler = next(
            item
            for item in logging.getLogger("rpa_api").handlers
            if isinstance(item, DatedFileHandler)
        )
        try:
            with (
                patch.object(ReplayScheduler, "start") as scheduler_start,
                patch.object(ReplayScheduler, "stop") as scheduler_stop,
                patch.object(
                    RetentionWorker,
                    "start",
                    side_effect=RuntimeError("retention start failed"),
                ),
            ):
                with self.assertRaisesRegex(RuntimeError, "retention start failed"):
                    with TestClient(app):
                        pass

            scheduler_start.assert_called_once_with()
            scheduler_stop.assert_called_once()
        finally:
            if handler in logging.getLogger("rpa_api").handlers:
                from rpa.logging_utils import remove_dated_logging

                remove_dated_logging(handler)


if __name__ == "__main__":
    unittest.main()
