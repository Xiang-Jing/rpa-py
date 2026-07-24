from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from rpa_api.job_files import (
    derive_flow_name,
    make_job_files,
    safe_component,
    write_job_metadata,
    write_replay_header,
)


class JobFilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._temp.name) / "data"
        self.created_at = datetime(
            2026, 7, 17, 15, 20, 30, tzinfo=timezone(timedelta(hours=8))
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_job_directory_contains_date_time_flow_and_short_uuid(self) -> None:
        files = make_job_files(
            self.data_dir,
            "e648cf89-31dc-423a-90a3-5a28ae1db58a",
            "daily_report",
            self.created_at,
        )

        self.assertEqual(
            self.data_dir
            / "jobs"
            / "2026-07-17"
            / "15-20-30__daily_report__e648cf89",
            files.directory,
        )
        self.assertEqual(files.directory / "job.json", files.metadata_path)
        self.assertEqual(files.directory / "replay.log", files.log_path)
        self.assertEqual(files.directory / "control.json", files.control_path)
        self.assertEqual(files.directory / "artifacts", files.artifacts_path)
        self.assertTrue(files.directory.is_dir())

    def test_windows_invalid_flow_characters_are_replaced_and_bounded(
        self,
    ) -> None:
        safe = safe_component('a<>:"/\\|?*' + "x" * 200)

        self.assertNotRegex(safe, r'[<>:"/\\|?*]')
        self.assertLessEqual(len(safe), 64)

    def test_windows_reserved_and_trailing_characters_are_safe(self) -> None:
        self.assertEqual("_CON", safe_component("CON"))
        self.assertEqual("report", safe_component("report. "))
        self.assertEqual("flow", safe_component(". "))

    def test_existing_short_uuid_directory_uses_more_uuid_characters(self) -> None:
        first = make_job_files(
            self.data_dir,
            "e648cf89-aaaaaaaa-aaaa-aaaa-aaaaaaaaaaaa",
            "daily_report",
            self.created_at,
        )

        second = make_job_files(
            self.data_dir,
            "e648cf89-bbbb-bbbb-bbbb-bbbbbbbbbbbb",
            "daily_report",
            self.created_at,
        )

        self.assertNotEqual(first.directory, second.directory)
        self.assertEqual(
            "15-20-30__daily_report__e648cf89bbbb",
            second.directory.name,
        )

    def test_flow_name_comes_from_run_py_parent_or_script_stem(self) -> None:
        self.assertEqual(
            "daily_report", derive_flow_name(Path("flows/daily_report/run.py"))
        )
        self.assertEqual("daily_report", derive_flow_name(Path("daily_report.py")))

    def test_metadata_and_replay_header_have_expected_fields_without_params(
        self,
    ) -> None:
        job_id = "e648cf89-31dc-423a-90a3-5a28ae1db58a"
        script = self.data_dir.parent / "flows" / "daily_report" / "run.py"
        files = make_job_files(
            self.data_dir, job_id, "daily_report", self.created_at
        )

        write_job_metadata(
            files.metadata_path,
            job_id=job_id,
            flow_name="daily_report",
            requested_script="daily_report",
            resolved_script_path=script,
            engine_version="1.0.0",
            created_at=self.created_at,
        )
        write_replay_header(
            files.log_path,
            job_id=job_id,
            flow_name="daily_report",
            resolved_script_path=script,
            engine_version="1.0.0",
            created_at=self.created_at,
        )

        metadata_bytes = files.metadata_path.read_bytes()
        metadata = json.loads(metadata_bytes.decode("utf-8"))
        header_bytes = files.log_path.read_bytes()
        header = header_bytes.decode("utf-8")
        self.assertFalse(metadata_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertFalse(header_bytes.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(
            {
                "job_id": job_id,
                "flow_name": "daily_report",
                "requested_script": "daily_report",
                "resolved_script_path": str(script.resolve()),
                "engine_version": "1.0.0",
                "created_at": self.created_at.isoformat(),
            },
            metadata,
        )
        self.assertTrue(header.startswith(f"任务ID: {job_id}\n"))
        self.assertIn("流程名: daily_report\n", header)
        self.assertIn(f"脚本路径: {script.resolve()}\n", header)
        self.assertIn("Engine版本: 1.0.0\n", header)
        self.assertIn("开始时间: 2026-07-17T15:20:30+08:00\n", header)
        self.assertNotIn("params", header.lower())

    def test_created_at_must_be_timezone_aware(self) -> None:
        with self.assertRaisesRegex(ValueError, "timezone-aware"):
            make_job_files(
                self.data_dir,
                "e648cf89-31dc-423a-90a3-5a28ae1db58a",
                "daily_report",
                datetime(2026, 7, 17, 15, 20, 30),
            )


if __name__ == "__main__":
    unittest.main()
