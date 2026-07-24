from __future__ import annotations

import json
import sys
import traceback
from pathlib import Path
from typing import Any

from rpa.engine_runner import run_script


def _read_payload() -> list[dict[str, Any]] | None:
    raw = sys.stdin.read()
    payload = json.loads(raw)
    if not isinstance(payload, dict) or "params" not in payload:
        raise RuntimeError("runner stdin 必须包含 params 字段")
    rows = payload["params"]
    if rows is None:
        return None
    if not isinstance(rows, list) or not rows or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("runner params 必须是非空对象数组或 null")
    return rows


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("用法: python -m rpa_api.runner <run.py>", file=sys.stderr)
        return 2
    try:
        script_path = Path(args[0]).resolve(strict=True)
        run_script(script_path, _read_payload())
        return 0
    except KeyboardInterrupt:
        print("回放已停止", file=sys.stderr)
        return 130
    except BaseException:
        traceback.print_exc(file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
