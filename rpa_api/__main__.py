from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Sequence

import uvicorn

from rpa_api.app import ENGINE_VERSION, create_app
from rpa_api.config import ApiConfig, DEFAULT_CONFIG_PATH
from rpa_api.instance import InstanceController, ServiceStatus, ShutdownMonitor
from rpa_api.repository import JobRepository


def serve(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    config = ApiConfig.load(config_path)
    controller = _make_controller(config)
    controller.acquire()
    monitor: ShutdownMonitor | None = None
    try:
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(config),
                host=config.host,
                port=config.port,
                log_config=None,
            )
        )
        monitor = ShutdownMonitor(
            controller, on_stop=lambda: setattr(server, "should_exit", True)
        )
        monitor.start()
        server.run()
        return 0
    finally:
        if monitor is not None:
            monitor.stop(timeout=2)
        controller.release()


def start_service(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    config = ApiConfig.load(config_path)
    controller = _make_controller(config)
    status = controller.status()
    if status.state == "running":
        print(f"RPA API 已在运行: {status.url} (PID {status.pid})")
        return 0
    command = _serve_command(config.config_path)
    popen_kwargs: dict[str, object] = {
        "cwd": str(config.portable_root),
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.STDOUT,
        "close_fds": True,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = (
            subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NO_WINDOW
        )
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
        popen_kwargs["startupinfo"] = startupinfo
    subprocess.Popen(command, **popen_kwargs)
    deadline = time.monotonic() + config.shutdown_grace_seconds
    while time.monotonic() < deadline:
        status = controller.status()
        if status.state == "running" and _health_is_ready(status.url):
            print(f"RPA API 启动成功: {status.url} (PID {status.pid})")
            return 0
        time.sleep(0.1)
    controller.request_stop(grace_seconds=min(2.0, config.shutdown_grace_seconds))
    print("RPA API 启动失败：限定时间内未通过健康检查", file=sys.stderr)
    return 1


def stop_service(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    config = ApiConfig.load(config_path)
    result = _make_controller(config).request_stop(
        grace_seconds=config.shutdown_grace_seconds
    )
    print(result.message)
    return 0 if result.state in {"stopped", "forced", "requested"} else 1


def status_service(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    config = ApiConfig.load(config_path)
    controller = _make_controller(config)
    status = controller.status()
    if status.state != "running":
        print("RPA API 未运行")
        return 1
    repository = JobRepository(config.data_dir / "jobs.sqlite3")
    repository.initialize()
    status = controller.status(repository=repository)
    _print_status(status)
    return 0


def main(config_path: Path = DEFAULT_CONFIG_PATH) -> int:
    """Backward-compatible source entry point: start serving in the foreground."""
    return serve(config_path)


def cli(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="RpaApi")
    parser.add_argument(
        "command",
        nargs="?",
        default="serve",
        choices=("serve", "start", "stop", "status"),
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH)
    parser.add_argument("--version", action="store_true")
    args = parser.parse_args(argv)
    if args.version:
        print(ENGINE_VERSION)
        return 0
    handlers = {
        "serve": serve,
        "start": start_service,
        "stop": stop_service,
        "status": status_service,
    }
    try:
        return handlers[args.command](args.config)
    except (OSError, RuntimeError) as exc:
        print(f"RPA API 操作失败: {exc}", file=sys.stderr)
        return 1


def _make_controller(config: ApiConfig) -> InstanceController:
    return InstanceController(
        config.data_dir,
        host=config.host,
        port=config.port,
        version=ENGINE_VERSION,
    )


def _serve_command(config_path: Path) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "serve", "--config", str(config_path)]
    return [
        sys.executable,
        "-m",
        "rpa_api",
        "serve",
        "--config",
        str(config_path),
    ]


def _health_is_ready(url: str | None) -> bool:
    if not url:
        return False
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=1) as response:
            return response.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _print_status(status: ServiceStatus) -> None:
    print("RPA API 正在运行")
    print(f"PID: {status.pid}")
    print(f"地址: {status.url}")
    print(f"启动时间: {status.started_at}")
    print(f"版本: {status.version}")
    print(f"当前任务: {status.current_job_id or '-'}")
    print(f"排队数量: {status.queue_length}")


if __name__ == "__main__":
    raise SystemExit(cli())
