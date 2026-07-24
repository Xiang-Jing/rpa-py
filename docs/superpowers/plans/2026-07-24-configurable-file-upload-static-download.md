# Configurable File Upload and Static Download Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add configuration-driven multipart file uploads and static downloads to `rpa_api`, create `static/` in Full release staging, and pin all direct dependencies to exact versions.

**Architecture:** `ApiConfig` owns validated directory names and the upload-size limit. A focused `rpa_api/file_storage.py` module enforces path containment and performs bounded temporary writes; `rpa_api/app.py` only adapts HTTP requests and mounts configured `StaticFiles` directories. Packaging and documentation changes expose the same configuration and directory contract without running an actual build.

**Tech Stack:** Python 3.12, FastAPI 0.139.0, Starlette `StaticFiles`, python-multipart 0.0.32, unittest, PyInstaller 6.21.0, PowerShell

## Global Constraints

- `upload_directories` defaults to `["static"]`.
- `download_directories` defaults to `["static"]`.
- `max_upload_size_bytes` defaults to `104857600` bytes.
- Upload uses `POST /api/v1/files/{directory}/{file_path:path}?overwrite=false` with one multipart field named `file`.
- Existing files are rejected unless `overwrite=true`.
- Full release staging contains `static/`; Engine has no file-API contract.
- Do not run PyInstaller, `build.ps1`, or create a ZIP package.
- Requirements files contain exact direct-dependency versions only.
- Every new or modified text file is UTF-8 without BOM.

---

### Task 1: Pin Direct Dependencies

**Files:**
- Modify: `tests/test_packaging_contract.py`
- Modify: `requirements.txt`
- Modify: `requirements-build.txt`

**Interfaces:**
- Consumes: Current `.venv` package versions and the approved `python-multipart==0.0.32`.
- Produces: Reproducible direct runtime and build dependency manifests.

- [ ] **Step 1: Write the failing dependency contract test**

Add this method to `PackagingContractTests` in `tests/test_packaging_contract.py`:

```python
def test_direct_dependencies_are_pinned_to_venv_versions(self) -> None:
    runtime = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    self.assertEqual(
        [
            "pynput==1.8.2",
            "keyboard==0.13.5",
            "pywin32==312",
            "uiautomation==2.0.29",
            "mss==10.2.0",
            "pillow==12.2.0",
            "pywinauto==0.6.9",
            "pyautogui==0.9.54",
            "opencv-python==4.13.0.92",
            "httpx==0.28.1",
            "pydantic==2.13.4",
            "jinja2==3.1.6",
            "openpyxl==3.1.5",
            "fastapi==0.139.0",
            "uvicorn==0.51.0",
            "psutil==7.2.2",
            "python-multipart==0.0.32",
        ],
        runtime,
    )
    build = (ROOT / "requirements-build.txt").read_text(
        encoding="utf-8"
    ).splitlines()
    self.assertEqual(["-r requirements.txt", "pyinstaller==6.21.0"], build)
```

In the existing
`test_build_requirements_and_runtime_artifact_ignores_exist`, replace the
range assertion with:

```python
self.assertIn("pyinstaller==6.21.0", requirements.lower())
```

