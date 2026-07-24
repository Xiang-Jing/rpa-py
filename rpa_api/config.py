from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rpa.portable import (
    detect_portable_root,
    materialize_config,
    resolve_portable_path,
)
from rpa_api.errors import ApiError


PORTABLE_ROOT = detect_portable_root()
PROJECT_ROOT = PORTABLE_ROOT  # Legacy module-level import compatibility.
DEFAULT_CONFIG_PATH = PORTABLE_ROOT / "config" / "rpa_api.json"
DIRECTORY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
RESERVED_MOUNT_NAMES = frozenset(
    {"api", "health", "docs", "redoc", "openapi.json"}
)


@dataclass(frozen=True)
class ApiConfig:
    portable_root: Path
    config_path: Path
    host: str
    port: int
    default_script_root: Path
    allowed_script_roots: tuple[Path, ...]
    engine_executable: Path
    data_dir: Path
    cancel_grace_seconds: float
    shutdown_grace_seconds: float
    job_timeout_seconds: float
    max_queue_size: int
    max_params_rows: int
    job_retention_days: int
    log_retention_days: int
    upload_directories: tuple[str, ...] = ("static",)
    download_directories: tuple[str, ...] = ("static",)
    max_upload_size_bytes: int = 104857600
    max_archive_entries: int = 10000
    max_extracted_size_bytes: int = 1073741824

    def __post_init__(self) -> None:
        object.__setattr__(self, "portable_root", self.portable_root.resolve())
        object.__setattr__(self, "config_path", self.config_path.resolve())
        object.__setattr__(
            self, "default_script_root", self.default_script_root.resolve()
        )
        object.__setattr__(
            self,
            "allowed_script_roots",
            tuple(path.resolve() for path in self.allowed_script_roots),
        )
        object.__setattr__(
            self, "engine_executable", self.engine_executable.resolve()
        )
        object.__setattr__(self, "data_dir", self.data_dir.resolve())

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        *,
        portable_root: Path | None = None,
    ) -> "ApiConfig":
        root = (
            detect_portable_root()
            if portable_root is None
            else Path(portable_root).resolve()
        )
        config_path = root / "config" / "rpa_api.json" if path is None else Path(path)
        if not config_path.is_absolute():
            config_path = root / config_path
        config_path = config_path.resolve()
        example_path = config_path.with_name(
            f"{config_path.stem}.example{config_path.suffix}"
        )
        try:
            materialize_config(config_path, example_path)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ApiError(
                "INVALID_CONFIG",
                f"无法读取配置文件 {config_path}: {exc}",
                500,
            ) from exc
        if not isinstance(raw, dict):
            raise ApiError("INVALID_CONFIG", "配置文件顶层必须是 JSON 对象", 500)

        host = raw.get("host", "0.0.0.0")
        if not isinstance(host, str) or not host.strip():
            raise ApiError("INVALID_CONFIG", "host 必须是非空字符串", 500)
        port = _positive_int(raw.get("port", 8000), "port", maximum=65535)

        default_root = _resolve_path(
            raw.get("default_script_root", "flows"), root, "default_script_root"
        )
        allowed_values = raw.get("allowed_script_roots")
        if not isinstance(allowed_values, list) or not allowed_values:
            raise ApiError("INVALID_CONFIG", "allowed_script_roots 必须是非空列表", 500)
        allowed_roots = tuple(
            _resolve_path(value, root, f"allowed_script_roots[{index}]")
            for index, value in enumerate(allowed_values)
        )
        if not any(default_root.is_relative_to(item) for item in allowed_roots):
            raise ApiError(
                "INVALID_CONFIG",
                "default_script_root 必须位于 allowed_script_roots 中",
                500,
            )

        data_dir = _resolve_path(raw.get("data_dir", "var/rpa_api"), root, "data_dir")
        if any(data_dir.is_relative_to(item) for item in allowed_roots):
            raise ApiError(
                "INVALID_CONFIG",
                "data_dir 不能位于任何 allowed_script_roots 内",
                500,
            )

        return cls(
            portable_root=root,
            config_path=config_path,
            host=host.strip(),
            port=port,
            default_script_root=default_root,
            allowed_script_roots=allowed_roots,
            engine_executable=_resolve_path(
                raw.get("engine_executable", "app/RpaEngine.exe"),
                root,
                "engine_executable",
            ),
            data_dir=data_dir,
            cancel_grace_seconds=_positive_number(
                raw.get("cancel_grace_seconds", 5), "cancel_grace_seconds"
            ),
            shutdown_grace_seconds=_positive_number(
                raw.get("shutdown_grace_seconds", 15), "shutdown_grace_seconds"
            ),
            job_timeout_seconds=_positive_number(
                raw.get("job_timeout_seconds", 3600), "job_timeout_seconds"
            ),
            max_queue_size=_positive_int(raw.get("max_queue_size", 100), "max_queue_size"),
            max_params_rows=_positive_int(raw.get("max_params_rows", 1000), "max_params_rows"),
            job_retention_days=_positive_int(
                raw.get("job_retention_days", 15), "job_retention_days"
            ),
            log_retention_days=_positive_int(
                raw.get("log_retention_days", 15), "log_retention_days"
            ),
            upload_directories=_directory_names(
                raw.get("upload_directories", ["static"]), "upload_directories"
            ),
            download_directories=_directory_names(
                raw.get("download_directories", ["static"]), "download_directories"
            ),
            max_upload_size_bytes=_positive_int(
                raw.get("max_upload_size_bytes", 104857600),
                "max_upload_size_bytes",
            ),
            max_archive_entries=_positive_int(
                raw.get("max_archive_entries", 10000),
                "max_archive_entries",
            ),
            max_extracted_size_bytes=_positive_int(
                raw.get("max_extracted_size_bytes", 1073741824),
                "max_extracted_size_bytes",
            ),
        )


def _resolve_path(value: Any, root: Path, field: str) -> Path:
    try:
        return resolve_portable_path(value, root, field)
    except ValueError as exc:
        raise ApiError("INVALID_CONFIG", str(exc), 500) from exc


def _positive_int(value: Any, field: str, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ApiError("INVALID_CONFIG", f"{field} 必须是正整数", 500)
    if maximum is not None and value > maximum:
        raise ApiError("INVALID_CONFIG", f"{field} 不能超过 {maximum}", 500)
    return value


def _positive_number(value: Any, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ApiError("INVALID_CONFIG", f"{field} 必须是正数", 500)
    return float(value)


def _directory_names(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ApiError("INVALID_CONFIG", f"{field} 必须是列表", 500)
    result: list[str] = []
    normalized_names: set[str] = set()
    for index, item in enumerate(value):
        if (
            not isinstance(item, str)
            or not DIRECTORY_NAME_PATTERN.fullmatch(item)
            or item.lower() in RESERVED_MOUNT_NAMES
        ):
            raise ApiError(
                "INVALID_CONFIG",
                f"{field}[{index}] 必须是安全的非保留目录名",
                500,
            )
        normalized_name = item.casefold()
        if normalized_name in normalized_names:
            raise ApiError(
                "INVALID_CONFIG",
                f"{field} 不能包含重复目录 {item}",
                500,
            )
        result.append(item)
        normalized_names.add(normalized_name)
    return tuple(result)
