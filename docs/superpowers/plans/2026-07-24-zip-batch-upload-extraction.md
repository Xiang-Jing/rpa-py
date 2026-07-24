# ZIP Batch Upload Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extend the existing multipart upload endpoint so callers can optionally extract a ZIP into an allowed directory with bounded resource use, safe paths, explicit overwrite behavior, and ordinary-error rollback.

**Architecture:** `ApiConfig` owns archive limits. `file_storage.py` exposes reusable upload-stream and path-boundary helpers while retaining its existing single-file contract; a new `archive_storage.py` validates ZIP metadata, extracts only into a staging directory, then commits under a process lock with a rollback journal. `app.py` selects ordinary storage or ZIP extraction from the `extract` query parameter.

**Tech Stack:** Python 3.12 standard-library `zipfile`, FastAPI 0.139.0, python-multipart 0.0.32, unittest

## Global Constraints

- `extract` defaults to `false`; omitted and `false` requests retain the existing single-file response.
- `extract=true` accepts valid ZIP content only and never retains the uploaded ZIP after extraction.
- Only ZIP is supported; RAR, 7z, tar, tar.gz, encrypted ZIPs, links, and special archive entries are rejected.
- `target_path` is a file path when `extract=false` and a target directory when `extract=true`.
- `overwrite=false` rejects the whole archive when any target file exists.
- `overwrite=true` replaces only same-name files from the archive and preserves unrelated target files.
- `max_archive_entries` defaults to `10000`.
- `max_extracted_size_bytes` defaults to `1073741824`.
- Compressed upload bytes remain limited by `max_upload_size_bytes`, whose default is `104857600`.
- Full extraction is staged before target mutation; catchable commit failures roll back new and replaced files.
- Do not run PyInstaller, `build.ps1`, or create ZIP release artifacts.
- Do not add, delete, stage, or modify the user's untracked `static/` directory.
- Every new or modified text file is UTF-8 without BOM.

---

### Task 1: Add Archive Limit Configuration

**Files:**
- Modify: `tests/api/test_config_and_paths.py`
- Modify: `rpa_api/config.py`
- Modify: `config/rpa_api.json`
- Modify: `config/rpa_api.example.json`

**Interfaces:**
- Consumes: Archive limit values from API JSON configuration.
- Produces: `ApiConfig.max_archive_entries: int` and `ApiConfig.max_extracted_size_bytes: int`.

- [ ] **Step 1: Write failing config tests**

In `ConfigTests.test_load_resolves_relative_paths_from_portable_root`, add:

```python
"max_archive_entries": 25,
"max_extracted_size_bytes": 4096,
```

and assert:

```python
self.assertEqual(25, config.max_archive_entries)
self.assertEqual(4096, config.max_extracted_size_bytes)
```

In `ConfigTests.test_file_directory_defaults_are_static`, add:

```python
self.assertEqual(10000, config.max_archive_entries)
self.assertEqual(1073741824, config.max_extracted_size_bytes)
```

Add this test:

```python
def test_archive_limits_must_be_positive_integers(self) -> None:
    invalid_values = [
        (0, 1024),
        (10, 0),
        (True, 1024),
        (10, 1.5),
    ]
    for entries, extracted_size in invalid_values:
        with self.subTest(entries=entries, extracted_size=extracted_size):
            with tempfile.TemporaryDirectory() as temp_dir:
                root = Path(temp_dir)
                config_path = root / "rpa_api.json"
                config_path.write_text(
                    json.dumps(
                        {
                            "default_script_root": "flows",
                            "allowed_script_roots": ["flows"],
                            "engine_executable": "app/RpaEngine.exe",
                            "data_dir": "var/rpa_api",
                            "max_archive_entries": entries,
                            "max_extracted_size_bytes": extracted_size,
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ApiError, "INVALID_CONFIG"):
                    ApiConfig.load(config_path, portable_root=root)
```

- [ ] **Step 2: Run the config tests and verify missing fields fail**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_config_and_paths.ConfigTests -v
```

Expected: failures or attribute errors for the two new fields.

- [ ] **Step 3: Add config fields and load logic**

Append these fields to `ApiConfig` after `max_upload_size_bytes`:

```python
max_archive_entries: int = 10000
max_extracted_size_bytes: int = 1073741824
```

Pass these arguments from `ApiConfig.load`:

```python
max_archive_entries=_positive_int(
    raw.get("max_archive_entries", 10000),
    "max_archive_entries",
),
max_extracted_size_bytes=_positive_int(
    raw.get("max_extracted_size_bytes", 1073741824),
    "max_extracted_size_bytes",
),
```

Add these keys after `max_upload_size_bytes` in both API JSON files:

```json
"max_archive_entries": 10000,
"max_extracted_size_bytes": 1073741824,
```

- [ ] **Step 4: Run config tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_config_and_paths -v
```