- [ ] **Step 2: Run the test and verify the range-based files fail**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_direct_dependencies_are_pinned_to_venv_versions -v
```

Expected: `FAIL` because the current files use `>=` and range constraints.

- [ ] **Step 3: Replace both manifests with exact direct versions**

Set `requirements.txt` to:

```text
pynput==1.8.2
keyboard==0.13.5
pywin32==312
uiautomation==2.0.29
mss==10.2.0
pillow==12.2.0
pywinauto==0.6.9
pyautogui==0.9.54
opencv-python==4.13.0.92
httpx==0.28.1
pydantic==2.13.4
jinja2==3.1.6
openpyxl==3.1.5
fastapi==0.139.0
uvicorn==0.51.0
psutil==7.2.2
python-multipart==0.0.32
```

Set `requirements-build.txt` to:

```text
-r requirements.txt
pyinstaller==6.21.0
```

- [ ] **Step 4: Install the approved upload dependency and verify versions**

Run:

```powershell
.\.venv\Scripts\python.exe -m pip install python-multipart==0.0.32
.\.venv\Scripts\python.exe -m pip show python-multipart
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_direct_dependencies_are_pinned_to_venv_versions -v
```

Expected: `Version: 0.0.32` and the test reports `OK`. Do not upgrade pip or other packages.

- [ ] **Step 5: Commit the dependency lock**

```powershell
git add requirements.txt requirements-build.txt tests/test_packaging_contract.py
git commit -m "build: pin direct dependency versions"
```

---

### Task 2: Validate Configurable File Directories

**Files:**
- Modify: `tests/api/test_config_and_paths.py`
- Modify: `rpa_api/config.py`
- Modify: `config/rpa_api.json`
- Modify: `config/rpa_api.example.json`

**Interfaces:**
- Consumes: Portable root supplied to `ApiConfig.load`.
- Produces: `ApiConfig.upload_directories: tuple[str, ...]`, `ApiConfig.download_directories: tuple[str, ...]`, and `ApiConfig.max_upload_size_bytes: int`.

- [ ] **Step 1: Write failing configuration tests**

Extend the JSON fixture in `ConfigTests.test_load_resolves_relative_paths_from_portable_root` with:

```python
"upload_directories": ["static", "incoming"],
"download_directories": ["static"],
"max_upload_size_bytes": 2048,
```

Then add these assertions:

```python
self.assertEqual(("static", "incoming"), config.upload_directories)
self.assertEqual(("static",), config.download_directories)
self.assertEqual(2048, config.max_upload_size_bytes)
```

Add these test methods to `ConfigTests`:

```python
def test_file_directory_defaults_are_static(self) -> None:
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
                }
            ),
            encoding="utf-8",
        )

        config = ApiConfig.load(config_path, portable_root=root)

        self.assertEqual(("static",), config.upload_directories)
        self.assertEqual(("static",), config.download_directories)
        self.assertEqual(104857600, config.max_upload_size_bytes)

def test_empty_file_directory_lists_disable_each_capability(self) -> None:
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
                    "upload_directories": [],
                    "download_directories": [],
                }
            ),
            encoding="utf-8",
        )

        config = ApiConfig.load(config_path, portable_root=root)

        self.assertEqual((), config.upload_directories)
        self.assertEqual((), config.download_directories)

def test_invalid_file_directory_configuration_is_rejected(self) -> None:
    invalid_values = [
        (["../static"], ["static"]),
        (["static/path"], ["static"]),
        (["static", "static"], ["static"]),
        (["api"], ["static"]),
        (["static"], ["health"]),
        ("static", ["static"]),
    ]
    for upload, download in invalid_values:
        with self.subTest(upload=upload, download=download):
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
                            "upload_directories": upload,
                            "download_directories": download,
                        }
                    ),
                    encoding="utf-8",
                )
                with self.assertRaisesRegex(ApiError, "INVALID_CONFIG"):
                    ApiConfig.load(config_path, portable_root=root)
```

- [ ] **Step 2: Run the configuration tests and verify missing fields fail**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_config_and_paths.ConfigTests -v
```

Expected: `ERROR` or `FAIL` because `ApiConfig` does not expose the three fields.

- [ ] **Step 3: Add fields and strict directory-list parsing**

In `rpa_api/config.py`, import `re`, add constants, and append defaulted fields to `ApiConfig`:

```python
import re

DIRECTORY_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
RESERVED_MOUNT_NAMES = frozenset(
    {"api", "health", "docs", "redoc", "openapi.json"}
)

@dataclass(frozen=True)
class ApiConfig:
    # Keep all existing fields unchanged and append these fields last.
    upload_directories: tuple[str, ...] = ("static",)
    download_directories: tuple[str, ...] = ("static",)
    max_upload_size_bytes: int = 104857600
```

Add this helper:

