from __future__ import annotations

import ast
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rpa_api.config import ApiConfig
from rpa_api.errors import ApiError


@dataclass(frozen=True)
class ScriptContract:
    path: Path
    has_run: bool
    has_run_once: bool
    has_params_file: bool


def resolve_script(value: str, config: ApiConfig) -> ScriptContract:
    if not isinstance(value, str) or not value.strip():
        raise ApiError("SCRIPT_NOT_FOUND", "script 必须是非空路径", 404)

    raw = value.strip()
    input_path = Path(raw)
    is_bare_id = len(input_path.parts) == 1 and input_path.suffix.lower() != ".py"
    candidate = config.default_script_root / input_path if is_bare_id else input_path
    if not candidate.is_absolute():
        candidate = config.portable_root / candidate
    if candidate.is_dir():
        candidate = candidate / "run.py"
    try:
        path = candidate.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ApiError(
            "SCRIPT_NOT_FOUND",
            f"找不到回放脚本: {candidate}",
            404,
        ) from exc

    if not path.is_file():
        raise ApiError("SCRIPT_NOT_FOUND", f"回放脚本不是文件: {path}", 404)
    if path.suffix.lower() != ".py":
        raise ApiError("SCRIPT_NOT_PYTHON", f"回放脚本必须是 .py 文件: {path}", 422)
    if not any(path.is_relative_to(root) for root in config.allowed_script_roots):
        raise ApiError(
            "SCRIPT_OUTSIDE_ALLOWED_ROOTS",
            f"脚本不在允许目录内: {path}",
            403,
        )

    try:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    except (OSError, UnicodeError, SyntaxError) as exc:
        raise ApiError("SCRIPT_INVALID", f"脚本无法解析: {path}: {exc}", 422) from exc

    names = {
        node.name
        for node in tree.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    }
    return ScriptContract(
        path=path,
        has_run="run" in names,
        has_run_once="run_once" in names,
        has_params_file=path.with_name("params.json").is_file(),
    )


def validate_script_request(
    contract: ScriptContract,
    params_rows: list[dict[str, Any]] | None,
) -> None:
    if params_rows is None:
        if contract.has_params_file:
            raise ApiError(
                "PARAMS_REQUIRED",
                "该脚本需要 params，请在请求体中传入",
                422,
            )
        if not contract.has_run:
            raise ApiError(
                "SCRIPT_ENTRYPOINT_MISSING",
                "无参数脚本必须定义顶层 run()",
                422,
            )
        return
    if not contract.has_run_once:
        raise ApiError(
            "PARAMS_NOT_SUPPORTED",
            "请求传入了 params，但脚本没有定义顶层 run_once()",
            422,
        )
