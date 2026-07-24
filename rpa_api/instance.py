from __future__ import annotations

import json
import logging
import os
import secrets
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

import psutil


LOGGER = logging.getLogger(__name__)


class ProcessLike(Protocol):
    pid: int

    def exe(self) -> str: ...

    def create_time(self) -> float: ...

    def is_running(self) -> bool: ...

    def children(self, recursive: bool = True) -> list[ProcessLike]: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...

    def wait(self, timeout: float | None = None) -> Any: ...


ProcessFactory = Callable[[int], ProcessLike]


@dataclass(frozen=True)
class InstanceInfo:
    pid: int
    process_create_time: float
    executable: str
    token: str
    started_at: str
    host: str
    port: int
    version: str

    @classmethod
    def from_dict(cls, value: object) -> InstanceInfo:
        if not isinstance(value, dict):
            raise ValueError("实例信息必须是 JSON 对象")
        return cls(
            pid=int(value["pid"]),
            process_create_time=float(value["process_create_time"]),
            executable=str(value["executable"]),
            token=str(value["token"]),
            started_at=str(value["started_at"]),
            host=str(value["host"]),
            port=int(value["port"]),
            version=str(value["version"]),
        )


@dataclass(frozen=True)
class StopResult:
    state: str
    message: str


@dataclass(frozen=True)
class ServiceStatus:
    state: str
    pid: int | None = None
    url: str | None = None
    started_at: str | None = None
    version: str | None = None
    current_job_id: str | None = None
    queue_length: int = 0


class InstanceController:
    def __init__(
        self,
        data_dir: Path,
        *,
        host: str,
        port: int,
        version: str,
        executable: Path | None = None,
        pid: int | None = None,
        process_create_time: float | None = None,
        process_factory: ProcessFactory = psutil.Process,
    ) -> None:
        self.data_dir = Path(data_dir).resolve()
        self.instance_path = self.data_dir / "api.instance.json"
        self.lock_path = self.data_dir / "api.instance.lock"
        self.shutdown_request_path = self.data_dir / "api.shutdown.request.json"
        self.host = host
        self.port = port
        self.version = version
        self.pid = os.getpid() if pid is None else pid
        self._process_factory = process_factory
        current_process = process_factory(self.pid)
        self.executable = Path(
            executable if executable is not None else current_process.exe()
        ).resolve()
        if process_create_time is None:
            process_create_time = float(current_process.create_time())
        self.process_create_time = float(process_create_time)
        self.token: str | None = None

    def acquire(self) -> InstanceInfo:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(32)
        self._acquire_lock(token)
        existing = self.read_instance()
        if existing is not None and self._matching_process(existing) is not None:
            self._unlink_owned_lock(token)
            raise RuntimeError(f"RPA API 已经运行，PID={existing.pid}")
        info = InstanceInfo(
            pid=self.pid,
            process_create_time=self.process_create_time,
            executable=str(self.executable),
            token=token,
            started_at=datetime.now(timezone.utc).astimezone().isoformat(),
            host=self.host,
            port=self.port,
            version=self.version,
        )
        try:
            self.instance_path.unlink(missing_ok=True)
            self.shutdown_request_path.unlink(missing_ok=True)
            _write_json_atomic(self.instance_path, asdict(info))
        except BaseException:
            self._unlink_owned_lock(token)
            raise
        self.token = token
        return info

    def read_instance(self) -> InstanceInfo | None:
        try:
            raw = json.loads(self.instance_path.read_text(encoding="utf-8"))
            return InstanceInfo.from_dict(raw)
        except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
            return None
        except (KeyError, TypeError, ValueError):
            return None

    def request_stop(
        self,
        *,
        grace_seconds: float | None = None,
        process_factory: ProcessFactory | None = None,
    ) -> StopResult:
        info = self.read_instance()
        if info is None:
            return StopResult("stopped", "RPA API 未运行")
        factory = self._process_factory if process_factory is None else process_factory
        process = self._matching_process(info, factory)
        if process is None:
            self._unlink_if_same_instance(info)
            return StopResult("stale", "实例记录已失效，未终止任何进程")
        _write_json_atomic(
            self.shutdown_request_path,
            {
                "token": info.token,
                "requested_at": datetime.now(timezone.utc).astimezone().isoformat(),
            },
        )
        if grace_seconds is None or grace_seconds <= 0:
            return StopResult("requested", "已发送停止请求")
        if _wait_until_stopped(info, factory, grace_seconds):
            return StopResult("stopped", "RPA API 已停止")
        process = self._matching_process(info, factory)
        if process is None:
            return StopResult("stopped", "RPA API 已停止")
        _terminate_validated_tree(process, grace_seconds)
        if self._matching_process(info, factory) is not None:
            return StopResult("failed", "RPA API 强制停止失败，请检查进程权限")
        return StopResult("forced", "RPA API 未在限定时间内退出，已强制停止")

    def status(self, *, repository: Any | None = None) -> ServiceStatus:
        info = self.read_instance()
        if info is None:
            return ServiceStatus("stopped")
        if self._matching_process(info) is None:
            self._unlink_if_same_instance(info)
            return ServiceStatus("stale")
        current_job_id = None
        queue_length = 0
        if repository is not None:
            current_job_id, queue_length = repository.service_state()
        display_host = "127.0.0.1" if info.host in {"0.0.0.0", "::"} else info.host
        return ServiceStatus(
            state="running",
            pid=info.pid,
            url=f"http://{display_host}:{info.port}",
            started_at=info.started_at,
            version=info.version,
            current_job_id=current_job_id,
            queue_length=queue_length,
        )

    def release(self) -> None:
        if self.token is None:
            return
        info = self.read_instance()
        if info is None or not secrets.compare_digest(info.token, self.token):
            return
        self.instance_path.unlink(missing_ok=True)
        request_token = _read_request_token(self.shutdown_request_path)
        if request_token is not None and secrets.compare_digest(request_token, self.token):
            self.shutdown_request_path.unlink(missing_ok=True)
        self._unlink_owned_lock(self.token)

    def owns_shutdown_request(self) -> bool:
        token = self.token
        request_token = _read_request_token(self.shutdown_request_path)
        return bool(
            token is not None
            and request_token is not None
            and secrets.compare_digest(request_token, token)
        )

    def _matching_process(
        self,
        info: InstanceInfo,
        process_factory: ProcessFactory | None = None,
    ) -> ProcessLike | None:
        factory = self._process_factory if process_factory is None else process_factory
        try:
            process = factory(info.pid)
            if not process.is_running():
                return None
            actual_executable = _normalized_path(process.exe())
            expected_executable = _normalized_path(info.executable)
            if actual_executable != expected_executable:
                return None
            if abs(float(process.create_time()) - info.process_create_time) > 0.01:
                return None
            return process
        except (KeyError, OSError, psutil.Error, ValueError):
            return None

    def _unlink_if_same_instance(self, expected: InstanceInfo) -> None:
        current = self.read_instance()
        if current == expected:
            self.instance_path.unlink(missing_ok=True)
            self._unlink_owned_lock(expected.token)

    def _acquire_lock(self, token: str) -> None:
        wait_deadline = time.monotonic() + 2.0
        while True:
            try:
                descriptor = os.open(
                    self.lock_path,
                    os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                    0o600,
                )
            except FileExistsError:
                existing = self.read_instance()
                if existing is not None:
                    if self._matching_process(existing) is not None:
                        raise RuntimeError(f"RPA API 已经运行，PID={existing.pid}")
                    self._unlink_owned_lock(existing.token)
                    self.instance_path.unlink(missing_ok=True)
                    self.shutdown_request_path.unlink(missing_ok=True)
                    continue
                if time.monotonic() < wait_deadline:
                    time.sleep(0.02)
                    continue
                self.lock_path.unlink(missing_ok=True)
                wait_deadline = time.monotonic() + 2.0
                continue
            try:
                with os.fdopen(
                    descriptor, "w", encoding="utf-8", newline=""
                ) as stream:
                    stream.write(token + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
            except BaseException:
                self.lock_path.unlink(missing_ok=True)
                raise
            return

    def _unlink_owned_lock(self, token: str) -> None:
        try:
            current_token = self.lock_path.read_text(encoding="utf-8").strip()
        except (FileNotFoundError, OSError, UnicodeError):
            return
        if secrets.compare_digest(current_token, token):
            self.lock_path.unlink(missing_ok=True)


class ShutdownMonitor:
    def __init__(
        self,
        controller: InstanceController,
        *,
        on_stop: Callable[[], None],
        poll_interval: float = 0.2,
    ) -> None:
        self.controller = controller
        self.on_stop = on_stop
        self.poll_interval = poll_interval
        self._shutdown = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("ShutdownMonitor 不能重复启动")
        self._shutdown.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="rpa-api-shutdown-monitor",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float) -> None:
        self._shutdown.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout)
        self._thread = None

    def _run(self) -> None:
        while not self._shutdown.wait(self.poll_interval):
            try:
                if self.controller.owns_shutdown_request():
                    self.controller.shutdown_request_path.unlink(missing_ok=True)
                    self.on_stop()
                    return
            except OSError:
                LOGGER.exception("读取本地停止请求失败")


