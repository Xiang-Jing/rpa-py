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
            try:
                archive_path.unlink(missing_ok=True)
            except OSError:
                pass
        if stage_root is not None:
            shutil.rmtree(stage_root, ignore_errors=True)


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
                with (
                    archive.open(entry.info) as source,
                    destination.open("xb") as output,
                ):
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
    preserve_backup = False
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
        preserve_backup = bool(rollback_errors)
        raise ApiError(
            "ARCHIVE_EXTRACT_ERROR",
            "ZIP 文件提交失败，已执行回滚",
            500,
            {"rollback_errors": rollback_errors},
        ) from exc
    finally:
        if not preserve_backup:
            shutil.rmtree(backup_root, ignore_errors=True)


def _preflight(
    entries: list[_Entry],
    target_root: Path,
    directory_root: Path,
    overwrite: bool,
) -> None:
    _validate_existing_parent(target_root, directory_root)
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
        _validate_existing_parent(destination, directory_root)
        if not destination.exists():
            continue
        if entry.is_directory and destination.is_dir():
            if not destination.resolve().is_relative_to(directory_root):
                raise ApiError(
                    "INVALID_FILE_PATH", "解压目标路径超出允许目录", 400
                )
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


def _validate_existing_parent(path: Path, directory_root: Path) -> None:
    existing_parent = path.parent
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
