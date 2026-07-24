from __future__ import annotations

import asyncio
import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from fastapi import UploadFile

from rpa_api.archive_storage import _copy_bounded, extract_upload
from rpa_api.errors import ApiError


def make_zip(entries: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return stream.getvalue()


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="batch.bin", file=io.BytesIO(data))


class ArchiveStorageTests(unittest.TestCase):
    def extract(
        self,
        root: Path,
        data: bytes,
        *,
        path: str = "releases/current",
        overwrite: bool = False,
        max_upload: int = 1024 * 1024,
        max_entries: int = 100,
        max_extracted: int = 1024 * 1024,
    ):
        return asyncio.run(
            extract_upload(
                upload(data),
                portable_root=root,
                directory="static",
                relative_path=path,
                max_upload_bytes=max_upload,
                max_entries=max_entries,
                max_extracted_bytes=max_extracted,
                overwrite=overwrite,
            )
        )

    def test_nested_zip_is_extracted_and_archive_is_not_retained(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            result = self.extract(
                root,
                make_zip(
                    {
                        "reports/a.txt": b"alpha",
                        "reports/b.txt": b"beta",
                    }
                ),
            )
            target = root / "static" / "releases" / "current"
            self.assertEqual(b"alpha", (target / "reports" / "a.txt").read_bytes())
            self.assertEqual(b"beta", (target / "reports" / "b.txt").read_bytes())
            self.assertEqual(2, result.file_count)
            self.assertEqual(9, result.total_size)
            self.assertEqual("releases/current", result.relative_path)
            self.assertEqual([], list((root / "static").glob(".archive-*")))

    def test_non_zip_and_truncated_zip_are_rejected(self) -> None:
        values = [b"plain", make_zip({"a.txt": b"a"})[:-8]]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for value in values:
                with self.subTest(size=len(value)):
                    with self.assertRaisesRegex(ApiError, "INVALID_ARCHIVE"):
                        self.extract(root, value)

    def test_unsafe_paths_and_casefold_duplicates_are_rejected(self) -> None:
        archives = [
            make_zip({"../escape.txt": b"x"}),
            make_zip({"C:/escape.txt": b"x"}),
            make_zip({"safe.txt": b"a", "SAFE.TXT": b"b"}),
            make_zip({"parent": b"file", "parent/child.txt": b"child"}),
        ]
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for data in archives:
                with self.subTest(size=len(data)):
                    with self.assertRaisesRegex(
                        ApiError, "UNSAFE_ARCHIVE_ENTRY"
                    ):
                        self.extract(root, data)
            self.assertFalse((root / "escape.txt").exists())

    def test_entry_count_and_declared_size_limits_are_enforced(self) -> None:
        data = make_zip({"a.txt": b"123", "b.txt": b"456"})
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(ApiError, "ARCHIVE_TOO_MANY_ENTRIES"):
                self.extract(root, data, max_entries=1)
            with self.assertRaisesRegex(ApiError, "ARCHIVE_TOO_LARGE"):
                self.extract(root, data, max_extracted=5)

    def test_stream_copy_checks_actual_bytes(self) -> None:
        with self.assertRaisesRegex(ApiError, "ARCHIVE_TOO_LARGE"):
            _copy_bounded(
                io.BytesIO(b"123456"),
                io.BytesIO(),
                current_size=0,
                max_bytes=5,
            )

    def test_empty_zip_creates_the_requested_target_directory(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            result = self.extract(root, make_zip({}))
            self.assertTrue(
                (root / "static" / "releases" / "current").is_dir()
            )
            self.assertEqual(0, result.file_count)
            self.assertEqual(0, result.total_size)

    def test_symlink_and_encrypted_flag_entries_are_rejected(self) -> None:
        symlink_stream = io.BytesIO()
        with zipfile.ZipFile(symlink_stream, "w") as archive:
            info = zipfile.ZipInfo("link")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, "target")

        encrypted_stream = io.BytesIO()
        with zipfile.ZipFile(encrypted_stream, "w") as archive:
            archive.writestr("secret.txt", b"value")
        encrypted = bytearray(encrypted_stream.getvalue())
        encrypted[6] |= 0x01
        central = encrypted.find(b"PK\x01\x02")
        encrypted[central + 8] |= 0x01

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for data in (symlink_stream.getvalue(), bytes(encrypted)):
                with self.assertRaisesRegex(ApiError, "UNSAFE_ARCHIVE_ENTRY"):
                    self.extract(root, data)

    def test_existing_file_rejects_whole_archive_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "static" / "releases" / "current"
            target.mkdir(parents=True)
            (target / "a.txt").write_bytes(b"original")

            with self.assertRaisesRegex(ApiError, "ARCHIVE_TARGET_EXISTS"):
                self.extract(
                    root,
                    make_zip({"a.txt": b"new", "b.txt": b"created"}),
                )

            self.assertEqual(b"original", (target / "a.txt").read_bytes())
            self.assertFalse((target / "b.txt").exists())

    def test_overwrite_replaces_matching_files_and_keeps_unrelated_files(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "static" / "releases" / "current"
            target.mkdir(parents=True)
            (target / "a.txt").write_bytes(b"original")
            (target / "unrelated.txt").write_bytes(b"keep")

            self.extract(
                root,
                make_zip({"a.txt": b"new", "nested/b.txt": b"created"}),
                overwrite=True,
            )

            self.assertEqual(b"new", (target / "a.txt").read_bytes())
            self.assertEqual(
                b"created", (target / "nested" / "b.txt").read_bytes()
            )
            self.assertEqual(b"keep", (target / "unrelated.txt").read_bytes())

    def test_commit_failure_restores_old_files_and_removes_new_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "static" / "releases" / "current"
            target.mkdir(parents=True)
            (target / "a.txt").write_bytes(b"original")
            real_replace = os.replace
            stage_moves = 0

            def fail_second_stage_move(source, destination):
                nonlocal stage_moves
                if ".archive-stage-" in str(source):
                    stage_moves += 1
                    if stage_moves == 2:
                        raise OSError("injected commit failure")
                return real_replace(source, destination)

            with patch(
                "rpa_api.archive_storage.os.replace",
                fail_second_stage_move,
            ):
                with self.assertRaisesRegex(ApiError, "ARCHIVE_EXTRACT_ERROR"):
                    self.extract(
                        root,
                        make_zip({"a.txt": b"new", "b.txt": b"created"}),
                        overwrite=True,
                    )

            self.assertEqual(b"original", (target / "a.txt").read_bytes())
            self.assertFalse((target / "b.txt").exists())
            self.assertEqual([], list((root / "static").glob(".archive-*")))

    def test_existing_parent_file_conflict_rejects_whole_archive(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "static" / "releases" / "current"
            target.mkdir(parents=True)
            (target / "nested").write_bytes(b"not a directory")

            with self.assertRaisesRegex(ApiError, "ARCHIVE_PATH_CONFLICT"):
                self.extract(
                    root,
                    make_zip({"nested/a.txt": b"alpha", "b.txt": b"beta"}),
                    overwrite=True,
                )

            self.assertEqual(b"not a directory", (target / "nested").read_bytes())
            self.assertFalse((target / "b.txt").exists())


if __name__ == "__main__":
    unittest.main()