def _read_request_token(path: Path) -> str | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        token = value.get("token") if isinstance(value, dict) else None
        return token if isinstance(token, str) and token else None
    except (FileNotFoundError, OSError, UnicodeError, json.JSONDecodeError):
        return None


def _normalized_path(value: str | os.PathLike[str]) -> str:
    return os.path.normcase(str(Path(value).resolve()))


def _wait_until_stopped(
    info: InstanceInfo, process_factory: ProcessFactory, timeout: float
) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        try:
            process = process_factory(info.pid)
            if (
                not process.is_running()
                or _normalized_path(process.exe()) != _normalized_path(info.executable)
                or abs(float(process.create_time()) - info.process_create_time) > 0.01
            ):
                return True
        except (KeyError, OSError, psutil.Error, ValueError):
            return True
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))
    return False


def _terminate_validated_tree(process: ProcessLike, timeout: float) -> None:
    try:
        children = list(process.children(recursive=True))
    except (OSError, psutil.Error):
        children = []
    targets = [*children, process]
    for target in targets:
        try:
            target.terminate()
        except (OSError, psutil.Error):
            continue
    deadline = time.monotonic() + max(0.1, timeout)
    for target in targets:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            target.wait(timeout=remaining)
        except (TimeoutError, OSError, psutil.Error):
            try:
                target.kill()
            except (OSError, psutil.Error):
                continue
            try:
                target.wait(timeout=max(0.1, min(1.0, timeout)))
            except (TimeoutError, OSError, psutil.Error):
                continue


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="") as stream:
            json.dump(value, stream, ensure_ascii=False, separators=(",", ":"))
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)