```python
def _directory_names(value: Any, field: str) -> tuple[str, ...]:
    if not isinstance(value, list):
        raise ApiError("INVALID_CONFIG", f"{field} 必须是列表", 500)
    result: list[str] = []
    for index, item in enumerate(value):
        if (
            not isinstance(item, str)
            or not DIRECTORY_NAME_PATTERN.fullmatch(item)
            or item.lower() in RESERVED_MOUNT_NAMES
        ):
            raise ApiError(
                "INVALID_CONFIG",
                f"{field}[{index}] 必须是安全的非保留目录名",
                500,
            )
        if item in result:
            raise ApiError(
                "INVALID_CONFIG",
                f"{field} 不能包含重复目录 {item}",
                500,
            )
        result.append(item)
    return tuple(result)
```

Pass these values in `ApiConfig.load`:

```python
upload_directories=_directory_names(
    raw.get("upload_directories", ["static"]), "upload_directories"
),
download_directories=_directory_names(
    raw.get("download_directories", ["static"]), "download_directories"
),
max_upload_size_bytes=_positive_int(
    raw.get("max_upload_size_bytes", 104857600),
    "max_upload_size_bytes",
),
```

- [ ] **Step 4: Update both API configuration files**

Add these entries after `data_dir` in both `config/rpa_api.json` and `config/rpa_api.example.json`:

```json
"upload_directories": ["static"],
"download_directories": ["static"],
"max_upload_size_bytes": 104857600,
```

- [ ] **Step 5: Run focused and existing configuration tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_config_and_paths -v
```

Expected: all configuration, parameter, and path-resolver tests report `OK`.

- [ ] **Step 6: Commit configuration support**

```powershell
git add rpa_api/config.py config/rpa_api.json config/rpa_api.example.json tests/api/test_config_and_paths.py
git commit -m "feat(api): configure upload and download directories"
```

---

### Task 3: Implement Bounded Atomic File Storage

**Files:**
- Create: `tests/api/test_file_storage.py`
- Create: `rpa_api/file_storage.py`

**Interfaces:**
- Consumes: `UploadFile`, portable root, allowed directory name, relative file path, maximum bytes, and overwrite flag.
- Produces: `StoredFile(directory: str, relative_path: str, size: int)` through `store_upload(...)`.

- [ ] **Step 1: Write failing storage behavior tests**

Create `tests/api/test_file_storage.py`:

```python
from __future__ import annotations

import asyncio
import io
import tempfile
import unittest
from pathlib import Path

from fastapi import UploadFile

from rpa_api.errors import ApiError
from rpa_api.file_storage import store_upload


def upload(data: bytes) -> UploadFile:
    return UploadFile(filename="ignored.bin", file=io.BytesIO(data))


class FileStorageTests(unittest.TestCase):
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


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: Run the new module and verify import failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_file_storage -v
```

Expected: `ERROR` with `ModuleNotFoundError: No module named 'rpa_api.file_storage'`.

- [ ] **Step 3: Implement the minimal safe storage module**

Create `rpa_api/file_storage.py`:

```python
from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from fastapi import UploadFile

from rpa_api.errors import ApiError


CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True)
class StoredFile:
    directory: str
    relative_path: str
    size: int


async def store_upload(
    upload: UploadFile,
    *,
    portable_root: Path,
    directory: str,
    relative_path: str,
    max_bytes: int,
    overwrite: bool,
) -> StoredFile:
    normalized = _normalize_relative_path(relative_path)
    directory_root = (portable_root / directory).resolve()
    directory_root.mkdir(parents=True, exist_ok=True)
    target = directory_root.joinpath(*PurePosixPath(normalized).parts)
    _prepare_parent(target, directory_root)
    if target.exists():
        if target.is_dir():
            raise ApiError(
                "FILE_PATH_CONFLICT", "目标路径是目录，不能写入文件", 409
            )
        if not overwrite:
            raise ApiError("FILE_ALREADY_EXISTS", "目标文件已存在", 409)

    temporary_path: Path | None = None
    size = 0
    try:
        with tempfile.NamedTemporaryFile(
            mode="wb",
            dir=target.parent,
            prefix=f".{target.name}.",
            suffix=".upload",
            delete=False,
        ) as stream:
            temporary_path = Path(stream.name)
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

        if overwrite:
            os.replace(temporary_path, target)
        else:
            try:
                os.link(temporary_path, target)
            except FileExistsError as exc:
                raise ApiError(
                    "FILE_ALREADY_EXISTS", "目标文件已存在", 409
                ) from exc
            temporary_path.unlink()
        temporary_path = None
        return StoredFile(directory=directory, relative_path=normalized, size=size)
    except ApiError:
        raise
    except OSError as exc:
        raise ApiError("FILE_WRITE_ERROR", "无法安全写入目标文件", 500) from exc
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                pass
        await upload.close()


