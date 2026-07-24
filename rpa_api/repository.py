from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

from rpa_api.errors import ApiError
from rpa_api.models import JobStatus, ReplayJob, TERMINAL_STATUSES


_STATUS_VALUES = tuple(status.value for status in JobStatus)
_STATUS_SQL = ", ".join(f"'{value}'" for value in _STATUS_VALUES)


class JobRepository:
    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path.resolve()

    def initialize(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            with self._read_connection() as connection:
                connection.execute("PRAGMA journal_mode=WAL")
                connection.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS replay_jobs (
                        sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        id TEXT NOT NULL UNIQUE,
                        script_path TEXT NOT NULL,
                        status TEXT NOT NULL CHECK (status IN ({_STATUS_SQL})),
                        params_json TEXT,
                        created_at TEXT NOT NULL,
                        started_at TEXT,
                        finished_at TEXT,
                        exit_code INTEGER,
                        error_code TEXT,
                        error_message TEXT,
                        log_path TEXT NOT NULL,
                        control_path TEXT NOT NULL,
                        cancel_requested_at TEXT
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS idx_replay_jobs_status_sequence "
                    "ON replay_jobs(status, sequence)"
                )
                connection.commit()
        except sqlite3.Error as exc:
            raise _database_error("初始化任务数据库失败", exc) from exc

    def create_job(
        self,
        *,
        job_id: str,
        script_path: Path,
        params_rows: list[dict] | None,
        log_path: Path,
        control_path: Path,
        max_queue_size: int,
        created_at: datetime | None = None,
    ) -> ReplayJob:
        try:
            params_json = (
                json.dumps(params_rows, ensure_ascii=False, separators=(",", ":"))
                if params_rows is not None
                else None
            )
        except (TypeError, ValueError) as exc:
            raise ApiError("INVALID_PARAMS", f"params 无法序列化为 JSON: {exc}", 400) from exc
        created_at_text = _time_text(created_at or datetime.now(timezone.utc))
        try:
            with self._write_transaction() as connection:
                queued = connection.execute(
                    "SELECT COUNT(*) FROM replay_jobs WHERE status = ?",
                    (JobStatus.QUEUED.value,),
                ).fetchone()[0]
                if queued >= max_queue_size:
                    raise ApiError(
                        "QUEUE_FULL",
                        f"排队任务已达到上限 {max_queue_size}",
                        429,
                        {"max_queue_size": max_queue_size},
                    )
                connection.execute(
                    """
                    INSERT INTO replay_jobs (
                        id, script_path, status, params_json, created_at,
                        log_path, control_path
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        str(script_path.resolve()),
                        JobStatus.QUEUED.value,
                        params_json,
                        created_at_text,
                        str(log_path.resolve()),
                        str(control_path.resolve()),
                    ),
                )
                row = self._select_one(connection, job_id)
        except ApiError:
            raise
        except sqlite3.Error as exc:
            raise _database_error("创建任务失败", exc) from exc
        return _row_to_job(row)

    def find_job(self, job_id: str) -> ReplayJob | None:
        try:
            with self._read_connection() as connection:
                row = connection.execute(
                    "SELECT * FROM replay_jobs WHERE id = ?", (job_id,)
                ).fetchone()
        except sqlite3.Error as exc:
            raise _database_error("查询任务失败", exc) from exc
        return _row_to_job(row) if row is not None else None

    def get_job(self, job_id: str) -> ReplayJob:
        job = self.find_job(job_id)
        if job is None:
            raise ApiError("JOB_NOT_FOUND", f"任务不存在: {job_id}", 404)
        return job

    def list_jobs(
        self,
        *,
        status: JobStatus | None,
        offset: int,
        limit: int,
    ) -> list[ReplayJob]:
        sql = "SELECT * FROM replay_jobs"
        params: list[object] = []
        if status is not None:
            sql += " WHERE status = ?"
            params.append(status.value)
        sql += " ORDER BY sequence DESC LIMIT ? OFFSET ?"
        params.extend((limit, offset))
        try:
            with self._read_connection() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise _database_error("查询任务列表失败", exc) from exc
        return [_row_to_job(row) for row in rows]

    def list_terminal_before(self, cutoff: datetime) -> list[ReplayJob]:
        cutoff_text = _time_text(cutoff.astimezone(timezone.utc))
        placeholders = ", ".join("?" for _ in TERMINAL_STATUSES)
        params = [status.value for status in TERMINAL_STATUSES]
        params.append(cutoff_text)
        try:
            with self._read_connection() as connection:
                rows = connection.execute(
                    f"SELECT * FROM replay_jobs WHERE status IN ({placeholders}) "
                    "AND finished_at < ? ORDER BY sequence ASC",
                    params,
                ).fetchall()
        except sqlite3.Error as exc:
            raise _database_error("查询到期任务失败", exc) from exc
        return [_row_to_job(row) for row in rows]

    def delete_terminal_jobs(self, job_ids: list[str]) -> int:
        if not job_ids:
            return 0
        terminal_values = [status.value for status in TERMINAL_STATUSES]
        deleted = 0
        try:
            with self._write_transaction() as connection:
                for start in range(0, len(job_ids), 500):
                    batch = job_ids[start : start + 500]
                    id_placeholders = ", ".join("?" for _ in batch)
                    status_placeholders = ", ".join(
                        "?" for _ in terminal_values
                    )
                    result = connection.execute(
                        f"DELETE FROM replay_jobs WHERE id IN ({id_placeholders}) "
                        f"AND status IN ({status_placeholders})",
                        [*batch, *terminal_values],
                    )
                    deleted += result.rowcount
        except sqlite3.Error as exc:
            raise _database_error("删除到期任务失败", exc) from exc
        return deleted

    def queue_position(self, job_id: str) -> int | None:
        try:
            with self._read_connection() as connection:
                row = self._select_one(connection, job_id)
                if row["status"] != JobStatus.QUEUED.value:
                    return None
                ahead = connection.execute(
                    "SELECT COUNT(*) FROM replay_jobs "
                    "WHERE status = ? AND sequence <= ?",
                    (JobStatus.QUEUED.value, row["sequence"]),
                ).fetchone()[0]
                return int(ahead)
        except ApiError:
            raise
        except sqlite3.Error as exc:
            raise _database_error("计算排队位置失败", exc) from exc

    def claim_next(self) -> ReplayJob | None:
        now = _now_text()
        try:
            with self._write_transaction() as connection:
                active = connection.execute(
                    "SELECT 1 FROM replay_jobs WHERE status IN (?, ?) LIMIT 1",
                    (JobStatus.RUNNING.value, JobStatus.CANCELLING.value),
                ).fetchone()
                if active is not None:
                    return None
                row = connection.execute(
                    "SELECT * FROM replay_jobs WHERE status = ? "
                    "ORDER BY sequence ASC LIMIT 1",
                    (JobStatus.QUEUED.value,),
                ).fetchone()
                if row is None:
                    return None
                updated = connection.execute(
                    "UPDATE replay_jobs SET status = ?, started_at = ? "
                    "WHERE id = ? AND status = ?",
                    (
                        JobStatus.RUNNING.value,
                        now,
                        row["id"],
                        JobStatus.QUEUED.value,
                    ),
                )
                if updated.rowcount != 1:
                    raise ApiError("JOB_STATE_CONFLICT", "领取任务时状态已改变", 409)
                return _row_to_job(self._select_one(connection, row["id"]))
        except ApiError:
            raise
        except sqlite3.Error as exc:
            raise _database_error("领取任务失败", exc) from exc

    def request_cancel(self, job_id: str) -> ReplayJob:
        now = _now_text()
        try:
            with self._write_transaction() as connection:
                row = self._select_one(connection, job_id)
                status = JobStatus(row["status"])
                if status == JobStatus.QUEUED:
                    connection.execute(
                        "UPDATE replay_jobs SET status = ?, finished_at = ?, "
                        "cancel_requested_at = ? WHERE id = ?",
                        (JobStatus.CANCELLED.value, now, now, job_id),
                    )
                elif status == JobStatus.RUNNING:
                    connection.execute(
                        "UPDATE replay_jobs SET status = ?, cancel_requested_at = ? WHERE id = ?",
                        (JobStatus.CANCELLING.value, now, job_id),
                    )
                elif status == JobStatus.CANCELLING:
                    return _row_to_job(row)
                else:
                    raise ApiError(
                        "JOB_ALREADY_FINISHED",
                        f"任务已经结束，不能取消: {job_id}",
                        409,
                    )
                return _row_to_job(self._select_one(connection, job_id))
        except ApiError:
            raise
        except sqlite3.Error as exc:
            raise _database_error("取消任务失败", exc) from exc

    def finish_job(
        self,
        job_id: str,
        status: JobStatus,
        *,
        exit_code: int | None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> ReplayJob:
        if status not in TERMINAL_STATUSES:
            raise ValueError(f"finish_job 需要终态，收到 {status.value}")
        try:
            with self._write_transaction() as connection:
                updated = connection.execute(
                    """
                    UPDATE replay_jobs
                    SET status = ?, finished_at = ?, exit_code = ?, error_code = ?,
                        error_message = ?
                    WHERE id = ? AND status IN (?, ?)
                    """,
                    (
                        status.value,
                        _now_text(),
                        exit_code,
                        error_code,
                        error_message,
                        job_id,
                        JobStatus.RUNNING.value,
                        JobStatus.CANCELLING.value,
                    ),
                )
                if updated.rowcount != 1:
                    if connection.execute(
                        "SELECT 1 FROM replay_jobs WHERE id = ?", (job_id,)
                    ).fetchone() is None:
                        raise ApiError("JOB_NOT_FOUND", f"任务不存在: {job_id}", 404)
                    raise ApiError("JOB_STATE_CONFLICT", "结束任务时状态不允许转换", 409)
                return _row_to_job(self._select_one(connection, job_id))
        except ApiError:
            raise
        except sqlite3.Error as exc:
            raise _database_error("结束任务失败", exc) from exc

    def recover_interrupted(self) -> int:
        try:
            with self._write_transaction() as connection:
                updated = connection.execute(
                    """
                    UPDATE replay_jobs
                    SET status = ?, finished_at = ?, error_code = ?, error_message = ?
                    WHERE status IN (?, ?)
                    """,
                    (
                        JobStatus.INTERRUPTED.value,
                        _now_text(),
                        "SERVICE_RESTARTED",
                        "服务重启，未完成任务不会自动重放",
                        JobStatus.RUNNING.value,
                        JobStatus.CANCELLING.value,
                    ),
                )
                return updated.rowcount
        except sqlite3.Error as exc:
            raise _database_error("恢复中断任务失败", exc) from exc

    def service_state(self) -> tuple[str | None, int]:
        try:
            with self._read_connection() as connection:
                active = connection.execute(
                    "SELECT id FROM replay_jobs WHERE status IN (?, ?) "
                    "ORDER BY sequence ASC LIMIT 1",
                    (JobStatus.RUNNING.value, JobStatus.CANCELLING.value),
                ).fetchone()
                queued = connection.execute(
                    "SELECT COUNT(*) FROM replay_jobs WHERE status = ?",
                    (JobStatus.QUEUED.value,),
                ).fetchone()[0]
        except sqlite3.Error as exc:
            raise _database_error("查询服务任务状态失败", exc) from exc
        return (str(active["id"]) if active is not None else None, int(queued))

    def healthcheck(self) -> bool:
        try:
            with self._read_connection() as connection:
                return connection.execute("SELECT 1").fetchone()[0] == 1
        except sqlite3.Error:
            return False

    def _select_one(self, connection: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM replay_jobs WHERE id = ?", (job_id,)
        ).fetchone()
        if row is None:
            raise ApiError("JOB_NOT_FOUND", f"任务不存在: {job_id}", 404)
        return row

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.db_path, timeout=5.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA busy_timeout=5000")
        return connection

    @contextmanager
    def _read_connection(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _write_transaction(self) -> Iterator[sqlite3.Connection]:
        connection = self._connect()
        try:
            connection.execute("BEGIN IMMEDIATE")
            yield connection
            connection.commit()
        except BaseException:
            connection.rollback()
            raise
        finally:
            connection.close()


def _row_to_job(row: sqlite3.Row) -> ReplayJob:
    params_rows = json.loads(row["params_json"]) if row["params_json"] is not None else None
    return ReplayJob(
        sequence=int(row["sequence"]),
        id=str(row["id"]),
        script_path=Path(row["script_path"]),
        status=JobStatus(row["status"]),
        params_rows=params_rows,
        created_at=_parse_time(row["created_at"]),
        started_at=_parse_optional_time(row["started_at"]),
        finished_at=_parse_optional_time(row["finished_at"]),
        exit_code=row["exit_code"],
        error_code=row["error_code"],
        error_message=row["error_message"],
        log_path=Path(row["log_path"]),
        control_path=Path(row["control_path"]),
        cancel_requested_at=_parse_optional_time(row["cancel_requested_at"]),
    )


def _now_text() -> str:
    return datetime.now(timezone.utc).isoformat()


def _time_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")
    return value.isoformat()


def _parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def _parse_optional_time(value: str | None) -> datetime | None:
    return _parse_time(value) if value else None


def _database_error(message: str, exc: sqlite3.Error) -> ApiError:
    return ApiError("DATABASE_ERROR", f"{message}: {exc}", 500)