Expected: all config, parameter, and path tests report `OK`.

- [ ] **Step 5: Commit archive configuration**

```powershell
git add rpa_api/config.py config/rpa_api.json config/rpa_api.example.json tests/api/test_config_and_paths.py
git commit -m "feat(api): configure zip extraction limits"
```

---

### Task 2: Extract Reusable Upload and Path Helpers

**Files:**
- Modify: `rpa_api/file_storage.py`
- Modify: `tests/api/test_file_storage.py`

**Interfaces:**
- Consumes: `UploadFile`, target directory, byte limit, and safe portable-root paths.
- Produces:
  - `normalize_relative_path(value: str) -> str`
  - `prepare_directory_root(portable_root: Path, directory: str) -> Path`
  - `prepare_parent(target: Path, directory_root: Path) -> None`
  - `write_upload_to_temp(upload: UploadFile, *, destination_dir: Path, max_bytes: int, prefix: str, suffix: str) -> tuple[Path, int]`

- [ ] **Step 1: Write a failing helper test**

Update imports in `tests/api/test_file_storage.py`:

```python
from rpa_api.file_storage import store_upload, write_upload_to_temp
```

Add:

```python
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
```

- [ ] **Step 2: Run the helper test and verify import failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_file_storage.FileStorageTests.test_temp_upload_helper_enforces_limit_and_cleans_partial_file -v
```

Expected: import error because `write_upload_to_temp` does not exist.

- [ ] **Step 3: Implement the reusable helper and retain single-file behavior**

Rename the three path helpers and their call sites:

```python
def normalize_relative_path(value: str) -> str:
    if not value or "\x00" in value:
        raise ApiError("INVALID_FILE_PATH", "文件路径无效", 400)
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _looks_like_windows_absolute(normalized):
        raise ApiError("INVALID_FILE_PATH", "文件路径必须是相对路径", 400)
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ApiError("INVALID_FILE_PATH", "文件路径不能包含空段、. 或 ..", 400)
    return "/".join(parts)


def prepare_directory_root(portable_root: Path, directory: str) -> Path:
    resolved_portable_root = portable_root.resolve()
    unresolved_root = resolved_portable_root / directory
    try:
        unresolved_root.mkdir(parents=True, exist_ok=True)
        directory_root = unresolved_root.resolve()
    except (OSError, RuntimeError) as exc:
        raise ApiError("FILE_PATH_CONFLICT", "无法创建上传目录", 409) from exc
    if not directory_root.is_relative_to(resolved_portable_root):
        raise ApiError("INVALID_FILE_PATH", "上传目录超出便携包根目录", 400)
    return directory_root


def prepare_parent(target: Path, directory_root: Path) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = target.parent.resolve()
    except (OSError, RuntimeError) as exc:
        raise ApiError("FILE_PATH_CONFLICT", "无法创建目标父目录", 409) from exc
    if not resolved_parent.is_relative_to(directory_root):
        raise ApiError("INVALID_FILE_PATH", "文件路径超出允许目录", 400)