def _normalize_relative_path(value: str) -> str:
    if not value or "\x00" in value:
        raise ApiError("INVALID_FILE_PATH", "文件路径无效", 400)
    normalized = value.replace("\\", "/")
    if normalized.startswith("/") or _looks_like_windows_absolute(normalized):
        raise ApiError("INVALID_FILE_PATH", "文件路径必须是相对路径", 400)
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ApiError("INVALID_FILE_PATH", "文件路径不能包含空段、. 或 ..", 400)
    return "/".join(parts)


def _looks_like_windows_absolute(value: str) -> bool:
    return len(value) >= 2 and value[0].isalpha() and value[1] == ":"


def _prepare_parent(target: Path, directory_root: Path) -> None:
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        resolved_parent = target.parent.resolve()
    except (OSError, RuntimeError) as exc:
        raise ApiError("FILE_PATH_CONFLICT", "无法创建目标父目录", 409) from exc
    if not resolved_parent.is_relative_to(directory_root):
        raise ApiError("INVALID_FILE_PATH", "文件路径超出允许目录", 400)
```

- [ ] **Step 4: Run storage tests and verify all behaviors pass**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_file_storage -v
```

Expected: all five tests report `OK`.

- [ ] **Step 5: Add a link-escape regression when supported**

Add this method to `FileStorageTests`:

```python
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
```

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_file_storage -v
```

Expected: `OK`, with either a pass or one environment-dependent skip for link creation.

- [ ] **Step 6: Commit the storage unit**

```powershell
git add rpa_api/file_storage.py tests/api/test_file_storage.py
git commit -m "feat(api): add bounded atomic file storage"
```

---

### Task 4: Expose Multipart Upload and Static Mounts

**Files:**
- Modify: `tests/api/test_app.py`
- Modify: `rpa_api/app.py`

**Interfaces:**
- Consumes: `ApiConfig` file-directory fields and `store_upload(...)`.
- Produces: POST upload route and one `StaticFiles` mount per configured download directory.

- [ ] **Step 1: Make the API fixture use an isolated portable root**

In `AppTests.setUp`, change the `ApiConfig` root fields to:

```python
self.config = ApiConfig(
    portable_root=self.root,
    config_path=self.root / "config.json",
    host="127.0.0.1",
    port=8000,
    default_script_root=self.scripts,
    allowed_script_roots=(self.scripts,),
    engine_executable=self.root / "app" / "RpaEngine.exe",
    data_dir=self.root / "data",
    cancel_grace_seconds=0.3,
    shutdown_grace_seconds=2.0,
    job_timeout_seconds=5,
    max_queue_size=5,
    max_params_rows=10,
    job_retention_days=15,
    log_retention_days=15,
    upload_directories=("static",),
    download_directories=("static",),
    max_upload_size_bytes=100,
)
```

- [ ] **Step 2: Write failing upload and static-access tests**

Add these methods to `AppTests`:

```python
def test_upload_is_immediately_available_from_static_mount(self) -> None:
    response = self.client.post(
        "/api/v1/files/static/reports/result.bin",
        files={"file": ("client-name.bin", b"payload", "application/octet-stream")},
    )

    self.assertEqual(201, response.status_code, response.text)
    self.assertEqual(
        {
            "directory": "static",
            "path": "reports/result.bin",
            "size": 7,
            "download_url": "/static/reports/result.bin",
        },
        response.json(),
    )
    downloaded = self.client.get("/static/reports/result.bin")
    self.assertEqual(200, downloaded.status_code)
    self.assertEqual(b"payload", downloaded.content)

