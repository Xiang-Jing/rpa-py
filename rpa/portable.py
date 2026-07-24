from __future__ import annotations

import os
import sys
from pathlib import Path


def detect_portable_root(
    *,
    frozen: bool | None = None,
    executable: str | Path | None = None,
    source_file: str | Path | None = None,
) -> Path:
    frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    if frozen:
        exe = Path(sys.executable if executable is None else executable).resolve()
        return exe.parent.parent
    module_file = Path(__file__ if source_file is None else source_file).resolve()
    return module_file.parent.parent


def resolve_portable_path(value: str, root: Path, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} 必须是非空路径字符串")
    candidate = Path(value.strip())
    return (candidate if candidate.is_absolute() else root / candidate).resolve()


def materialize_config(config_path: Path, example_path: Path) -> Path:
    if config_path.exists():
        return config_path
    if not example_path.is_file():
        raise FileNotFoundError(
            f"配置文件和示例配置均不存在: {config_path}; {example_path}"
        )
    config_path.parent.mkdir(parents=True, exist_ok=True)
    temporary = config_path.with_suffix(config_path.suffix + ".tmp")
    temporary.write_bytes(example_path.read_bytes())
    os.replace(temporary, config_path)
    return config_path
