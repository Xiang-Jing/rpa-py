from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

from rpa_api.models import JobFiles


_INVALID_WINDOWS_CHARACTERS = re.compile(r'[\x00-\x1f<>:"/\\|?*]')
_WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}
_MAX_COMPONENT_LENGTH = 64


def safe_component(value: str) -> str:
    """Return a bounded path component that is valid on Windows."""
    component = _INVALID_WINDOWS_CHARACTERS.sub("_", str(value)).rstrip(". ")
    if not component or component in {".", ".."}:
        component = "flow"
    if component.split(".", 1)[0].upper() in _WINDOWS_RESERVED_NAMES:
        component = f"_{component}"
    component = component[:_MAX_COMPONENT_LENGTH].rstrip(". ")
    return component or "flow"


def derive_flow_name(script_path: Path) -> str:
    path = Path(script_path)
    if path.name.casefold() == "run.py" and path.parent.name:
        return path.parent.name
    return path.stem or "flow"


def make_job_files(
    data_dir: Path,
    job_id: str,
    flow_name: str,
    created_at: datetime,
) -> JobFiles:
    _require_aware(created_at)
    local_created_at = created_at.astimezone()
    data_directory = Path(data_dir).absolute()
    resolved_data_dir = data_directory.resolve()
    declared_jobs_root = data_directory / "jobs"
    declared_jobs_root.mkdir(parents=True, exist_ok=True)
    jobs_root = declared_jobs_root.resolve()
    _assert_contained(jobs_root, resolved_data_dir)

    date_directory = declared_jobs_root / local_created_at.strftime("%Y-%m-%d")
    _assert_contained(date_directory.resolve(), jobs_root)
    date_directory.mkdir(parents=True, exist_ok=True)

    time_text = local_created_at.strftime("%H-%M-%S")
    uuid_text = re.sub(r"[^A-Za-z0-9]", "", job_id)
    if len(uuid_text) < 8:
        raise ValueError("job_id must contain at least 8 letters or digits")
    safe_flow_name = safe_component(flow_name)

    lengths = list(range(8, len(uuid_text) + 1, 4))
    if lengths[-1] != len(uuid_text):
        lengths.append(len(uuid_text))
    candidates = (
        f"{time_text}__{safe_flow_name}__{uuid_text[:length]}" for length in lengths
    )
    directory = _create_unique_directory(date_directory, candidates)

    return JobFiles(
        directory=directory,
        metadata_path=directory / "job.json",
        log_path=directory / "replay.log",
        control_path=directory / "control.json",
        artifacts_path=directory / "artifacts",
    )


def write_job_metadata(
    path: Path,
    *,
    job_id: str,
    flow_name: str,
    requested_script: str,
    resolved_script_path: Path,
    engine_version: str,
    created_at: datetime,
) -> None:
    _require_aware(created_at)
    metadata = {
        "job_id": job_id,
        "flow_name": flow_name,
        "requested_script": requested_script,
        "resolved_script_path": str(Path(resolved_script_path).resolve()),
        "engine_version": engine_version,
        "created_at": created_at.isoformat(),
    }
    _write_text_atomic(
        Path(path),
        json.dumps(metadata, ensure_ascii=False, indent=2) + "\n",
    )


def write_replay_header(
    path: Path,
    *,
    job_id: str,
    flow_name: str,
    resolved_script_path: Path,
    engine_version: str,
    created_at: datetime,
) -> None:
    _require_aware(created_at)
    header = (
        f"任务ID: {job_id}\n"
        f"流程名: {flow_name}\n"
        f"脚本路径: {Path(resolved_script_path).resolve()}\n"
        f"Engine版本: {engine_version}\n"
        f"开始时间: {created_at.astimezone().isoformat()}\n"
        f"{'-' * 72}\n"
    )
    _write_text_atomic(Path(path), header)


def _create_unique_directory(date_directory: Path, candidates) -> Path:
    resolved_date_directory = date_directory.resolve()
    last_name = ""
    for name in candidates:
        last_name = name
        candidate = date_directory / name
        _assert_contained(candidate.resolve(), resolved_date_directory)
        try:
            candidate.mkdir()
        except FileExistsError:
            continue
        return candidate

    counter = 2
    while True:
        candidate = date_directory / f"{last_name}__{counter}"
        _assert_contained(candidate.resolve(), resolved_date_directory)
        try:
            candidate.mkdir()
        except FileExistsError:
            counter += 1
            continue
        return candidate


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    resolved_parent = path.parent.resolve()
    resolved_path = path.resolve()
    _assert_contained(resolved_path, resolved_parent)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="\n",
            prefix=f".{path.name}.",
            suffix=".tmp",
            dir=resolved_parent,
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, resolved_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def _require_aware(value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("created_at must be timezone-aware")


def _assert_contained(path: Path, parent: Path) -> None:
    if path != parent and not path.is_relative_to(parent):
        raise ValueError(f"path escapes job workspace: {path}")