```

Add:

```python
async def write_upload_to_temp(
    upload: UploadFile,
    *,
    destination_dir: Path,
    max_bytes: int,
    prefix: str,
    suffix: str,
) -> tuple[Path, int]:
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=destination_dir,
            prefix=prefix,
            suffix=suffix,
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
            size = 0
            while chunk := await upload.read(CHUNK_SIZE):
                size += len(chunk)
                if size > max_bytes:
                    raise ApiError(
                        "UPLOAD_TOO_LARGE",
                        f"上传文件不能超过 {max_bytes} 字节",
                        413,
                    )
                stream.write(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        result = temporary_path
        temporary_path = None
        return result, size
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
```

Change `store_upload` to call:

```python
normalized = normalize_relative_path(relative_path)
directory_root = prepare_directory_root(portable_root, directory)
target = directory_root.joinpath(*PurePosixPath(normalized).parts)
prepare_parent(target, directory_root)
temporary_path, size = await write_upload_to_temp(
    upload,
    destination_dir=target.parent,
    max_bytes=max_bytes,
    prefix=f".{target.name}.",
    suffix=".upload",
)
```

Keep `await upload.close()` in `store_upload`'s `finally` block. Remove the duplicated stream loop formerly inside `store_upload`.

- [ ] **Step 4: Run all file-storage tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_file_storage -v
```

Expected: all tests report `OK`, with the existing link test allowed to skip when Windows denies link creation.

- [ ] **Step 5: Commit helper refactor**

```powershell
git add rpa_api/file_storage.py tests/api/test_file_storage.py
git commit -m "refactor(api): share bounded upload helpers"
```

---

### Task 3: Validate and Stage ZIP Content

**Files:**
- Create: `rpa_api/archive_storage.py`
- Create: `tests/api/test_archive_storage.py`

**Interfaces:**
- Consumes: The Task 2 helper functions and ZIP upload limits.
- Produces:
  - `ExtractedArchive(directory: str, relative_path: str, file_count: int, total_size: int)`
  - `extract_upload(upload, *, portable_root, directory, relative_path, max_upload_bytes, max_entries, max_extracted_bytes, overwrite) -> ExtractedArchive`

- [ ] **Step 1: Write failing valid-ZIP and invalid-ZIP tests**

Create `tests/api/test_archive_storage.py` with these helpers and tests:

```python
from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
import zipfile
from pathlib import Path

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
```

- [ ] **Step 2: Run tests and verify module import failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_archive_storage -v
```

Expected: import error because `rpa_api.archive_storage` is absent.

- [ ] **Step 3: Add unsafe-entry and resource-limit tests**

Add to `ArchiveStorageTests`:

```python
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

def test_entry_count_and_actual_size_limits_are_enforced(self) -> None:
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
        self.extract(root, make_zip({}))
        self.assertTrue(
            (root / "static" / "releases" / "current").is_dir()
        )
```

Create a Unix symlink entry without filesystem privileges:

```python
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
```

- [ ] **Step 4: Implement ZIP validation and staging**

Create `rpa_api/archive_storage.py` with:

```python
from __future__ import annotations

import os
import shutil
import stat
import tempfile
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from fastapi import UploadFile

from rpa_api.errors import ApiError
from rpa_api.file_storage import (
    CHUNK_SIZE,
    normalize_relative_path,
    prepare_directory_root,
    prepare_parent,
    write_upload_to_temp,
)


_COMMIT_LOCK = threading.Lock()


@dataclass(frozen=True)
class ExtractedArchive:
    directory: str
    relative_path: str
    file_count: int
    total_size: int


@dataclass(frozen=True)
class _Entry:
    info: zipfile.ZipInfo
    relative_path: str
    is_directory: bool


async def extract_upload(
    upload: UploadFile,
    *,
    portable_root: Path,
    directory: str,
    relative_path: str,
    max_upload_bytes: int,
    max_entries: int,
    max_extracted_bytes: int,
    overwrite: bool,
) -> ExtractedArchive:
    archive_path: Path | None = None
    stage_root: Path | None = None
    try:
        normalized_target = normalize_relative_path(relative_path)
        directory_root = prepare_directory_root(portable_root, directory)
        archive_path, _compressed_size = await write_upload_to_temp(
            upload,
            destination_dir=directory_root,
            max_bytes=max_upload_bytes,
            prefix=".archive-",
            suffix=".zip.upload",
        )
        stage_root = Path(
            tempfile.mkdtemp(prefix=".archive-stage-", dir=directory_root)
        )
        entries, total_size = _stage_archive(
            archive_path,
            stage_root,
            max_entries=max_entries,
            max_extracted_bytes=max_extracted_bytes,
        )
        target_root = directory_root.joinpath(
            *PurePosixPath(normalized_target).parts
        )
        with _COMMIT_LOCK:
            _commit_entries(
                entries,
                stage_root=stage_root,
                target_root=target_root,
                directory_root=directory_root,
                overwrite=overwrite,
            )
        return ExtractedArchive(
            directory=directory,
            relative_path=normalized_target,
            file_count=sum(not entry.is_directory for entry in entries),
            total_size=total_size,
        )
    except ApiError:
        raise
    except (OSError, RuntimeError, zipfile.BadZipFile) as exc:
        raise ApiError(
            "ARCHIVE_EXTRACT_ERROR",
            "无法完成 ZIP 解压",
            500,
        ) from exc
    finally:
        await upload.close()
        if archive_path is not None:
            archive_path.unlink(missing_ok=True)
        if stage_root is not None:
            shutil.rmtree(stage_root, ignore_errors=True)
```

Add ZIP validation and staging:

```python
def _stage_archive(
    archive_path: Path,
    stage_root: Path,
    *,
    max_entries: int,
    max_extracted_bytes: int,
) -> tuple[list[_Entry], int]:
    try:
        with zipfile.ZipFile(archive_path) as archive:
            infos = archive.infolist()
            if len(infos) > max_entries:
                raise ApiError(
                    "ARCHIVE_TOO_MANY_ENTRIES",
                    f"ZIP 条目数不能超过 {max_entries}",
                    413,
                )
            entries = _validate_entries(infos)
            declared_size = sum(
                entry.info.file_size
                for entry in entries
                if not entry.is_directory
            )
            if declared_size > max_extracted_bytes:
                raise ApiError(
                    "ARCHIVE_TOO_LARGE",
                    f"ZIP 解压后不能超过 {max_extracted_bytes} 字节",
                    413,
                )
            actual_size = 0
            for entry in entries:
                destination = stage_root.joinpath(
                    *PurePosixPath(entry.relative_path).parts
                )
                if entry.is_directory:
                    destination.mkdir(parents=True, exist_ok=True)
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry.info) as source, destination.open("xb") as output:
                    actual_size = _copy_bounded(
                        source,
                        output,
                        current_size=actual_size,
                        max_bytes=max_extracted_bytes,
                    )
            return entries, actual_size
    except (zipfile.BadZipFile, EOFError, RuntimeError) as exc:
        raise ApiError("INVALID_ARCHIVE", "上传内容不是有效 ZIP", 400) from exc


