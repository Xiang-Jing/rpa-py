from __future__ import annotations

import logging
import tempfile
import unittest
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import patch

from rpa.logging_utils import (
    DatedFileHandler,
    configure_dated_logging,
    delete_dated_logs,
)


@dataclass
class MutableDate:
    value: date

    def today(self) -> date:
        return self.value


class LoggingUtilsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.log_dir = Path(self._temp.name) / "logs"

    def tearDown(self) -> None:
        for name in (
            "rpa",
            "rpa_api",
            "uvicorn",
            "uvicorn.error",
            "uvicorn.access",
        ):
            logger = logging.getLogger(name)
            for handler in list(logger.handlers):
                if isinstance(handler, DatedFileHandler):
                    logger.removeHandler(handler)
                    handler.close()
        self._temp.cleanup()

    def test_handler_writes_exact_date_filename_and_switches_at_midnight(self) -> None:
        clock = MutableDate(date(2026, 7, 17))
        handler = DatedFileHandler(
            self.log_dir, "api", date_provider=clock.today
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger = logging.getLogger(f"dated-test-{id(self)}")
        logger.handlers = [handler]
        logger.propagate = False
        logger.setLevel(logging.INFO)
        try:
            logger.info("first")
            clock.value = date(2026, 7, 18)
            logger.info("second")
        finally:
            handler.close()
            logger.handlers.clear()

        self.assertIn(
            "first",
            (self.log_dir / "api-2026-07-17.log").read_text(encoding="utf-8"),
        )
        self.assertIn(
            "second",
            (self.log_dir / "api-2026-07-18.log").read_text(encoding="utf-8"),
        )

    def test_cleanup_keeps_exactly_fifteen_calendar_days(self) -> None:
        self.log_dir.mkdir(parents=True)
        for day in (date(2026, 7, 1), date(2026, 7, 2), date(2026, 7, 17)):
            (self.log_dir / f"api-{day.isoformat()}.log").write_text(
                day.isoformat(), encoding="utf-8"
            )
        unrelated = self.log_dir / "engine-2026-07-01.log"
        unrelated.write_text("keep", encoding="utf-8")

        removed = delete_dated_logs(
            self.log_dir,
            "api",
            retention_days=15,
            now=datetime(2026, 7, 17, 12, tzinfo=timezone.utc),
        )

        self.assertEqual(["api-2026-07-01.log"], [path.name for path in removed])
        self.assertTrue((self.log_dir / "api-2026-07-02.log").is_file())
        self.assertTrue(unrelated.is_file())

    def test_configure_reuses_handler_instead_of_duplicating_it(self) -> None:
        first = configure_dated_logging(self.log_dir, "api")
        second = configure_dated_logging(self.log_dir, "api")

        self.assertIs(first, second)
        for name in ("rpa_api", "uvicorn"):
            matches = [
                handler
                for handler in logging.getLogger(name).handlers
                if isinstance(handler, DatedFileHandler)
            ]
            self.assertEqual([first], matches)

    def test_handler_cleans_expired_logs_after_a_date_switch(self) -> None:
        clock = MutableDate(date(2026, 7, 17))
        self.log_dir.mkdir(parents=True)
        expired = self.log_dir / "engine-2026-07-01.log"
        expired.write_text("old", encoding="utf-8")
        handler = DatedFileHandler(
            self.log_dir,
            "engine",
            date_provider=clock.today,
            retention_days=15,
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        record = logging.LogRecord(
            "rpa.test", logging.INFO, __file__, 1, "today", (), None
        )

        handler.emit(record)
        handler.close()

        self.assertFalse(expired.exists())
        self.assertTrue((self.log_dir / "engine-2026-07-17.log").is_file())

    def test_rejects_prefix_that_can_escape_the_log_directory(self) -> None:
        with self.assertRaises(ValueError):
            DatedFileHandler(self.log_dir, "../api")
        with self.assertRaises(ValueError):
            delete_dated_logs(
                self.log_dir,
                "../api",
                retention_days=15,
                now=datetime(2026, 7, 17, tzinfo=timezone.utc),
            )

    def test_uvicorn_child_record_is_written_only_once(self) -> None:
        handler = configure_dated_logging(self.log_dir, "api")
        logging.getLogger("uvicorn.error").info("single-record")
        handler.close()

        text = (
            self.log_dir
            / f"api-{date.today().isoformat()}.log"
        ).read_text(encoding="utf-8")
        self.assertEqual(1, text.count("single-record"))

    def test_cleanup_continues_after_one_file_cannot_be_deleted(self) -> None:
        self.log_dir.mkdir(parents=True)
        blocked = self.log_dir / "api-2026-06-30.log"
        removable = self.log_dir / "api-2026-07-01.log"
        blocked.write_text("blocked", encoding="utf-8")
        removable.write_text("remove", encoding="utf-8")
        original_unlink = Path.unlink

        def unlink(path: Path, *args, **kwargs):
            if path == blocked:
                raise PermissionError("locked")
            return original_unlink(path, *args, **kwargs)

        with (
            self.assertLogs("rpa.logging_utils", level="ERROR"),
            patch.object(Path, "unlink", unlink),
        ):
            removed = delete_dated_logs(
                self.log_dir,
                "api",
                retention_days=15,
                now=datetime(2026, 7, 17, 12, tzinfo=timezone.utc),
            )

        self.assertTrue(blocked.is_file())
        self.assertEqual([removable], removed)


if __name__ == "__main__":
    unittest.main()
