from __future__ import annotations

import importlib
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

from rpa_api.config import ApiConfig, PORTABLE_ROOT


class StartupTests(unittest.TestCase):
    def test_committed_config_loads_with_safe_defaults(self) -> None:
        config_path = PORTABLE_ROOT / "config" / "rpa_api.json"

        config = ApiConfig.load(config_path)

        self.assertEqual("0.0.0.0", config.host)
        self.assertEqual(8000, config.port)
        self.assertGreaterEqual(len(config.allowed_script_roots), 1)
        self.assertTrue(
            any(
                config.default_script_root.is_relative_to(root)
                for root in config.allowed_script_roots
            )
        )
        self.assertTrue(
            all(
                not config.data_dir.is_relative_to(root)
                for root in config.allowed_script_roots
            )
        )
        self.assertFalse(config.engine_executable.exists())
        self.assertEqual(15.0, config.shutdown_grace_seconds)
        self.assertEqual(15, config.job_retention_days)
        self.assertEqual(15, config.log_retention_days)

    def test_importing_main_module_does_not_start_server(self) -> None:
        with patch("uvicorn.run") as run:
            module = importlib.import_module("rpa_api.__main__")

        run.assert_not_called()
        self.assertTrue(callable(module.main))

    def test_serve_uses_controllable_uvicorn_server_and_instance_monitor(self) -> None:
        module = importlib.import_module("rpa_api.__main__")
        config_path = PORTABLE_ROOT / "config" / "rpa_api.json"
        server = MagicMock()
        server.should_exit = False
        controller = MagicMock()
        monitor = MagicMock()

        with (
            patch.object(module, "InstanceController", return_value=controller),
            patch.object(module.uvicorn, "Config") as server_config,
            patch.object(module.uvicorn, "Server", return_value=server),
            patch.object(module, "ShutdownMonitor", return_value=monitor),
        ):
            result = module.serve(config_path)

        self.assertEqual(0, result)
        controller.acquire.assert_called_once_with()
        server_config.assert_called_once()
        self.assertEqual("0.0.0.0", server_config.call_args.kwargs["host"])
        self.assertEqual(8000, server_config.call_args.kwargs["port"])
        self.assertIsNone(server_config.call_args.kwargs["log_config"])
        server.run.assert_called_once_with()
        monitor.start.assert_called_once_with()
        monitor.stop.assert_called_once_with(timeout=2)
        controller.release.assert_called_once_with()

    def test_monitor_stop_callback_sets_server_should_exit(self) -> None:
        module = importlib.import_module("rpa_api.__main__")
        config_path = PORTABLE_ROOT / "config" / "rpa_api.json"
        server = MagicMock()
        server.should_exit = False
        captured: dict[str, object] = {}

        def make_monitor(_controller, *, on_stop):
            captured["on_stop"] = on_stop
            monitor = MagicMock()
            monitor.start.side_effect = on_stop
            return monitor

        with (
            patch.object(module, "InstanceController"),
            patch.object(module.uvicorn, "Config"),
            patch.object(module.uvicorn, "Server", return_value=server),
            patch.object(module, "ShutdownMonitor", side_effect=make_monitor),
        ):
            module.serve(config_path)

        self.assertTrue(server.should_exit)
        self.assertTrue(callable(captured["on_stop"]))

    def test_cmd_wrappers_use_script_relative_executable_and_config(self) -> None:
        for name, command in (
            ("start-api.cmd", "start"),
            ("stop-api.cmd", "stop"),
            ("status-api.cmd", "status"),
        ):
            text = (PORTABLE_ROOT / name).read_text(encoding="utf-8")
            self.assertIn('"%~dp0app\\RpaApi.exe"', text)
            self.assertIn(command, text)
            self.assertIn('"%~dp0config\\rpa_api.json"', text)

    def test_cli_status_returns_nonzero_when_service_is_not_running(self) -> None:
        module = importlib.import_module("rpa_api.__main__")
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config = replace(
                ApiConfig.load(PORTABLE_ROOT / "config" / "rpa_api.json"),
                data_dir=root / "var",
            )
            with patch.object(module.ApiConfig, "load", return_value=config):
                result = module.cli(["status", "--config", str(root / "config.json")])

        self.assertEqual(1, result)

    def test_requirements_and_gitignore_include_service_runtime(self) -> None:
        requirements = (PORTABLE_ROOT / "requirements.txt").read_text(encoding="utf-8")
        gitignore = (PORTABLE_ROOT / ".gitignore").read_text(encoding="utf-8")

        self.assertIn("fastapi==0.139.0", requirements)
        self.assertIn("uvicorn==0.51.0", requirements)
        self.assertIn("psutil==7.2.2", requirements)
        self.assertIn("python-multipart==0.0.32", requirements)
        self.assertIn("var/", gitignore.splitlines())


if __name__ == "__main__":
    unittest.main()