def _copy_bounded(
    source,
    output,
    *,
    current_size: int,
    max_bytes: int,
) -> int:
    total = current_size
    while chunk := source.read(CHUNK_SIZE):
        total += len(chunk)
        if total > max_bytes:
            raise ApiError(
                "ARCHIVE_TOO_LARGE",
                f"ZIP 解压后不能超过 {max_bytes} 字节",
                413,
            )
        output.write(chunk)
    return total


def _validate_entries(infos: list[zipfile.ZipInfo]) -> list[_Entry]:
    entries: list[_Entry] = []
    seen: dict[str, _Entry] = {}
    file_paths: set[str] = set()
    for info in infos:
        if info.flag_bits & 0x1:
            raise ApiError("UNSAFE_ARCHIVE_ENTRY", "不支持加密 ZIP 条目", 400)
        relative_path = _normalize_entry_name(info.filename)
        is_directory = info.is_dir()
        _reject_special_entry(info, is_directory)
        key = relative_path.casefold()
        if key in seen:
            raise ApiError("UNSAFE_ARCHIVE_ENTRY", "ZIP 包含重复路径", 400)
        entry = _Entry(info, relative_path, is_directory)
        entries.append(entry)
        seen[key] = entry
        if not is_directory:
            file_paths.add(key)

    for entry in entries:
        parts = PurePosixPath(entry.relative_path).parts
        for index in range(1, len(parts)):
            parent = "/".join(parts[:index]).casefold()
            if parent in file_paths:
                raise ApiError(
                    "UNSAFE_ARCHIVE_ENTRY",
                    "ZIP 内文件不能同时作为目录",
                    400,
                )
    return entries


def _normalize_entry_name(value: str) -> str:
    if not value or "\x00" in value:
        raise ApiError("UNSAFE_ARCHIVE_ENTRY", "ZIP 条目路径无效", 400)
    normalized = value.replace("\\", "/")
    while normalized.endswith("/"):
        normalized = normalized[:-1]
    try:
        return normalize_relative_path(normalized)
    except ApiError as exc:
        raise ApiError(
            "UNSAFE_ARCHIVE_ENTRY",
            "ZIP 条目试图逃出目标目录",
            400,
        ) from exc


def _reject_special_entry(
    info: zipfile.ZipInfo,
    is_directory: bool,
) -> None:
    mode = info.external_attr >> 16
    file_type = stat.S_IFMT(mode)
    if file_type == 0:
        return
    if is_directory and stat.S_ISDIR(mode):
        return
    if not is_directory and stat.S_ISREG(mode):
        return
    raise ApiError(
        "UNSAFE_ARCHIVE_ENTRY",
        "ZIP 包含链接或特殊文件",
        400,
    )