def test_upload_rejects_existing_file_until_overwrite_is_true(self) -> None:
    url = "/api/v1/files/static/result.bin"
    self.assertEqual(
        201,
        self.client.post(url, files={"file": ("a.bin", b"first")}).status_code,
    )

    rejected = self.client.post(url, files={"file": ("a.bin", b"second")})
    replaced = self.client.post(
        f"{url}?overwrite=true", files={"file": ("a.bin", b"second")}
    )

    self.assertEqual(409, rejected.status_code)
    self.assertEqual("FILE_ALREADY_EXISTS", rejected.json()["error"]["code"])
    self.assertEqual(201, replaced.status_code)
    self.assertEqual(b"second", self.client.get("/static/result.bin").content)

def test_upload_enforces_actual_size_and_allowed_directory(self) -> None:
    too_large = self.client.post(
        "/api/v1/files/static/large.bin",
        files={"file": ("large.bin", b"x" * 101)},
    )
    forbidden = self.client.post(
        "/api/v1/files/flows/run.py",
        files={"file": ("run.py", b"print('unsafe')")},
    )

    self.assertEqual(413, too_large.status_code)
    self.assertEqual("UPLOAD_TOO_LARGE", too_large.json()["error"]["code"])
    self.assertEqual(403, forbidden.status_code)
    self.assertEqual(
        "UPLOAD_DIRECTORY_NOT_ALLOWED", forbidden.json()["error"]["code"]
    )

def test_non_download_upload_directory_has_no_public_url(self) -> None:
    config = replace(
        self.config,
        data_dir=self.root / "private-data",
        upload_directories=("incoming",),
        download_directories=(),
    )
    with TestClient(create_app(config)) as client:
        response = client.post(
            "/api/v1/files/incoming/result.bin",
            files={"file": ("result.bin", b"private")},
        )

        self.assertEqual(201, response.status_code, response.text)
        self.assertIsNone(response.json()["download_url"])
        self.assertEqual(404, client.get("/incoming/result.bin").status_code)
```

- [ ] **Step 3: Run focused API tests and verify missing route failures**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.api.test_app.AppTests.test_upload_is_immediately_available_from_static_mount tests.api.test_app.AppTests.test_upload_rejects_existing_file_until_overwrite_is_true tests.api.test_app.AppTests.test_upload_enforces_actual_size_and_allowed_directory tests.api.test_app.AppTests.test_non_download_upload_directory_has_no_public_url -v
```

Expected: `FAIL` because the upload route and static mount do not exist.

- [ ] **Step 4: Add the HTTP adapter and configured mounts**

Update imports in `rpa_api/app.py`:

```python
from urllib.parse import quote

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.staticfiles import StaticFiles

from rpa_api.file_storage import store_upload
```

After the exception handlers and before replay routes, add:

```python
@app.post(
    "/api/v1/files/{directory}/{file_path:path}",
    status_code=201,
)
async def upload_file(
    directory: str,
    file_path: str,
    file: UploadFile = File(...),
    overwrite: bool = Query(False),
) -> dict[str, Any]:
    if directory not in config.upload_directories:
        raise ApiError(
            "UPLOAD_DIRECTORY_NOT_ALLOWED",
            "该目录未配置为允许上传",
            403,
        )
    stored = await store_upload(
        file,
        portable_root=config.portable_root,
        directory=directory,
        relative_path=file_path,
        max_bytes=config.max_upload_size_bytes,
        overwrite=overwrite,
    )
    download_url = None
    if directory in config.download_directories:
        encoded_path = quote(stored.relative_path, safe="/")
        download_url = f"/{directory}/{encoded_path}"
    return {
        "directory": stored.directory,
        "path": stored.relative_path,
        "size": stored.size,
        "download_url": download_url,
    }
```

Immediately before `return app`, create and mount configured directories:

```python
for directory in set(config.upload_directories) | set(
    config.download_directories
):
    (config.portable_root / directory).mkdir(parents=True, exist_ok=True)
for directory in config.download_directories:
    app.mount(
        f"/{directory}",
        StaticFiles(directory=config.portable_root / directory),
        name=f"files-{directory}",
    )
```

