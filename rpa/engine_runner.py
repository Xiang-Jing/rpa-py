from __future__ import annotations

import importlib.util
import inspect
import uuid
from pathlib import Path
from types import ModuleType


def _load_module(script_path: Path) -> ModuleType:
    name = f"rpa_replay_{uuid.uuid4().hex}"
    spec = importlib.util.spec_from_file_location(name, script_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本: {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run_script(script_path: Path, params_rows: list[dict] | None) -> None:
    module = _load_module(script_path)
    if params_rows is None:
        entrypoint = getattr(module, "run", None)
        if not callable(entrypoint):
            raise RuntimeError("脚本没有可调用的 run()")
        entrypoint()
        return
    entrypoint = getattr(module, "run_once", None)
    if not callable(entrypoint):
        raise RuntimeError("脚本没有可调用的 run_once()")
    signature = inspect.signature(entrypoint)
    for index, row in enumerate(params_rows, 1):
        signature.bind(**row)
        print(f"=== 执行参数行 {index}/{len(params_rows)} ===", flush=True)
        entrypoint(**row)