```

In this task, add `_commit_entries` as a minimal non-overwrite publisher so valid staging tests can pass:

```python
def _commit_entries(
    entries: list[_Entry],
    *,
    stage_root: Path,
    target_root: Path,
    directory_root: Path,
    overwrite: bool,
) -> None:
    prepare_parent(target_root, directory_root)
    if target_root.exists() and not target_root.is_dir():
        raise ApiError(
            "ARCHIVE_PATH_CONFLICT",
            "解压目标路径不是目录",
            409,
        )
    target_root.mkdir(parents=True, exist_ok=True)
    for entry in entries:
        destination = target_root.joinpath(
            *PurePosixPath(entry.relative_path).parts
        )
        if destination.exists() and not entry.is_directory:
            raise ApiError(
                "ARCHIVE_TARGET_EXISTS",
                "至少一个解压目标文件已存在",
                409,
            )
    for entry in sorted(
        entries,
        key=lambda item: (
            len(PurePosixPath(item.relative_path).parts),
            item.relative_path.casefold(),
        ),
    ):
        destination = target_root.joinpath(
            *PurePosixPath(entry.relative_path).parts
        )
        if entry.is_directory:
            destination.mkdir(parents=True, exist_ok=True)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(
                stage_root.joinpath(*PurePosixPath(entry.relative_path).parts),
                destination,
            )
```

- [ ] **Step 5: Run archive validation tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_archive_storage -v
```

Expected: nested extraction, invalid ZIP, unsafe entry, link/encryption, count, and size tests report `OK`.

- [ ] **Step 6: Commit validation and staging**

```powershell
git add rpa_api/archive_storage.py tests/api/test_archive_storage.py
git commit -m "feat(api): validate and stage zip uploads"
```

---

### Task 4: Add Overwrite Preflight and Rollback Journal

**Files:**
- Modify: `rpa_api/archive_storage.py`
- Modify: `tests/api/test_archive_storage.py`

**Interfaces:**
- Consumes: Validated `_Entry` objects and a fully extracted staging directory.
- Produces: Merge-style archive commit with existing-file preservation, explicit overwrite, and ordinary-error rollback.

- [ ] **Step 1: Write failing collision and overwrite tests**

Add:

```python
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

def test_overwrite_replaces_matching_files_and_keeps_unrelated_files(self) -> None:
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
        self.assertEqual(b"created", (target / "nested" / "b.txt").read_bytes())
        self.assertEqual(b"keep", (target / "unrelated.txt").read_bytes())
```

- [ ] **Step 2: Run collision tests and verify overwrite failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_archive_storage.ArchiveStorageTests.test_existing_file_rejects_whole_archive_by_default tests.api.test_archive_storage.ArchiveStorageTests.test_overwrite_replaces_matching_files_and_keeps_unrelated_files -v
```

Expected: the default rejection test passes and the overwrite test fails because Task 3 always rejects existing files.

- [ ] **Step 3: Add a rollback regression test**

Import `patch`:

```python
from unittest.mock import patch
```

Add:

```python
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

        with patch("rpa_api.archive_storage.os.replace", fail_second_stage_move):
            with self.assertRaisesRegex(ApiError, "ARCHIVE_EXTRACT_ERROR"):
                self.extract(
                    root,
                    make_zip({"a.txt": b"new", "b.txt": b"created"}),
                    overwrite=True,
                )

        self.assertEqual(b"original", (target / "a.txt").read_bytes())
        self.assertFalse((target / "b.txt").exists())
        self.assertEqual([], list((root / "static").glob(".archive-*")))
