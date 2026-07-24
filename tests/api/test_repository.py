from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rpa_api.errors import ApiError
from rpa_api.models import JobStatus
from rpa_api.repository import JobRepository


class RepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.db_path = self.root / "jobs.sqlite3"
        self.repo = JobRepository(self.db_path)
        self.repo.initialize()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def create_job(
        self,
        job_id: str,
        *,
        params_rows: list[dict] | None = None,
        max_queue_size: int = 10,
    ):
        job_dir = self.root / "jobs" / job_id
        return self.repo.create_job(
            job_id=job_id,
            script_path=self.root / "scripts" / job_id / "run.py",
            params_rows=params_rows,
            log_path=job_dir / "replay.log",
            control_path=job_dir / "control.json",
            max_queue_size=max_queue_size,
        )

    def raw_row(self, job_id: str) -> sqlite3.Row:
        connection = sqlite3.connect(self.db_path)
        connection.row_factory = sqlite3.Row
        try:
            row = connection.execute(
                "SELECT * FROM replay_jobs WHERE id = ?", (job_id,)
            ).fetchone()
            self.assertIsNotNone(row)
            return row
        finally:
            connection.close()

    def test_create_and_get_preserves_job_local_params(self) -> None:
        created = self.create_job("first", params_rows=[{"value": "甲"}])

        loaded = self.repo.get_job(created.id)

        self.assertEqual(JobStatus.QUEUED, loaded.status)
        self.assertEqual([{"value": "甲"}], loaded.params_rows)
        self.assertEqual(created.script_path, loaded.script_path)
        self.assertEqual(1, loaded.sequence)

    def test_create_uses_explicit_timezone_aware_timestamp(self) -> None:
        created_at = datetime(
            2026, 7, 17, 15, 20, 30, tzinfo=timezone(timedelta(hours=8))
        )
        job_dir = self.root / "jobs" / "timestamped"

        created = self.repo.create_job(
            job_id="timestamped",
            script_path=self.root / "scripts" / "timestamped" / "run.py",
            params_rows=None,
            log_path=job_dir / "replay.log",
            control_path=job_dir / "control.json",
            max_queue_size=10,
            created_at=created_at,
        )

        self.assertEqual(created_at, created.created_at)
        self.assertEqual(
            created_at.isoformat(), self.raw_row("timestamped")["created_at"]
        )

    def test_create_rejects_naive_explicit_timestamp(self) -> None:
        job_dir = self.root / "jobs" / "naive"

        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            self.repo.create_job(
                job_id="naive",
                script_path=self.root / "scripts" / "naive" / "run.py",
                params_rows=None,
                log_path=job_dir / "replay.log",
                control_path=job_dir / "control.json",
                max_queue_size=10,
                created_at=datetime(2026, 7, 17, 15, 20, 30),
            )

    def test_queue_capacity_is_enforced(self) -> None:
        self.create_job("first", max_queue_size=1)

        with self.assertRaisesRegex(ApiError, "QUEUE_FULL"):
            self.create_job("second", max_queue_size=1)

        self.assertIsNone(self.repo.find_job("second"))

    def test_claim_next_is_fifo_and_allows_only_one_running(self) -> None:
        first = self.create_job("first")
        second = self.create_job("second")

        claimed = self.repo.claim_next()

        self.assertEqual(first.id, claimed.id)
        self.assertEqual(JobStatus.RUNNING, claimed.status)
        self.assertIsNone(self.repo.claim_next())
        self.repo.finish_job(first.id, JobStatus.SUCCEEDED, exit_code=0)
        self.assertEqual(second.id, self.repo.claim_next().id)

    def test_queue_position_changes_when_an_earlier_job_finishes(self) -> None:
        first = self.create_job("first")
        second = self.create_job("second")
        third = self.create_job("third")
        self.assertEqual(3, self.repo.queue_position(third.id))

        self.repo.claim_next()

        self.assertIsNone(self.repo.queue_position(first.id))
        self.assertEqual(1, self.repo.queue_position(second.id))
        self.assertEqual(2, self.repo.queue_position(third.id))

    def test_queued_cancel_keeps_params_until_retention_and_is_never_claimed(self) -> None:
        self.create_job("first", params_rows=[{"secret": "value"}])
        self.create_job("second")

        cancelled = self.repo.request_cancel("first")

        self.assertEqual(JobStatus.CANCELLED, cancelled.status)
        self.assertEqual([{"secret": "value"}], cancelled.params_rows)
        self.assertEqual('[{"secret":"value"}]', self.raw_row("first")["params_json"])
        self.assertEqual("second", self.repo.claim_next().id)

    def test_running_cancel_transitions_to_cancelling(self) -> None:
        self.create_job("first", params_rows=[{"value": 1}])
        self.repo.claim_next()

        cancelling = self.repo.request_cancel("first")

        self.assertEqual(JobStatus.CANCELLING, cancelling.status)
        self.assertIsNotNone(cancelling.cancel_requested_at)
        self.assertIsNotNone(self.raw_row("first")["params_json"])

    def test_cancelling_is_idempotent_and_terminal_cancel_conflicts(self) -> None:
        self.create_job("first")
        self.repo.claim_next()
        self.repo.request_cancel("first")

        self.assertEqual(JobStatus.CANCELLING, self.repo.request_cancel("first").status)
        self.repo.finish_job("first", JobStatus.CANCELLED, exit_code=130)
        with self.assertRaisesRegex(ApiError, "JOB_ALREADY_FINISHED"):
            self.repo.request_cancel("first")

    def test_terminal_job_keeps_private_params_until_retention_cleanup(self) -> None:
        self.create_job("first", params_rows=[{"secret": "value"}])
        self.repo.claim_next()

        finished = self.repo.finish_job("first", JobStatus.SUCCEEDED, exit_code=0)

        self.assertEqual(JobStatus.SUCCEEDED, finished.status)
        self.assertEqual(0, finished.exit_code)
        self.assertEqual([{"secret": "value"}], finished.params_rows)
        self.assertEqual('[{"secret":"value"}]', self.raw_row("first")["params_json"])

    def test_recovery_interrupts_running_and_cancelling_but_preserves_queued(self) -> None:
        self.create_job("running", params_rows=[{"value": 1}])
        self.repo.claim_next()
        self.create_job("queued", params_rows=[{"value": 2}])
        self.repo.request_cancel("running")

        count = self.repo.recover_interrupted()

        self.assertEqual(1, count)
        running = self.repo.get_job("running")
        queued = self.repo.get_job("queued")
        self.assertEqual(JobStatus.INTERRUPTED, running.status)
        self.assertEqual("SERVICE_RESTARTED", running.error_code)
        self.assertEqual([{"value": 1}], running.params_rows)
        self.assertEqual(JobStatus.QUEUED, queued.status)
        self.assertEqual([{"value": 2}], queued.params_rows)

    def test_service_state_reports_current_job_and_queue_length(self) -> None:
        self.create_job("running")
        self.repo.claim_next()
        self.create_job("queued-1")
        self.create_job("queued-2")

        current_job_id, queue_length = self.repo.service_state()

        self.assertEqual("running", current_job_id)
        self.assertEqual(2, queue_length)

    def test_lists_and_deletes_only_terminal_jobs_before_cutoff(self) -> None:
        cutoff = datetime.now(timezone.utc)
        old = self.create_job("old", params_rows=[{"secret": "value"}])
        self.repo.claim_next()
        self.repo.finish_job(old.id, JobStatus.SUCCEEDED, exit_code=0)
        recent = self.create_job("recent")
        self.repo.claim_next()
        self.repo.finish_job(recent.id, JobStatus.FAILED, exit_code=1)
        queued = self.create_job("queued")
        connection = sqlite3.connect(self.db_path)
        try:
            connection.execute(
                "UPDATE replay_jobs SET finished_at = ? WHERE id = ?",
                ((cutoff - timedelta(seconds=1)).isoformat(), old.id),
            )
            connection.execute(
                "UPDATE replay_jobs SET finished_at = ? WHERE id = ?",
                ((cutoff + timedelta(seconds=1)).isoformat(), recent.id),
            )
            connection.commit()
        finally:
            connection.close()

        expired = self.repo.list_terminal_before(cutoff)
        deleted = self.repo.delete_terminal_jobs([old.id, queued.id])

        self.assertEqual([old.id], [job.id for job in expired])
        self.assertEqual(1, deleted)
        self.assertIsNone(self.repo.find_job(old.id))
        self.assertIsNotNone(self.repo.find_job(queued.id))

    def test_list_filters_status_and_healthcheck(self) -> None:
        self.create_job("first")
        self.create_job("second")
        self.repo.claim_next()
        self.repo.finish_job("first", JobStatus.FAILED, exit_code=1, error_code="FAILED")

        failed = self.repo.list_jobs(status=JobStatus.FAILED, offset=0, limit=10)

        self.assertEqual(["first"], [job.id for job in failed])
        self.assertTrue(self.repo.healthcheck())

    def test_missing_job_has_stable_error(self) -> None:
        with self.assertRaisesRegex(ApiError, "JOB_NOT_FOUND"):
            self.repo.get_job("missing")


if __name__ == "__main__":
    unittest.main()
