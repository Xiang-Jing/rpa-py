from __future__ import annotations

import logging
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, File, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from rpa_api.archive_storage import extract_upload
from rpa_api.config import ApiConfig
from rpa_api.errors import ApiError
from rpa_api.executor import ProcessExecutor
from rpa_api.file_storage import store_upload
from rpa_api.job_files import (
    derive_flow_name,
    make_job_files,
    write_job_metadata,
    write_replay_header,
)
from rpa_api.models import JobFiles, JobStatus, ReplayJob, normalize_params
from rpa import __version__
from rpa.logging_utils import configure_dated_logging, remove_dated_logging
from rpa_api.maintenance import RetentionWorker
from rpa_api.path_resolver import resolve_script, validate_script_request
from rpa_api.repository import JobRepository
from rpa_api.scheduler import ReplayScheduler


LOGGER = logging.getLogger(__name__)
ENGINE_VERSION = __version__


class ReplayCreateRequest(BaseModel):
    script: str = Field(min_length=1)
    params: Any | None = None


def create_app(config: ApiConfig) -> FastAPI:
    log_handler = configure_dated_logging(
        config.data_dir / "logs",
        "api",
        retention_days=config.log_retention_days,
    )
    repository = JobRepository(config.data_dir / "jobs.sqlite3")
    executor = ProcessExecutor(config)
    scheduler = ReplayScheduler(config, repository, executor)
    retention_worker = RetentionWorker(config, repository)

    @asynccontextmanager
    async def lifespan(application: FastAPI):
        nonlocal log_handler
        log_handler = configure_dated_logging(
            config.data_dir / "logs",
            "api",
            retention_days=config.log_retention_days,
        )
        try:
            LOGGER.info("RPA API configured")
            repository.initialize()
            scheduler.start()
            retention_worker.start()
            application.state.repository = repository
            application.state.scheduler = scheduler
            application.state.retention_worker = retention_worker
            yield
        finally:
            try:
                scheduler.stop(timeout=config.shutdown_grace_seconds)
            finally:
                try:
                    retention_worker.stop(config.shutdown_grace_seconds)
                finally:
                    remove_dated_logging(log_handler)

    app = FastAPI(title="RPA Replay API", version=ENGINE_VERSION, lifespan=lifespan)

    @app.exception_handler(ApiError)
    async def handle_api_error(_request: Request, exc: ApiError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={
                "error": {
                    "code": exc.code,
                    "message": exc.message,
                    "details": exc.details,
                }
            },
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        _request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "error": {
                    "code": "INVALID_REQUEST",
                    "message": "请求格式不正确",
                    "details": {"errors": exc.errors()},
                }
            },
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(_request: Request, exc: Exception) -> JSONResponse:
        LOGGER.exception("Unhandled RPA API error", exc_info=exc)
        return JSONResponse(
            status_code=500,
            content={
                "error": {
                    "code": "INTERNAL_ERROR",
                    "message": "服务内部错误",
                    "details": {},
                }
            },
        )

    @app.post("/api/v1/replays", status_code=202)
    def create_replay(request_body: ReplayCreateRequest) -> dict[str, Any]:
        params_rows = normalize_params(request_body.params, config.max_params_rows)
        contract = resolve_script(request_body.script, config)
        validate_script_request(contract, params_rows)
        job_id = str(uuid.uuid4())
        created_at = datetime.now().astimezone()
        flow_name = derive_flow_name(contract.path)
        files = make_job_files(
            config.data_dir, job_id, flow_name, created_at
        )
        try:
            write_job_metadata(
                files.metadata_path,
                job_id=job_id,
                flow_name=flow_name,
                requested_script=request_body.script,
                resolved_script_path=contract.path,
                engine_version=ENGINE_VERSION,
                created_at=created_at,
            )
            write_replay_header(
                files.log_path,
                job_id=job_id,
                flow_name=flow_name,
                resolved_script_path=contract.path,
                engine_version=ENGINE_VERSION,
                created_at=created_at,
            )
            job = repository.create_job(
                job_id=job_id,
                script_path=contract.path,
                params_rows=params_rows,
                log_path=files.log_path,
                control_path=files.control_path,
                max_queue_size=config.max_queue_size,
                created_at=created_at,
            )
        except Exception:
            _remove_created_job_directory(files, config.data_dir / "jobs")
            raise
        position = repository.queue_position(job.id)
        scheduler.notify()
        return _public_job(job, position)

    @app.post(
        "/api/v1/files/{directory}/{file_path:path}",
        status_code=201,
    )
    async def upload_file(
        directory: str,
        file_path: str,
        file: UploadFile = File(...),
        overwrite: bool = Query(False),
        extract: bool = Query(False),
    ) -> dict[str, Any]:
        if directory not in config.upload_directories:
            raise ApiError(
                "UPLOAD_DIRECTORY_NOT_ALLOWED",
                "该目录未配置为允许上传",
                403,
            )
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

    @app.get("/api/v1/replays/{job_id}")
    def get_replay(job_id: str) -> dict[str, Any]:
        job = repository.get_job(job_id)
        return _public_job(job, repository.queue_position(job.id))

    @app.get("/api/v1/replays")
    def list_replays(
        status: JobStatus | None = None,
        offset: int = Query(0, ge=0),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        jobs = repository.list_jobs(status=status, offset=offset, limit=limit)
        return {
            "items": [
                _public_job(job, repository.queue_position(job.id)) for job in jobs
            ],
            "offset": offset,
            "limit": limit,
        }

    @app.get("/api/v1/replays/{job_id}/logs")
    def get_replay_logs(
        job_id: str,
        offset: int = Query(0, ge=0),
        limit: int = Query(65536, ge=1, le=1048576),
    ) -> dict[str, Any]:
        job = repository.get_job(job_id)
        return _read_log_page(job.log_path, offset=offset, limit=limit)

    @app.post("/api/v1/replays/{job_id}/cancel")
    def cancel_replay(job_id: str) -> dict[str, Any]:
        job = repository.request_cancel(job_id)
        scheduler.notify()
        return _public_job(job, repository.queue_position(job.id))

    @app.get("/health")
    def health() -> JSONResponse:
        database_ok = repository.healthcheck()
        scheduler_ok = scheduler.is_alive()
        healthy = database_ok and scheduler_ok
        return JSONResponse(
            status_code=200 if healthy else 503,
            content={
                "status": "healthy" if healthy else "unhealthy",
                "components": {
                    "database": "healthy" if database_ok else "unhealthy",
                    "scheduler": "healthy" if scheduler_ok else "unhealthy",
                },
            },
        )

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

    return app


def _public_job(job: ReplayJob, queue_position: int | None) -> dict[str, Any]:
    return {
        "job_id": job.id,
        "status": job.status.value,
        "script_path": str(job.script_path),
        "queue_position": queue_position,
        "created_at": job.created_at.isoformat(),
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "exit_code": job.exit_code,
        "error_code": job.error_code,
        "error_message": job.error_message,
    }


def _read_log_page(path: Path, *, offset: int, limit: int) -> dict[str, Any]:
    if not path.exists():
        return {"text": "", "next_offset": offset, "eof": True}
    size = path.stat().st_size
    if offset >= size:
        return {"text": "", "next_offset": offset, "eof": True}
    with path.open("rb") as stream:
        stream.seek(offset)
        chunk = stream.read(limit + 3)

    if offset > 0 and chunk and 0x80 <= chunk[0] <= 0xBF:
        raise ApiError(
            "INVALID_LOG_OFFSET",
            "offset 位于 UTF-8 字符中间，请使用上次返回的 next_offset",
            400,
        )

    if offset + len(chunk) >= size and len(chunk) <= limit:
        try:
            text = chunk.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ApiError("INVALID_LOG_ENCODING", "任务日志不是有效 UTF-8", 500) from exc
        used = len(chunk)
    else:
        text = ""
        used = 0
        maximum = min(len(chunk), limit + 3)
        for end in range(min(limit, len(chunk)), maximum + 1):
            try:
                text = chunk[:end].decode("utf-8")
                used = end
                break
            except UnicodeDecodeError:
                continue
        if used == 0:
            raise ApiError("INVALID_LOG_ENCODING", "任务日志不是有效 UTF-8", 500)
    next_offset = offset + used
    return {"text": text, "next_offset": next_offset, "eof": next_offset >= size}


def _remove_created_job_directory(files: JobFiles, jobs_root: Path) -> None:
    resolved_directory = files.directory.resolve()
    resolved_jobs_root = jobs_root.resolve()
    if not resolved_directory.is_relative_to(resolved_jobs_root):
        return
    for path in (files.metadata_path, files.log_path):
        resolved_path = path.resolve()
        if resolved_path.parent != resolved_directory:
            continue
        try:
            resolved_path.unlink(missing_ok=True)
        except OSError:
            return
    try:
        resolved_directory.rmdir()
    except OSError:
        return