```

Add `import os` to the test module.

- [ ] **Step 4: Replace the minimal publisher with preflight and rollback**

Replace `_commit_entries` with:

```python
def _commit_entries(
    entries: list[_Entry],
    *,
    stage_root: Path,
    target_root: Path,
    directory_root: Path,
    overwrite: bool,
) -> None:
    prepare_parent(target_root, directory_root)
    _preflight(entries, target_root, directory_root, overwrite)
    backup_root = Path(
        tempfile.mkdtemp(prefix=".archive-backup-", dir=directory_root)
    )
    placed_files: list[Path] = []
    backed_up_files: list[tuple[Path, Path]] = []
    created_directories: list[Path] = []
    try:
        directories = _required_directories(
            entries,
            target_root,
            directory_root,
        )
        for path in directories:
            if not path.exists():
                path.mkdir()
                created_directories.append(path)

        for entry in entries:
            if entry.is_directory:
                continue
            relative = PurePosixPath(entry.relative_path)
            destination = target_root.joinpath(*relative.parts)
            if destination.exists():
                backup = backup_root.joinpath(*relative.parts)
                backup.parent.mkdir(parents=True, exist_ok=True)
                os.replace(destination, backup)
                backed_up_files.append((destination, backup))
            source = stage_root.joinpath(*relative.parts)
            os.replace(source, destination)
            placed_files.append(destination)
    except Exception as exc:
        rollback_errors = _rollback_commit(
            placed_files,
            backed_up_files,
            created_directories,
        )
        details = {"rollback_errors": rollback_errors}
        raise ApiError(
            "ARCHIVE_EXTRACT_ERROR",
            "ZIP 文件提交失败，已执行回滚",
            500,
            details,
        ) from exc
    finally:
        shutil.rmtree(backup_root, ignore_errors=True)
```

Add:

```python
def _preflight(
    entries: list[_Entry],
    target_root: Path,
    directory_root: Path,
    overwrite: bool,
) -> None:
    if target_root.exists():
        if not target_root.is_dir():
            raise ApiError(
                "ARCHIVE_PATH_CONFLICT", "解压目标路径不是目录", 409
            )
        if not target_root.resolve().is_relative_to(directory_root):
            raise ApiError(
                "INVALID_FILE_PATH", "解压目标目录超出允许目录", 400
            )

    for entry in entries:
        destination = target_root.joinpath(
            *PurePosixPath(entry.relative_path).parts
        )
        existing_parent = destination.parent
        while not existing_parent.exists() and existing_parent != directory_root:
            existing_parent = existing_parent.parent
        if not existing_parent.is_dir():
            raise ApiError(
                "ARCHIVE_PATH_CONFLICT", "解压目标父路径不是目录", 409
            )
        if not existing_parent.resolve().is_relative_to(directory_root):
            raise ApiError(
                "INVALID_FILE_PATH", "解压目标路径超出允许目录", 400
            )
        if not destination.exists():
            continue
        if entry.is_directory and destination.is_dir():
            continue
        if entry.is_directory or destination.is_dir():
            raise ApiError(
                "ARCHIVE_PATH_CONFLICT",
                "解压目标存在文件与目录类型冲突",
                409,
            )
        if not overwrite:
            raise ApiError(
                "ARCHIVE_TARGET_EXISTS",
                "至少一个解压目标文件已存在",
                409,
            )


def _required_directories(
    entries: list[_Entry],
    target_root: Path,
    directory_root: Path,
) -> list[Path]:
    directories: set[Path] = set()
    required_leaves = {target_root}
    for entry in entries:
        relative = PurePosixPath(entry.relative_path)
        destination = target_root.joinpath(*relative.parts)
        required_leaves.add(
            destination if entry.is_directory else destination.parent
        )
    for leaf in required_leaves:
        current = leaf
        while current != directory_root:
            directories.add(current)
            current = current.parent
    return sorted(directories, key=lambda path: len(path.parts))


def _rollback_commit(
    placed_files: list[Path],
    backed_up_files: list[tuple[Path, Path]],
    created_directories: list[Path],
) -> list[str]:
    errors: list[str] = []
    for path in reversed(placed_files):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            errors.append(f"remove {path}: {exc}")
    for destination, backup in reversed(backed_up_files):
        try:
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.replace(backup, destination)
        except OSError as exc:
            errors.append(f"restore {destination}: {exc}")
    for path in reversed(created_directories):
        try:
            path.rmdir()
        except OSError:
            pass
    return errors
```

- [ ] **Step 5: Run all archive storage tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_archive_storage -v
```

Expected: all validation, overwrite, preservation, and rollback tests report `OK`.

- [ ] **Step 6: Commit transactional archive publishing**

```powershell
git add rpa_api/archive_storage.py tests/api/test_archive_storage.py
git commit -m "feat(api): commit zip extraction with rollback"
```

---

### Task 5: Expose `extract` Through the Existing HTTP Endpoint

**Files:**
- Modify: `rpa_api/app.py`
- Modify: `tests/api/test_app.py`

**Interfaces:**
- Consumes: `extract_upload` and the two new `ApiConfig` limits.
- Produces: Backward-compatible single-file upload and HTTP 201 archive-extraction response.

