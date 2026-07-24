from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from rpa_api.config import ApiConfig
from rpa_api.errors import ApiError
from rpa_api.models import normalize_params
from rpa_api.path_resolver import resolve_script, validate_script_request


def write_script(path: Path, source: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")
    return path


class ConfigTests(unittest.TestCase):
    def test_load_resolves_relative_paths_from_portable_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_dir = root / "config"
            config_dir.mkdir()
            config_path = config_dir / "rpa_api.json"
            config_path.write_text(
                json.dumps(
                    {
                        "host": "0.0.0.0",
                        "port": 8123,
                        "default_script_root": "flows",
                        "allowed_script_roots": ["flows"],
                        "engine_executable": "app/RpaEngine.exe",
                        "data_dir": "var/rpa_api",
                        "upload_directories": ["static", "incoming"],
                        "download_directories": ["static"],
                        "max_upload_size_bytes": 2048,
                        "max_archive_entries": 25,
                        "max_extracted_size_bytes": 4096,
                        "cancel_grace_seconds": 2,
                        "shutdown_grace_seconds": 4,
                        "job_timeout_seconds": 30,
                        "max_queue_size": 5,
                        "max_params_rows": 7,
                        "job_retention_days": 16,
                        "log_retention_days": 17,
                    }
                ),
                encoding="utf-8",
            )

            config = ApiConfig.load(config_path, portable_root=root)

            self.assertEqual(root.resolve(), config.portable_root)
            self.assertEqual((root / "flows").resolve(), config.default_script_root)
            self.assertEqual(((root / "flows").resolve(),), config.allowed_script_roots)
            self.assertEqual((root / "app" / "RpaEngine.exe").resolve(), config.engine_executable)
            self.assertEqual((root / "var" / "rpa_api").resolve(), config.data_dir)
            self.assertEqual(("static", "incoming"), config.upload_directories)
            self.assertEqual(("static",), config.download_directories)
            self.assertEqual(2048, config.max_upload_size_bytes)
            self.assertEqual(25, config.max_archive_entries)
            self.assertEqual(4096, config.max_extracted_size_bytes)
            self.assertEqual(8123, config.port)
            self.assertEqual(4.0, config.shutdown_grace_seconds)
            self.assertEqual(16, config.job_retention_days)
            self.assertEqual(17, config.log_retention_days)
            self.assertFalse(config.engine_executable.exists())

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
            self.assertEqual(10000, config.max_archive_entries)
            self.assertEqual(1073741824, config.max_extracted_size_bytes)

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
            (["static", "STATIC"], ["static"]),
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

    def test_load_rejects_default_root_outside_allowed_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "rpa_api.json"
            config_path.write_text(
                json.dumps(
                    {
                        "default_script_root": "flows",
                        "allowed_script_roots": ["allowed"],
                        "engine_executable": "app/RpaEngine.exe",
                        "data_dir": "var/rpa_api",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ApiError, "INVALID_CONFIG"):
                ApiConfig.load(config_path, portable_root=root)

    def test_load_rejects_data_dir_under_any_allowed_script_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_path = root / "rpa_api.json"
            config_path.write_text(
                json.dumps(
                    {
                        "default_script_root": "flows",
                        "allowed_script_roots": ["flows", "shared"],
                        "engine_executable": "app/RpaEngine.exe",
                        "data_dir": "shared/runtime",
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ApiError, "INVALID_CONFIG"):
                ApiConfig.load(config_path, portable_root=root)


class ParamsTests(unittest.TestCase):
    def test_normalize_one_object_to_one_row(self) -> None:
        self.assertEqual([{"value": 1}], normalize_params({"value": 1}, max_rows=10))

    def test_normalize_copies_a_list_of_objects(self) -> None:
        source = [{"value": 1}, {"value": 2}]
        result = normalize_params(source, max_rows=10)
        self.assertEqual(source, result)
        self.assertIsNot(source, result)
        self.assertIsNot(source[0], result[0])

    def test_none_means_no_request_params(self) -> None:
        self.assertIsNone(normalize_params(None, max_rows=10))

    def test_empty_or_non_object_rows_are_rejected(self) -> None:
        for value in ([], ["bad"], "bad", 1):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ApiError, "INVALID_PARAMS"):
                    normalize_params(value, max_rows=10)

    def test_row_limit_is_enforced(self) -> None:
        with self.assertRaisesRegex(ApiError, "INVALID_PARAMS"):
            normalize_params([{}, {}], max_rows=1)


class PathResolverTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name)
        self.scripts = self.root / "flows"
        self.scripts.mkdir()
        self.config = ApiConfig(
            portable_root=self.root,
            config_path=self.root / "config" / "rpa_api.json",
            host="127.0.0.1",
            port=8000,
            default_script_root=self.root / "flows",
            allowed_script_roots=(self.root / "flows",),
            engine_executable=self.root / "app" / "RpaEngine.exe",
            data_dir=self.root / "var" / "rpa_api",
            cancel_grace_seconds=0.2,
            shutdown_grace_seconds=2.0,
            job_timeout_seconds=5.0,
            max_queue_size=20,
            max_params_rows=20,
            job_retention_days=15,
            log_retention_days=15,
        )

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_bare_session_id_resolves_under_default_root(self) -> None:
        script = write_script(
            self.scripts / "20260717_100005" / "run.py",
            "def run():\n    return None\n",
        )

        contract = resolve_script("20260717_100005", self.config)

        self.assertEqual(script.resolve(), contract.path)
        self.assertTrue(contract.has_run)
        self.assertFalse(contract.has_run_once)

    def test_relative_directory_absolute_directory_and_file_are_supported(self) -> None:
        script = write_script(
            self.scripts / "job" / "run.py",
            "def run():\n    return None\n",
        )
        forms = [
            "flows/job",
            str(script.parent.resolve()),
            str(script.resolve()),
        ]

        for value in forms:
            with self.subTest(value=value):
                self.assertEqual(script.resolve(), resolve_script(value, self.config).path)

    def test_parameterized_package_requires_request_params(self) -> None:
        script = write_script(
            self.scripts / "job" / "run.py",
            "def run_once(value=None):\n    return value\n",
        )
        script.with_name("params.json").write_text("[{}]", encoding="utf-8")
        contract = resolve_script(str(script.parent), self.config)

        with self.assertRaisesRegex(ApiError, "PARAMS_REQUIRED"):
            validate_script_request(contract, None)

    def test_params_are_accepted_without_params_file_when_run_once_exists(self) -> None:
        script = write_script(
            self.scripts / "job" / "run.py",
            "def run_once(value=None):\n    return value\n",
        )
        contract = resolve_script(str(script), self.config)

        validate_script_request(contract, [{"value": 1}])

    def test_params_are_rejected_when_run_once_is_missing(self) -> None:
        script = write_script(
            self.scripts / "plain" / "run.py",
            "def run():\n    return None\n",
        )
        contract = resolve_script(str(script), self.config)

        with self.assertRaisesRegex(ApiError, "PARAMS_NOT_SUPPORTED"):
            validate_script_request(contract, [{"value": 1}])

    def test_no_params_requires_run_entrypoint(self) -> None:
        script = write_script(self.scripts / "plain" / "run.py", "VALUE = 1\n")
        contract = resolve_script(str(script), self.config)

        with self.assertRaisesRegex(ApiError, "SCRIPT_ENTRYPOINT_MISSING"):
            validate_script_request(contract, None)

    def test_outside_allowed_root_is_rejected(self) -> None:
        script = write_script(
            self.root / "outside" / "run.py",
            "def run():\n    return None\n",
        )

        with self.assertRaisesRegex(ApiError, "SCRIPT_OUTSIDE_ALLOWED_ROOTS"):
            resolve_script(str(script), self.config)

    def test_non_python_and_missing_scripts_are_rejected(self) -> None:
        text_file = self.scripts / "plain" / "run.txt"
        text_file.parent.mkdir(parents=True)
        text_file.write_text("text", encoding="utf-8")

        with self.assertRaisesRegex(ApiError, "SCRIPT_NOT_FOUND"):
            resolve_script("missing", self.config)
        with self.assertRaisesRegex(ApiError, "SCRIPT_NOT_PYTHON"):
            resolve_script(str(text_file), self.config)

    def test_invalid_python_is_rejected_without_execution(self) -> None:
        script = write_script(self.scripts / "bad" / "run.py", "def broken(:\n")

        with self.assertRaisesRegex(ApiError, "SCRIPT_INVALID"):
            resolve_script(str(script), self.config)


if __name__ == "__main__":
    unittest.main()
