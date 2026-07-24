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


async def store_upload(
    upload: UploadFile,
    *,
    portable_root: Path,
    directory: str,
    relative_path: str,
    max_bytes: int,
    overwrite: bool,
) -> StoredFile:
    temporary_path: Path | None = None
    try:
        normalized = normalize_relative_path(relative_path)
        directory_root = prepare_directory_root(portable_root, directory)
        target = directory_root.joinpath(*PurePosixPath(normalized).parts)
        prepare_parent(target, directory_root)
        if target.exists():
            if target.is_dir():
                raise ApiError(
                    "FILE_PATH_CONFLICT", "目标路径是目录，不能写入文件", 409
                )
            if not overwrite:
                raise ApiError("FILE_ALREADY_EXISTS", "目标文件已存在", 409)

        temporary_path, size = await write_upload_to_temp(
            upload,
            destination_dir=target.parent,
            max_bytes=max_bytes,
            prefix=f".{target.name}.",
            suffix=".upload",
        )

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


def _looks_like_windows_absolute(value: str) -> bool:
    return len(value) >= 2 and value[0].isalpha() and value[1] == ":"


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
