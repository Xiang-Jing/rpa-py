from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path

from fastapi import UploadFile

from rpa_api.errors import ApiError
from rpa_api.file_storage import store_upload, write_upload_to_temp


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="ignored.bin", file=io.BytesIO(data))


class FileStorageTests(unittest.TestCase):
    def test_temp_upload_helper_enforces_limit_and_cleans_partial_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(ApiError, "UPLOAD_TOO_LARGE"):
                asyncio.run(
                    write_upload_to_temp(
                        upload(b"12345"),
                        destination_dir=root,
                        max_bytes=4,
                        prefix=".archive-",
                        suffix=".zip.upload",
                    )
                )
            self.assertEqual([], list(root.iterdir()))

    def run_store(
        self,
        root: Path,
        path: str,
        data: bytes,
        *,
        overwrite: bool = False,
        maximum: int = 1024,
    ):
        return asyncio.run(
            store_upload(
                upload(data),
                portable_root=root,
                directory="static",
                relative_path=path,
                max_bytes=maximum,
                overwrite=overwrite,
            )
        )

    def test_nested_file_is_written_and_reported(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            result = self.run_store(root, "reports/result.bin", b"payload")

            self.assertEqual("static", result.directory)
            self.assertEqual("reports/result.bin", result.relative_path)
            self.assertEqual(7, result.size)
            self.assertEqual(
                b"payload", (root / "static" / "reports" / "result.bin").read_bytes()
            )

    def test_existing_file_requires_explicit_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "static" / "result.bin"
            target.parent.mkdir()
            target.write_bytes(b"original")

            with self.assertRaisesRegex(ApiError, "FILE_ALREADY_EXISTS"):
                self.run_store(root, "result.bin", b"replacement")
            self.assertEqual(b"original", target.read_bytes())

            self.run_store(root, "result.bin", b"replacement", overwrite=True)
            self.assertEqual(b"replacement", target.read_bytes())

    def test_size_limit_removes_partial_upload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)

            with self.assertRaisesRegex(ApiError, "UPLOAD_TOO_LARGE"):
                self.run_store(root, "result.bin", b"12345", maximum=4)

            self.assertFalse((root / "static" / "result.bin").exists())
            self.assertEqual([], list((root / "static").rglob("*.upload")))

    def test_invalid_and_escaping_paths_are_rejected(self) -> None:
        invalid = ("", ".", "..", "../escape.bin", "/absolute.bin", "C:/drive.bin")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            for path in invalid:
                with self.subTest(path=path):
                    with self.assertRaisesRegex(ApiError, "INVALID_FILE_PATH"):
                        self.run_store(root, path, b"value")

    def test_parent_file_conflict_has_stable_error(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            static = root / "static"
            static.mkdir()
            (static / "reports").write_bytes(b"not a directory")

            with self.assertRaisesRegex(ApiError, "FILE_PATH_CONFLICT"):
                self.run_store(root, "reports/result.bin", b"value")

    def test_directory_link_cannot_escape_static_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            static = root / "static"
            outside = root / "outside"
            static.mkdir()
            outside.mkdir()
            link = static / "linked"
            try:
                link.symlink_to(outside, target_is_directory=True)
            except OSError:
                self.skipTest("directory links are not available in this environment")

            with self.assertRaisesRegex(ApiError, "INVALID_FILE_PATH"):
                self.run_store(root, "linked/escape.bin", b"value")
            self.assertFalse((outside / "escape.bin").exists())


if __name__ == "__main__":
    unittest.main()
