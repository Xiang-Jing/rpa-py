from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from rpa.portable import detect_portable_root


@dataclass(frozen=True)
class BuildVersion:
    version: str
    build_date: str
    platform: str
    source_commit: str


def read_version(root: Path | None = None) -> BuildVersion:
    package_root = detect_portable_root() if root is None else Path(root).resolve()
    path = package_root / "VERSION"
    try:
        values = _parse_version_text(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"VERSION 文件不存在: {path}") from exc
    except (OSError, UnicodeError) as exc:
        raise ValueError(f"VERSION 文件无法读取: {path}: {exc}") from exc

    version = values.get("version", "").strip()
    if not version:
        raise ValueError(f"VERSION 中的 version 不能为空: {path}")
    source_mode = not bool(getattr(sys, "frozen", False))
    defaults = {
        "build_date": "development",
        "platform": "source",
        "source_commit": "development",
    }
    metadata: dict[str, str] = {}
    for field, default in defaults.items():
        value = values.get(field, "").strip()
        if not value:
            if not source_mode:
                raise ValueError(f"VERSION 中的 {field} 不能为空: {path}")
            value = default
        metadata[field] = value
    return BuildVersion(version=version, **metadata)


def _parse_version_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError(f"VERSION 第 {line_number} 行缺少等号")
        key, value = line.split("=", 1)
        key = key.strip()
        if not key:
            raise ValueError(f"VERSION 第 {line_number} 行键名为空")
        values[key] = value.strip()
    return values
