from __future__ import annotations

import io
import json
import shutil
import tempfile
import time
import unittest
import uuid
import warnings
import zipfile
from dataclasses import replace
from pathlib import Path

from starlette.exceptions import StarletteDeprecationWarning

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
    category=StarletteDeprecationWarning,
)

from fastapi.testclient import TestClient

from rpa_api.app import create_app
from rpa_api.config import ApiConfig


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def write_script(path: Path, source: str, *, params_file: bytes | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    if params_file is not None:
        path.with_name("params.json").write_bytes(params_file)
    return path


def make_zip(entries: dict[str, bytes]) -> bytes:
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in entries.items():
            archive.writestr(name, content)
    return stream.getvalue()


class AppTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        self.file_directory = f"test_files_{uuid.uuid4().hex}"
        self.file_directories = [PROJECT_ROOT / self.file_directory]
        self.config = ApiConfig(
            portable_root=PROJECT_ROOT,
            config_path=self.root / "config.json",
            host="127.0.0.1",
            port=8000,
            default_script_root=self.scripts,
            allowed_script_roots=(self.scripts,),
            engine_executable=PROJECT_ROOT / "app" / "RpaEngine.exe",
            data_dir=self.root / "data",
            cancel_grace_seconds=0.3,
            shutdown_grace_seconds=2.0,
            job_timeout_seconds=5,
            max_queue_size=5,
            max_params_rows=10,
            job_retention_days=15,
            log_retention_days=15,
            upload_directories=(self.file_directory,),
            download_directories=(self.file_directory,),
            max_upload_size_bytes=1024,
        )
        self._client_context = TestClient(create_app(self.config))
        self.client = self._client_context.__enter__()

    def tearDown(self) -> None:
        self._client_context.__exit__(None, None, None)
        project_root = PROJECT_ROOT.resolve()
        for path in self.file_directories:
            resolved = path.resolve()
            if (
                resolved.parent == project_root
                and resolved.name.startswith("test_files_")
            ):
                shutil.rmtree(resolved, ignore_errors=True)
        self._temp.cleanup()

    def wait_for_status(self, job_id: str, statuses: set[str], timeout: float = 5) -> dict:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            response = self.client.get(f"/api/v1/replays/{job_id}")
            self.assertEqual(200, response.status_code, response.text)
            body = response.json()
            if body["status"] in statuses:
                return body
            time.sleep(0.02)
        self.fail(f"job {job_id} did not reach {statuses}")

    def make_blocking_script(self, name: str) -> Path:
        return write_script(
            self.scripts / name / "run.py",
            "import json, os, time\n"
            "from pathlib import Path\n"
            "def run():\n"
            "    control = Path(os.environ['RPA_CONTROL_FILE'])\n"
            "    while not json.loads(control.read_text(encoding='utf-8')).get('stop'):\n"
            "        time.sleep(0.02)\n",
        )

    def test_create_parameterized_replay_uses_request_params_without_echo_or_mutation(self) -> None:
        output = self.root / "received.json"
        original_params = b'[{"stock_code":"original"}]'
        script = write_script(
            self.scripts / "parameterized" / "run.py",
            "import json\n"
            "from pathlib import Path\n"
            f"OUTPUT = Path({str(output)!r})\n"
            "def run_once(stock_code):\n"
            "    OUTPUT.write_text(json.dumps(stock_code), encoding='utf-8')\n",
            params_file=original_params,
        )

        response = self.client.post(
            "/api/v1/replays",
            json={"script": "parameterized", "params": {"stock_code": "688825.SH"}},
        )

        self.assertEqual(202, response.status_code, response.text)
        body = response.json()
        self.assertEqual("queued", body["status"])
        self.assertNotIn("params", json.dumps(body, ensure_ascii=False))
        finished = self.wait_for_status(body["job_id"], {"succeeded"})
        self.assertEqual("688825.SH", json.loads(output.read_text(encoding="utf-8")))
        self.assertEqual(original_params, script.with_name("params.json").read_bytes())
        self.assertNotIn("params", json.dumps(finished, ensure_ascii=False))

    def test_create_writes_readable_job_metadata_and_replay_header(self) -> None:
        script = write_script(
            self.scripts / "daily_report" / "run.py",
            "def run_once(secret=None):\n    return secret\n",
        )

        response = self.client.post(
            "/api/v1/replays",
            json={
                "script": "daily_report",
                "params": {"secret": "TOP_SECRET_TEST_VALUE"},
            },
        )

        self.assertEqual(202, response.status_code, response.text)
        created = response.json()
        self.wait_for_status(created["job_id"], {"succeeded"})
        job = self.client.app.state.repository.get_job(created["job_id"])
        job_dir = job.log_path.parent
        metadata = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
        header = (job_dir / "replay.log").read_text(encoding="utf-8")
        self.assertEqual(created["job_id"], metadata["job_id"])
        self.assertEqual("daily_report", metadata["flow_name"])
        self.assertEqual("daily_report", metadata["requested_script"])
        self.assertEqual(str(script.resolve()), metadata["resolved_script_path"])
        self.assertIn("engine_version", metadata)
        self.assertEqual(metadata["created_at"], job.created_at.isoformat())
        self.assertRegex(
            job_dir.name,
            r"^\d{2}-\d{2}-\d{2}__daily_report__[0-9a-f]{8,32}$",
        )
        self.assertTrue(header.startswith(f"任务ID: {created['job_id']}\n"))
        self.assertNotIn(
            "TOP_SECRET_TEST_VALUE", json.dumps(metadata, ensure_ascii=False)
        )
        self.assertNotIn("TOP_SECRET_TEST_VALUE", header)
        service_logs = "".join(
            path.read_text(encoding="utf-8")
            for path in (self.config.data_dir / "logs").glob("*.log")
        )
        self.assertNotIn("TOP_SECRET_TEST_VALUE", service_logs)

    def test_job_files_are_ready_before_database_job_becomes_visible(self) -> None:
        write_script(
            self.scripts / "ready_first" / "run.py",
            "def run():\n    return None\n",
        )
        repository = self.client.app.state.repository
        original_create_job = repository.create_job

        def create_job_after_file_check(**kwargs):
            self.assertTrue(kwargs["log_path"].is_file())
            self.assertTrue(kwargs["log_path"].with_name("job.json").is_file())
            return original_create_job(**kwargs)

        repository.create_job = create_job_after_file_check
        try:
            response = self.client.post(
                "/api/v1/replays", json={"script": "ready_first"}
            )
        finally:
            repository.create_job = original_create_job

        self.assertEqual(202, response.status_code, response.text)
        self.wait_for_status(response.json()["job_id"], {"succeeded"})

    def test_parameterized_script_without_request_params_returns_stable_error(self) -> None:
        write_script(
            self.scripts / "required" / "run.py",
            "def run_once(value=None):\n    return value\n",
            params_file=b"[{}]",
        )

        response = self.client.post("/api/v1/replays", json={"script": "required"})

        self.assertEqual(422, response.status_code)
        self.assertEqual("PARAMS_REQUIRED", response.json()["error"]["code"])

    def test_missing_script_and_missing_job_have_stable_errors(self) -> None:
        response = self.client.post("/api/v1/replays", json={"script": "missing"})
        self.assertEqual(404, response.status_code)
        self.assertEqual("SCRIPT_NOT_FOUND", response.json()["error"]["code"])

        response = self.client.get("/api/v1/replays/missing")
        self.assertEqual(404, response.status_code)
        self.assertEqual("JOB_NOT_FOUND", response.json()["error"]["code"])

    def test_queued_and_running_jobs_can_be_cancelled_independently(self) -> None:
        self.make_blocking_script("blocking")
        write_script(self.scripts / "queued" / "run.py", "def run():\n    return None\n")
        first = self.client.post(
            "/api/v1/replays", json={"script": "blocking"}
        ).json()
        self.wait_for_status(first["job_id"], {"running"})
        second = self.client.post("/api/v1/replays", json={"script": "queued"}).json()

        queued_cancel = self.client.post(
            f"/api/v1/replays/{second['job_id']}/cancel"
        )
        running_cancel = self.client.post(
            f"/api/v1/replays/{first['job_id']}/cancel"
        )

        self.assertEqual("cancelled", queued_cancel.json()["status"])
        self.assertEqual("cancelling", running_cancel.json()["status"])
        self.wait_for_status(first["job_id"], {"cancelled"})
        repeated = self.client.post(f"/api/v1/replays/{second['job_id']}/cancel")
        self.assertEqual(409, repeated.status_code)
        self.assertEqual("JOB_ALREADY_FINISHED", repeated.json()["error"]["code"])

    def test_log_paging_preserves_utf8_character_boundaries(self) -> None:
        write_script(
            self.scripts / "logging" / "run.py",
            "def run():\n    print('甲乙丙', flush=True)\n",
        )
        created = self.client.post(
            "/api/v1/replays", json={"script": "logging"}
        ).json()
        self.wait_for_status(created["job_id"], {"succeeded"})
        job = self.client.app.state.repository.get_job(created["job_id"])
        output_offset = job.log_path.read_bytes().index("甲".encode("utf-8"))

        first = self.client.get(
            f"/api/v1/replays/{created['job_id']}/logs",
            params={"offset": output_offset, "limit": 1},
        )

        self.assertEqual(200, first.status_code, first.text)
        self.assertEqual("甲", first.json()["text"])
        self.assertEqual(output_offset + 3, first.json()["next_offset"])
        second = self.client.get(
            f"/api/v1/replays/{created['job_id']}/logs",
            params={"offset": first.json()["next_offset"], "limit": 1},
        )
        self.assertEqual("乙", second.json()["text"])

    def test_list_filter_and_health(self) -> None:
        write_script(self.scripts / "plain" / "run.py", "def run():\n    return None\n")
        created = self.client.post("/api/v1/replays", json={"script": "plain"}).json()
        self.wait_for_status(created["job_id"], {"succeeded"})

        response = self.client.get(
            "/api/v1/replays", params={"status": "succeeded", "offset": 0, "limit": 10}
        )
        health = self.client.get("/health")

        self.assertEqual([created["job_id"]], [item["job_id"] for item in response.json()["items"]])
        self.assertEqual(200, health.status_code)
        self.assertEqual("healthy", health.json()["status"])

    def test_api_does_not_expose_remote_shutdown_route(self) -> None:
        paths = {route.path for route in self.client.app.routes}

        self.assertNotIn("/shutdown", paths)
        self.assertNotIn("/api/v1/shutdown", paths)

    def test_upload_is_immediately_available_from_static_mount(self) -> None:
        response = self.client.post(
            f"/api/v1/files/{self.file_directory}/reports/result.bin",
            files={
                "file": (
                    "client-name.bin",
                    b"payload",
                    "application/octet-stream",
                )
            },
        )

        self.assertEqual(201, response.status_code, response.text)
        self.assertEqual(
            {
                "directory": self.file_directory,
                "path": "reports/result.bin",
                "size": 7,
                "download_url": (
                    f"/{self.file_directory}/reports/result.bin"
                ),
            },
            response.json(),
        )
        downloaded = self.client.get(
            f"/{self.file_directory}/reports/result.bin"
        )
        self.assertEqual(200, downloaded.status_code)
        self.assertEqual(b"payload", downloaded.content)

    def test_upload_rejects_existing_file_until_overwrite_is_true(self) -> None:
        url = f"/api/v1/files/{self.file_directory}/result.bin"
        self.assertEqual(
            201,
            self.client.post(
                url, files={"file": ("a.bin", b"first")}
            ).status_code,
        )

        rejected = self.client.post(
            url, files={"file": ("a.bin", b"second")}
        )
        replaced = self.client.post(
            f"{url}?overwrite=true",
            files={"file": ("a.bin", b"second")},
        )

        self.assertEqual(409, rejected.status_code)
        self.assertEqual("FILE_ALREADY_EXISTS", rejected.json()["error"]["code"])
        self.assertEqual(201, replaced.status_code)
        self.assertEqual(
            b"second",
            self.client.get(f"/{self.file_directory}/result.bin").content,
        )

    def test_upload_enforces_actual_size_and_allowed_directory(self) -> None:
        too_large = self.client.post(
            f"/api/v1/files/{self.file_directory}/large.bin",
            files={"file": ("large.bin", b"x" * 1025)},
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
        private_directory = f"test_files_{uuid.uuid4().hex}"
        self.file_directories.append(PROJECT_ROOT / private_directory)
        config = replace(
            self.config,
            data_dir=self.root / "private-data",
            upload_directories=(private_directory,),
            download_directories=(),
        )
        with TestClient(create_app(config)) as client:
            response = client.post(
                f"/api/v1/files/{private_directory}/result.bin",
                files={"file": ("result.bin", b"private")},
            )

            self.assertEqual(201, response.status_code, response.text)
            self.assertIsNone(response.json()["download_url"])
            self.assertEqual(
                404,
                client.get(f"/{private_directory}/result.bin").status_code,
            )

    def test_zip_upload_extracts_to_static_target_directory(self) -> None:
        response = self.client.post(
            (
                f"/api/v1/files/{self.file_directory}/releases/current"
                "?extract=true"
            ),
            files={
                "file": (
                    "release.zip",
                    make_zip(
                        {"nested/a.txt": b"alpha", "b.txt": b"beta"}
                    ),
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
        self.assertEqual(200, downloaded.status_code)
        self.assertEqual(b"alpha", downloaded.content)

    def test_extract_true_rejects_non_zip_but_default_upload_saves_it(
        self,
    ) -> None:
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

    def test_queue_limit_returns_429(self) -> None:
        self.make_blocking_script("limit-blocking")
        write_script(self.scripts / "limit-queued" / "run.py", "def run():\n    return None\n")
        limited_config = replace(
            self.config,
            data_dir=self.root / "limited-data",
            max_queue_size=1,
        )
        with TestClient(create_app(limited_config)) as limited:
            first = limited.post(
                "/api/v1/replays", json={"script": "limit-blocking"}
            ).json()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                if limited.get(f"/api/v1/replays/{first['job_id']}").json()["status"] == "running":
                    break
                time.sleep(0.02)
            limited.post("/api/v1/replays", json={"script": "limit-queued"})

            response = limited.post(
                "/api/v1/replays", json={"script": "limit-queued"}
            )

            self.assertEqual(429, response.status_code)
            self.assertEqual("QUEUE_FULL", response.json()["error"]["code"])
            job_directories = list(
                (limited_config.data_dir / "jobs").glob("*/*")
            )
            self.assertEqual(2, len(job_directories))
            self.assertTrue(
                all((path / "job.json").is_file() for path in job_directories)
            )
            limited.post(f"/api/v1/replays/{first['job_id']}/cancel")


if __name__ == "__main__":
    unittest.main()