- [ ] **Step 5: Run all API tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v
```

Expected: all API tests report `OK`; no directory is created in the repository by test fixtures.

- [ ] **Step 6: Commit the HTTP API**

```powershell
git add rpa_api/app.py tests/api/test_app.py
git commit -m "feat(api): expose uploads and static files"
```

---

### Task 5: Add Full-Package Directory Contract and Documentation

**Files:**
- Modify: `tests/test_packaging_contract.py`
- Modify: `build.ps1`
- Modify: `README.md`
- Modify: `docs/PACKAGING.md`

**Interfaces:**
- Consumes: Approved configuration and route contract.
- Produces: Full release staging with `static/` and operator-facing usage examples.

- [ ] **Step 1: Write the failing packaging and documentation contract**

Add this method to `PackagingContractTests`:

```python
def test_full_build_creates_static_directory_and_documents_file_api(self) -> None:
    build = (ROOT / "build.ps1").read_text(encoding="utf-8")
    self.assertIn(
        'if ($Target -eq "Full") {\n'
        '    New-Item -ItemType Directory -Path (Join-Path $stageRoot "static")',
        build,
    )
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
    for text in (readme, guide):
        self.assertIn("upload_directories", text)
        self.assertIn("download_directories", text)
        self.assertIn("max_upload_size_bytes", text)
        self.assertIn("/api/v1/files/static/", text)
        self.assertIn("/static/", text)
        self.assertIn("overwrite=true", text)
```

- [ ] **Step 2: Run the contract and verify missing build/docs content**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_full_build_creates_static_directory_and_documents_file_api -v
```

Expected: `FAIL` because `static/` and file API usage are absent.

- [ ] **Step 3: Create static only for Full staging**

Inside the existing `if ($Target -eq "Full")` runtime-directory block in `build.ps1`, add:

```powershell
New-Item -ItemType Directory -Path (Join-Path $stageRoot "static") -Force | Out-Null
```

Keep the existing API log and job directory creation in the same block. Do not run the build script.

- [ ] **Step 4: Document configuration and PowerShell upload usage**

Add the following example, with surrounding prose appropriate to each file, to both `README.md` and `docs/PACKAGING.md`:

```json
{
  "upload_directories": ["static"],
  "download_directories": ["static"],
  "max_upload_size_bytes": 104857600
}
```

Document these PowerShell calls:

```powershell
curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "http://127.0.0.1:8000/api/v1/files/static/reports/result.xlsx"

curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "http://127.0.0.1:8000/api/v1/files/static/reports/result.xlsx?overwrite=true"

Invoke-WebRequest `
  "http://127.0.0.1:8000/static/reports/result.xlsx" `
  -OutFile ".\result.xlsx"
```

State explicitly that configuration changes require an API restart, only Full packages contain `static/`, default uploads do not overwrite, and the service must remain on a trusted intranet.

- [ ] **Step 5: Run packaging, API, compile, and encoding verification**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -m compileall rpa_api tests/api
git diff --check
```

Then run this UTF-8/BOM check:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; paths=[Path('requirements.txt'),Path('requirements-build.txt'),Path('rpa_api/config.py'),Path('rpa_api/file_storage.py'),Path('rpa_api/app.py'),Path('config/rpa_api.json'),Path('config/rpa_api.example.json'),Path('tests/api/test_config_and_paths.py'),Path('tests/api/test_file_storage.py'),Path('tests/api/test_app.py'),Path('tests/test_packaging_contract.py'),Path('build.ps1'),Path('README.md'),Path('docs/PACKAGING.md')]; [(p.read_bytes().startswith(bytes([0xef,0xbb,0xbf])) and (_ for _ in ()).throw(AssertionError(f'BOM: {p}'))) or p.read_bytes().decode('utf-8') for p in paths]; print('UTF8_NO_BOM_OK')"
```

Expected: the full unittest suite reports `OK`, compileall succeeds, `git diff --check` is silent, and the encoding command prints `UTF8_NO_BOM_OK`.

- [ ] **Step 6: Confirm no package artifacts were created**

Run:

```powershell
git status --short
```

Expected: only intended source, configuration, test, plan, and documentation changes are present; no new files under `build/`, `dist/`, or `release/`.

- [ ] **Step 7: Commit packaging and documentation**

```powershell
git add build.ps1 README.md docs/PACKAGING.md tests/test_packaging_contract.py docs/superpowers/plans/2026-07-24-configurable-file-upload-static-download.md
git commit -m "docs: describe configurable file transfer"
```
