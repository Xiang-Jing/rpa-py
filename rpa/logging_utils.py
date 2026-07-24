from __future__ import annotations

import logging
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable


LOGGER = logging.getLogger(__name__)


class DatedFileHandler(logging.Handler):
    def __init__(
        self,
        log_dir: Path,
        prefix: str,
        date_provider: Callable[[], date] | None = None,
        *,
        retention_days: int | None = None,
    ) -> None:
        super().__init__()
        _validate_prefix(prefix)
        self.log_dir = Path(log_dir).resolve()
        self.prefix = prefix
        self._date_provider = date_provider or date.today
        self.retention_days = retention_days
        self._current_path: Path | None = None
        self._stream = None

    @property
    def current_path(self) -> Path | None:
        return self._current_path

    def emit(self, record: logging.LogRecord) -> None:
        try:
            with self.lock:
                day = self._date_provider().isoformat()
                path = self.log_dir / f"{self.prefix}-{day}.log"
                switched = path != self._current_path
                if switched:
                    self._close_stream()
                    self.log_dir.mkdir(parents=True, exist_ok=True)
                    self._stream = path.open("a", encoding="utf-8", newline="")
                    self._current_path = path
                self._stream.write(self.format(record) + "\n")
                self._stream.flush()
                if switched and self.retention_days is not None:
                    delete_dated_logs(
                        self.log_dir,
                        self.prefix,
                        self.retention_days,
                    )
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        with self.lock:
            self._close_stream()
        super().close()

    def _close_stream(self) -> None:
        if self._stream is not None:
            self._stream.close()
            self._stream = None


def configure_dated_logging(
    log_dir: Path,
    prefix: str,
    *,
    retention_days: int | None = None,
) -> logging.Handler:
    resolved_log_dir = Path(log_dir).resolve()
    target_names = _target_logger_names(prefix)
    existing: DatedFileHandler | None = None
    stale: set[DatedFileHandler] = set()
    for name in target_names:
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            if not isinstance(handler, DatedFileHandler):
                continue
            if (
                handler.log_dir == resolved_log_dir
                and handler.prefix == prefix
                and existing is None
            ):
                existing = handler
            elif handler is not existing:
                logger.removeHandler(handler)
                stale.add(handler)
    for handler in stale:
        handler.close()

    if existing is None:
        existing = DatedFileHandler(
            resolved_log_dir,
            prefix,
            retention_days=retention_days,
        )
        existing.setFormatter(
            logging.Formatter(
                "%(asctime)s %(levelname)s %(name)s: %(message)s"
            )
        )
    else:
        existing.retention_days = retention_days

    for name in target_names:
        logger = logging.getLogger(name)
        if existing not in logger.handlers:
            logger.addHandler(existing)
        logger.setLevel(logging.INFO)
        if name in ("uvicorn.error", "uvicorn.access"):
            logger.propagate = False
    return existing


def remove_dated_logging(handler: logging.Handler) -> None:
    for name in _target_logger_names(getattr(handler, "prefix", "")):
        logger = logging.getLogger(name)
        if handler in logger.handlers:
            logger.removeHandler(handler)
    handler.close()


def delete_dated_logs(
    log_dir: Path,
    prefix: str,
    retention_days: int,
    now: datetime | None = None,
) -> list[Path]:
    _validate_prefix(prefix)
    if retention_days <= 0:
        raise ValueError("retention_days must be positive")
    current = now or datetime.now().astimezone()
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    cutoff = current.astimezone().date() - timedelta(days=retention_days)
    directory = Path(log_dir)
    if not directory.is_dir():
        return []
    pattern = re.compile(
        rf"^{re.escape(prefix)}-(\d{{4}}-\d{{2}}-\d{{2}})\.log$"
    )
    removed: list[Path] = []
    for path in sorted(directory.iterdir(), key=lambda item: item.name):
        match = pattern.fullmatch(path.name)
        if match is None or not path.is_file():
            continue
        try:
            log_day = date.fromisoformat(match.group(1))
        except ValueError:
            continue
        if log_day < cutoff:
            try:
                path.unlink()
                removed.append(path)
            except OSError:
                LOGGER.exception("删除到期日志失败: %s", path)
    return removed


def _target_logger_names(prefix: str) -> tuple[str, ...]:
    if prefix == "api":
        return ("rpa_api", "uvicorn", "uvicorn.error", "uvicorn.access")
    if prefix == "engine":
        return ("rpa",)
    return (prefix,)


def _validate_prefix(prefix: str) -> None:
    if not isinstance(prefix, str) or re.fullmatch(
        r"[A-Za-z0-9][A-Za-z0-9_.-]*", prefix
    ) is None:
        raise ValueError("prefix must be a safe filename prefix")