- [ ] **Step 1: Add a ZIP helper and failing API extraction tests**

Add imports to `tests/api/test_app.py`:

```python
import io
import zipfile
```

Add:

```python
def make_zip(entries: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return stream.getvalue()
```

Add to `AppTests`:

```python
def test_zip_upload_extracts_to_static_target_directory(self) -> None:
    response = self.client.post(
        f"/api/v1/files/{self.file_directory}/releases/current?extract=true",
        files={
            "file": (
                "release.zip",
                make_zip({"nested/a.txt": b"alpha", "b.txt": b"beta"}),
                "application/zip",
            )
        },
    )

    self.assertEqual(201, response.status_code, response.text)
    self.assertEqual(
        {
            "directory": self.file_directory,
            "path": "releases/current",
            "extracted": True,
            "file_count": 2,
            "total_size": 9,
            "download_base_url": (
                f"/{self.file_directory}/releases/current/"
            ),
        },
        response.json(),
    )
    downloaded = self.client.get(
        f"/{self.file_directory}/releases/current/nested/a.txt"
    )
    self.assertEqual(b"alpha", downloaded.content)

def test_extract_true_rejects_non_zip_but_default_upload_saves_it(self) -> None:
    extracted = self.client.post(
        f"/api/v1/files/{self.file_directory}/batch?extract=true",
        files={"file": ("plain.bin", b"plain")},
    )
    stored = self.client.post(
        f"/api/v1/files/{self.file_directory}/plain.bin",
        files={"file": ("plain.bin", b"plain")},
    )

    self.assertEqual(400, extracted.status_code)
    self.assertEqual("INVALID_ARCHIVE", extracted.json()["error"]["code"])
    self.assertEqual(201, stored.status_code)
```

- [ ] **Step 2: Run focused API tests and verify current behavior fails**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_app.AppTests.test_zip_upload_extracts_to_static_target_directory tests.api.test_app.AppTests.test_extract_true_rejects_non_zip_but_default_upload_saves_it -v
```

Expected: failures because `extract` is ignored and the target is treated as a file path.

- [ ] **Step 3: Add HTTP routing and extraction response**

Import:

```python
from rpa_api.archive_storage import extract_upload
```

Add `extract` to `upload_file`:

```python
extract: bool = Query(False),
```

Immediately after the upload-directory authorization, branch:

```python
if extract:
    extracted = await extract_upload(
        file,
        portable_root=config.portable_root,
        directory=directory,
        relative_path=file_path,
        max_upload_bytes=config.max_upload_size_bytes,
        max_entries=config.max_archive_entries,
        max_extracted_bytes=config.max_extracted_size_bytes,
        overwrite=overwrite,
    )
    download_base_url = None
    if directory in config.download_directories:
        encoded_path = quote(extracted.relative_path, safe="/")
        download_base_url = f"/{directory}/{encoded_path}/"
    return {
        "directory": extracted.directory,
        "path": extracted.relative_path,
        "extracted": True,
        "file_count": extracted.file_count,
        "total_size": extracted.total_size,
        "download_base_url": download_base_url,
    }
```

Leave the existing `store_upload` branch and response byte-for-byte compatible after this block.

- [ ] **Step 4: Test private extraction and explicit overwrite**

Add:

```python
def test_zip_extract_overwrite_and_private_download_response(self) -> None:
    private_directory = f"test_files_{uuid.uuid4().hex}"
    self.file_directories.append(PROJECT_ROOT / private_directory)
    config = replace(
        self.config,
        data_dir=self.root / "archive-private-data",
        upload_directories=(private_directory,),
        download_directories=(),
    )
    target = PROJECT_ROOT / private_directory / "batch"
    target.mkdir(parents=True)
    (target / "a.txt").write_bytes(b"old")
    payload = make_zip({"a.txt": b"new", "b.txt": b"created"})

    with TestClient(create_app(config)) as client:
        rejected = client.post(
            f"/api/v1/files/{private_directory}/batch?extract=true",
            files={"file": ("batch.zip", payload)},
        )
        replaced = client.post(
            (
                f"/api/v1/files/{private_directory}/batch"
                "?extract=true&overwrite=true"
            ),
            files={"file": ("batch.zip", payload)},
        )

    self.assertEqual(409, rejected.status_code)
    self.assertEqual(201, replaced.status_code)
    self.assertIsNone(replaced.json()["download_base_url"])
    self.assertEqual(b"new", (target / "a.txt").read_bytes())
    self.assertEqual(b"created", (target / "b.txt").read_bytes())
