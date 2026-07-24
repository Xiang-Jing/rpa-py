from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from rpa.engine_config import EngineConfig, EngineConfigError
from rpa.portable import (
    detect_portable_root,
    materialize_config,
    resolve_portable_path,
)


class PortableRootTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name).resolve()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def test_frozen_root_is_parent_of_app_directory(self):
        executable = self.root / "RpaPortable" / "app" / "RpaEngine.exe"
        self.assertEqual(
            self.root / "RpaPortable",
            detect_portable_root(frozen=True, executable=executable),
        )

    def test_source_root_is_parent_of_rpa_package(self):
        source = self.root / "repo" / "rpa" / "portable.py"
        self.assertEqual(
            self.root / "repo",
            detect_portable_root(frozen=False, source_file=source),
        )

    def test_missing_config_is_copied_from_example_without_overwriting_existing(self):
        example = self.root / "config" / "rpa_engine.example.json"
        config = self.root / "config" / "rpa_engine.json"
        example.parent.mkdir(parents=True)
        example.write_text('{"generated_dir":"generated"}', encoding="utf-8")
        materialize_config(config, example)
        self.assertEqual(example.read_bytes(), config.read_bytes())
        config.write_text('{"generated_dir":"custom"}', encoding="utf-8")
        materialize_config(config, example)
        self.assertIn("custom", config.read_text(encoding="utf-8"))

    def test_missing_config_and_example_raise_a_stable_error(self) -> None:
        config = self.root / "config" / "rpa_engine.json"
        example = self.root / "config" / "rpa_engine.example.json"

        with self.assertRaisesRegex(
            FileNotFoundError, "配置文件和示例配置均不存在"
        ):
            materialize_config(config, example)

    def test_resolve_portable_path_rejects_an_empty_value(self) -> None:
        with self.assertRaisesRegex(ValueError, "generated_dir"):
            resolve_portable_path("  ", self.root, "generated_dir")


class EngineConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.root = Path(self._temp.name).resolve()

    def tearDown(self) -> None:
        self._temp.cleanup()

    def _write_config(self, values: dict[str, object]) -> Path:
        path = self.root / "config" / "rpa_engine.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(values), encoding="utf-8")
        return path

    def test_load_resolves_relative_paths_from_portable_root_without_creating_them(self):
        path = self._write_config(
            {
                "generated_dir": "generated",
                "published_flows_dir": "flows",
                "log_dir": "var/rpa_engine/logs",
                "log_retention_days": 15,
            }
        )

        config = EngineConfig.load(path, portable_root=self.root)

        self.assertEqual(self.root.resolve(), config.portable_root)
        self.assertEqual((self.root / "generated").resolve(), config.generated_dir)
        self.assertEqual((self.root / "flows").resolve(), config.published_flows_dir)
        self.assertEqual((self.root / "var/rpa_engine/logs").resolve(), config.log_dir)
        self.assertEqual(15, config.log_retention_days)
        self.assertEqual("wind", config.ocr.backend)
        self.assertEqual(15.0, config.ocr.timeout_seconds)
        self.assertEqual("http://10.200.131.42/OCR/V2", config.ocr.wind.url)
        self.assertEqual("Wind.QC.AI.Interface", config.ocr.wind.app_id)
        self.assertEqual("0000", config.ocr.wind.biz_id)
        self.assertEqual("Wind.QC.AI.Interface", config.ocr.wind.app_link)
        self.assertEqual("", config.ocr.baidu.api_key)
        self.assertEqual("", config.ocr.baidu.secret_key)
        self.assertFalse(config.generated_dir.exists())
        self.assertFalse(config.published_flows_dir.exists())
        self.assertFalse(config.log_dir.exists())

    def test_loads_explicit_baidu_ocr_configuration(self) -> None:
        path = self._write_config(
            {
                "generated_dir": "generated",
                "published_flows_dir": "flows",
                "log_dir": "var/rpa_engine/logs",
                "log_retention_days": 15,
                "ocr": {
                    "backend": "baidu",
                    "timeout_seconds": 8.5,
                    "wind": {
                        "url": "http://wind.test/OCR/V2",
                        "app_id": "app",
                        "biz_id": "biz",
                        "app_link": "link",
                    },
                    "baidu": {
                        "api_key": "test-ak",
                        "secret_key": "test-sk",
                    },
                },
            }
        )

        config = EngineConfig.load(path, portable_root=self.root)

        self.assertEqual("baidu", config.ocr.backend)
        self.assertEqual(8.5, config.ocr.timeout_seconds)
        self.assertEqual("test-ak", config.ocr.baidu.api_key)
        self.assertEqual("test-sk", config.ocr.baidu.secret_key)
        self.assertEqual("http://wind.test/OCR/V2", config.ocr.wind.url)

    def test_baidu_backend_requires_effective_credentials(self) -> None:
        for baidu in (
            {},
            {"api_key": "ak", "secret_key": ""},
            {"api_key": "", "secret_key": "sk"},
        ):
            with self.subTest(baidu=baidu):
                path = self._write_config(
                    {
                        "ocr": {
                            "backend": "baidu",
                            "baidu": baidu,
                        }
                    }
                )
                with patch.dict("os.environ", {}, clear=True):
                    with self.assertRaisesRegex(
                        EngineConfigError,
                        "百度 OCR.*api_key.*secret_key",
                    ):
                        EngineConfig.load(path, portable_root=self.root)

    def test_ocr_environment_variables_override_json_before_validation(
        self,
    ) -> None:
        path = self._write_config(
            {
                "ocr": {
                    "backend": "wind",
                    "timeout_seconds": 15,
                    "wind": {"url": "http://json.test/OCR/V2"},
                    "baidu": {"api_key": "", "secret_key": ""},
                }
            }
        )
        with patch.dict(
            "os.environ",
            {
                "RPA_OCR_BACKEND": "baidu",
                "RPA_OCR_TIMEOUT": "9.5",
                "RPA_OCR_URL": "http://env.test/OCR/V2",
                "RPA_BAIDU_OCR_API_KEY": "env-ak",
                "RPA_BAIDU_OCR_SECRET_KEY": "env-sk",
            },
            clear=False,
        ):
            config = EngineConfig.load(path, portable_root=self.root)

        self.assertEqual("baidu", config.ocr.backend)
        self.assertEqual(9.5, config.ocr.timeout_seconds)
        self.assertEqual("http://env.test/OCR/V2", config.ocr.wind.url)
        self.assertEqual("env-ak", config.ocr.baidu.api_key)
        self.assertEqual("env-sk", config.ocr.baidu.secret_key)

    def test_invalid_ocr_backend_timeout_and_shape_are_rejected(self) -> None:
        values = [
            {"ocr": []},
            {"ocr": {"backend": "other"}},
            {"ocr": {"timeout_seconds": 0}},
            {"ocr": {"timeout_seconds": True}},
            {"ocr": {"timeout_seconds": float("nan")}},
            {"ocr": {"wind": []}},
            {"ocr": {"baidu": []}},
        ]
        for value in values:
            with self.subTest(value=value):
                path = self._write_config(value)
                with self.assertRaises(EngineConfigError):
                    EngineConfig.load(path, portable_root=self.root)

    def test_load_accepts_absolute_paths(self) -> None:
        generated = (self.root / "absolute-generated").resolve()
        flows = (self.root / "absolute-flows").resolve()
        logs = (self.root / "absolute-logs").resolve()
        path = self._write_config(
            {
                "generated_dir": str(generated),
                "published_flows_dir": str(flows),
                "log_dir": str(logs),
                "log_retention_days": 30,
            }
        )

        config = EngineConfig.load(path, portable_root=self.root / "unused-root")

        self.assertEqual(generated, config.generated_dir)
        self.assertEqual(flows, config.published_flows_dir)
        self.assertEqual(logs, config.log_dir)


if __name__ == "__main__":
    unittest.main()
