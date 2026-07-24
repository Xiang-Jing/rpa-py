from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import traceback
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from typing import Sequence

from rpa.engine_config import EngineConfig
from rpa.engine_runner import run_script
from rpa.logging_utils import (
    configure_dated_logging,
    delete_dated_logs,
)


CLI_COMMANDS = ("record", "generate", "enrich")
_STD_INPUT_HANDLE = -10
_STD_OUTPUT_HANDLE = -11
_STD_ERROR_HANDLE = -12
_DUPLICATE_SAME_ACCESS = 0x00000002


def build_self_command(
    args: Sequence[str],
    frozen: bool | None = None,
    executable: str | Path | None = None,
) -> list[str]:
    is_frozen = bool(getattr(sys, "frozen", False)) if frozen is None else frozen
    engine = str(sys.executable if executable is None else executable)
    prefix = [engine] if is_frozen else [engine, "-m", "rpa.engine_main"]
    return [*prefix, *args]


def _load_kernel32():
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetStdHandle.argtypes = [wintypes.DWORD]
    kernel32.GetStdHandle.restype = wintypes.HANDLE
    kernel32.GetCurrentProcess.argtypes = []
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.DuplicateHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.HANDLE,
        wintypes.HANDLE,
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.DWORD,
        wintypes.BOOL,
        wintypes.DWORD,
    ]
    kernel32.DuplicateHandle.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    return kernel32


def _duplicate_windows_standard_handle(std_handle: int, kernel32) -> int | None:
    import ctypes
    from ctypes import wintypes

    original = kernel32.GetStdHandle(std_handle & 0xFFFFFFFF)
    original_value = getattr(original, "value", original)
    invalid_handle = ctypes.c_void_p(-1).value
    if original_value in (None, 0, invalid_handle):
        return None

    current_process = kernel32.GetCurrentProcess()
    duplicate = wintypes.HANDLE()
    if not kernel32.DuplicateHandle(
        current_process,
        original_value,
        current_process,
        ctypes.byref(duplicate),
        0,
        False,
        _DUPLICATE_SAME_ACCESS,
    ):
        raise ctypes.WinError(ctypes.get_last_error())
    return int(duplicate.value)


def _open_windows_standard_stream(
    std_handle: int,
    mode: str,
    *,
    kernel32=None,
    open_osfhandle=None,
    fdopen=None,
):
    if mode not in ("r", "w"):
        raise ValueError(f"unsupported standard stream mode: {mode}")
    if kernel32 is None:
        kernel32 = _load_kernel32()
    duplicate = _duplicate_windows_standard_handle(std_handle, kernel32)
    if duplicate is None:
        return None

    if open_osfhandle is None:
        import msvcrt

        open_osfhandle = msvcrt.open_osfhandle
    if fdopen is None:
        fdopen = os.fdopen
    access = os.O_RDONLY if mode == "r" else os.O_WRONLY
    flags = access | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    try:
        descriptor = open_osfhandle(duplicate, flags)
    except BaseException:
        kernel32.CloseHandle(duplicate)
        raise
    try:
        return fdopen(
            descriptor,
            mode,
            buffering=1,
            encoding="utf-8",
            errors="replace",
            newline=None,
        )
    except BaseException:
        os.close(descriptor)
        raise


def _restore_frozen_standard_streams(args: Sequence[str]) -> None:
    if os.name != "nt" or not bool(getattr(sys, "frozen", False)):
        return
    gui_only = not args or args[0] == "gui"
    force_utf8_streams = bool(args and args[0] == "run-job")
    specifications = (
        ("stdin", _STD_INPUT_HANDLE, "r"),
        ("stdout", _STD_OUTPUT_HANDLE, "w"),
        ("stderr", _STD_ERROR_HANDLE, "w"),
    )
    for attribute, std_handle, mode in specifications:
        if getattr(sys, attribute) is not None and not force_utf8_streams:
            continue
        stream = _open_windows_standard_stream(std_handle, mode)
        if stream is None:
            if not gui_only:
                raise RuntimeError(
                    f"冻结引擎的继承标准流不可用: sys.{attribute}"
                )
            stream = open(
                os.devnull,
                mode,
                encoding="utf-8",
                errors="replace",
            )
        setattr(sys, attribute, stream)


def _read_payload() -> list[dict] | None:
    payload = json.loads(sys.stdin.read())
    if not isinstance(payload, dict) or "params" not in payload:
        raise RuntimeError("engine stdin 必须包含 params 字段")
    rows = payload["params"]
    if rows is None:
        return None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise RuntimeError("engine params 必须是对象数组或 null")
    return rows


def _run_job(script: str, job_dir: str) -> int:
    script_path = Path(script).resolve()
    resolved_job_dir = Path(job_dir).resolve()
    resolved_job_dir.mkdir(parents=True, exist_ok=True)
    log_path = resolved_job_dir / "replay.log"
    with log_path.open("a", encoding="utf-8", newline="") as log:
        with redirect_stdout(log), redirect_stderr(log):
            try:
                if not script_path.is_file():
                    raise FileNotFoundError(f"找不到回放脚本: {script_path}")
                run_script(script_path, _read_payload())
                return 0
            except KeyboardInterrupt:
                print("回放已停止", file=sys.stderr, flush=True)
                return 130
            except BaseException:
                traceback.print_exc(file=sys.stderr)
                return 1


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="RpaEngine")
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("gui", help="启动桌面工具栏")
    for command in CLI_COMMANDS:
        subparsers.add_parser(command, add_help=False)
    run_job = subparsers.add_parser("run-job", help="在隔离子进程中运行回放脚本")
    run_job.add_argument("--script", required=True)
    run_job.add_argument("--job-dir", required=True)
    return parser


def _configure_engine_logging(config: EngineConfig | None = None):
    resolved = config or EngineConfig.load()
    handler = configure_dated_logging(
        resolved.log_dir,
        "engine",
        retention_days=resolved.log_retention_days,
    )
    try:
        delete_dated_logs(
            resolved.log_dir,
            "engine",
            resolved.log_retention_days,
        )
    except Exception:
        logging.getLogger(__name__).exception("Engine 日志清理失败")
    logging.getLogger(__name__).info("RPA Engine started")
    return handler


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    _restore_frozen_standard_streams(args)
    if argv is None and (not args or args[0] != "run-job"):
        _configure_engine_logging()
    if not args:
        from rpa.ui.toolbar import main as toolbar_main

        return toolbar_main()
    if args[0] in CLI_COMMANDS:
        from rpa.cli import main as cli_main

        return cli_main(args)

    namespace = _build_parser().parse_args(args)
    if namespace.command == "gui":
        from rpa.ui.toolbar import main as toolbar_main

        return toolbar_main()
    return _run_job(namespace.script, namespace.job_dir)


if __name__ == "__main__":
    raise SystemExit(main())
