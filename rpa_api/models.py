from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

from rpa_api.errors import ApiError


class JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLING = "cancelling"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


TERMINAL_STATUSES = frozenset(
    {
        JobStatus.SUCCEEDED,
        JobStatus.FAILED,
        JobStatus.CANCELLED,
        JobStatus.INTERRUPTED,
    }
)


@dataclass(frozen=True)
class ReplayJob:
    sequence: int
    id: str
    script_path: Path
    status: JobStatus
    params_rows: list[dict[str, Any]] | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    exit_code: int | None
    error_code: str | None
    error_message: str | None
    log_path: Path
    control_path: Path
    cancel_requested_at: datetime | None


@dataclass(frozen=True)
class ExecutionResult:
    exit_code: int
    stop_reason: str | None
    forced: bool


@dataclass(frozen=True)
class JobFiles:
    directory: Path
    metadata_path: Path
    log_path: Path
    control_path: Path
    artifacts_path: Path


def normalize_params(value: object, max_rows: int) -> list[dict[str, Any]] | None:
    """Normalize one params object or an array of objects into independent rows."""
    if value is None:
        return None
    if isinstance(value, dict):
        rows: list[object] = [value]
    elif isinstance(value, list):
        if not value:
            raise ApiError("INVALID_PARAMS", "params 数组不能为空", 400)
        rows = value
    else:
        raise ApiError("INVALID_PARAMS", "params 必须是 JSON 对象或对象数组", 400)

    if len(rows) > max_rows:
        raise ApiError(
            "INVALID_PARAMS",
            f"params 行数不能超过 {max_rows}",
            400,
            {"max_params_rows": max_rows, "actual_rows": len(rows)},
        )

    normalized: list[dict[str, Any]] = []
    for index, row in enumerate(rows, 1):
        if not isinstance(row, dict):
            raise ApiError(
                "INVALID_PARAMS",
                f"params 第 {index} 行必须是 JSON 对象",
                400,
                {"row": index},
            )
        normalized.append(dict(row))
    return normalized