```

- [ ] **Step 5: Run all API tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v
```

Expected: all API tests report `OK`, with only environment-dependent link tests allowed to skip.

- [ ] **Step 6: Commit HTTP extraction**

```powershell
git add rpa_api/app.py tests/api/test_app.py
git commit -m "feat(api): expose optional zip extraction"
```

---

### Task 6: Document and Verify ZIP Batch Upload

**Files:**
- Modify: `tests/test_packaging_contract.py`
- Modify: `README.md`
- Modify: `docs/PACKAGING.md`
- Modify: `docs/superpowers/plans/2026-07-24-zip-batch-upload-extraction.md`

**Interfaces:**
- Consumes: Final API and configuration contract.
- Produces: User-facing ZIP upload examples and full regression evidence without packaging.

- [ ] **Step 1: Write a failing documentation contract test**

Add to `PackagingContractTests`:

```python
def test_zip_batch_upload_is_documented(self) -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
    for text in (readme, guide):
        self.assertIn("extract=true", text)
        self.assertIn("max_archive_entries", text)
        self.assertIn("max_extracted_size_bytes", text)
        self.assertIn("1073741824", text)
        self.assertIn("默认不解压", text)
        self.assertIn("解压成功后不保留", text)
```

- [ ] **Step 2: Run the documentation test and verify it fails**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_zip_batch_upload_is_documented -v
```

Expected: failure because ZIP extraction is not yet documented.

- [ ] **Step 3: Update configuration and usage documentation**

Add these fields to the API configuration examples in `README.md` and `docs/PACKAGING.md`:

```json
"max_archive_entries": 10000,
"max_extracted_size_bytes": 1073741824
```

Add this PowerShell example to both documents:

```powershell
curl.exe -X POST `
  -F "file=@D:\files\release.zip" `
  "http://127.0.0.1:8000/api/v1/files/static/releases/2026-07?extract=true"
```

State these exact behaviors in Chinese prose:

- `extract` 默认不传或为 `false`，上传内容按单文件保存。
- `extract=true` 只接受有效 ZIP，目标 URL 路径按目录解释。
- 解压成功后不保留上传 ZIP。
- 默认任一同名文件使整批失败；`overwrite=true` 只替换 ZIP 中的同名文件。
- 最多 10000 个 ZIP 条目、实际解压总量最多 1 GiB，并继续受 100 MiB 上传限制。
- 拒绝路径穿越、加密 ZIP、链接和特殊文件。
- 普通异常会回滚；强制终止、系统崩溃或断电不保证跨文件绝对原子性。

- [ ] **Step 4: Run complete verification**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -m compileall -q rpa_api tests/api
git diff --check
```

Run UTF-8/BOM verification:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; paths=[Path('rpa_api/config.py'),Path('rpa_api/file_storage.py'),Path('rpa_api/archive_storage.py'),Path('rpa_api/app.py'),Path('config/rpa_api.json'),Path('config/rpa_api.example.json'),Path('tests/api/test_config_and_paths.py'),Path('tests/api/test_file_storage.py'),Path('tests/api/test_archive_storage.py'),Path('tests/api/test_app.py'),Path('tests/test_packaging_contract.py'),Path('README.md'),Path('docs/PACKAGING.md'),Path('docs/superpowers/plans/2026-07-24-zip-batch-upload-extraction.md')]; [(p.read_bytes().startswith(bytes([0xef,0xbb,0xbf])) and (_ for _ in ()).throw(AssertionError(f'BOM: {p}'))) or p.read_bytes().decode('utf-8') for p in paths]; print('UTF8_NO_BOM_OK')"
```

Expected: full unittest success, compileall success, silent `git diff --check`, and `UTF8_NO_BOM_OK`.

- [ ] **Step 5: Confirm packaging and user static data were untouched**

Run:

```powershell
git status --short
```

Expected: `static/` remains untracked exactly as before; no new files appear under `build/`, `dist/`, or `release/`.

- [ ] **Step 6: Commit documentation and plan**

```powershell
git add README.md docs/PACKAGING.md tests/test_packaging_contract.py docs/superpowers/plans/2026-07-24-zip-batch-upload-extraction.md
git commit -m "docs: describe zip batch upload extraction"
```
