from __future__ import annotations

import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class VersionTests(unittest.TestCase):
    def test_version_file_is_parsed_and_exposed_by_rpa_package(self) -> None:
        from rpa import __version__
        from rpa.version import read_version

        build = read_version(ROOT)

        self.assertEqual("1.0.1", build.version)
        self.assertEqual(build.version, __version__)
        self.assertEqual("development", build.build_date)
        self.assertEqual("source", build.platform)

    def test_missing_or_empty_version_is_rejected(self) -> None:
        from rpa.version import read_version

        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with self.assertRaisesRegex(ValueError, "(?i)version"):
                read_version(root)
            (root / "VERSION").write_text(
                "version=\nbuild_date=development\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "(?i)version"):
                read_version(root)


class PackagingContractTests(unittest.TestCase):
    def test_packaging_guide_has_all_required_sections(self) -> None:
        text = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
        sections = (
            "1. 构建机要求",
            "2. 使用现有 .venv 构建",
            "3. Engine 与 Full 构建命令",
            "4. 发布包目录说明",
            "5. 无 Python 目标机首次部署",
            "6. RpaEngine 录制、生成和人工回放",
            "7. generated 测试与 flows 人工发布",
            "8. RpaApi 启动、状态与停止",
            "9. API 请求示例",
            "10. 任务目录、日志与 15 天保留",
            "11. 手工升级、数据库备份与回退",
            "12. 干净 Windows x64 验收清单",
            "13. 杀毒软件、DLL、OCR、端口与路径排障",
        )
        for section in sections:
            self.assertIn(f"## {section}\n", text)
        self.assertIn("交互式桌面会话", text)
        self.assertIn("不会配置 Windows 登录", text)

    def test_readme_links_portable_build_and_runtime_quick_starts(self) -> None:
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        for fragment in (
            ".\\build.ps1 -Target Engine",
            ".\\build.ps1 -Target Full",
            "docs/PACKAGING.md",
            "RpaEngine.exe",
            "start-api.cmd",
            "status-api.cmd",
            "stop-api.cmd",
            "generated",
            "flows",
        ):
            self.assertIn(fragment, text)

    def test_full_spec_defines_both_executables_in_one_collect(self) -> None:
        text = (ROOT / "packaging" / "rpa_full.spec").read_text(encoding="utf-8")
        self.assertIn('name="RpaEngine"', text)
        self.assertIn('name="RpaApi"', text)
        self.assertEqual(1, text.count("COLLECT("))
        self.assertIn("MERGE(", text)
        self.assertNotIn("onefile", text.lower())
        self.assertIn("PROJECT_ROOT = Path(SPECPATH).resolve().parent\n", text)

    def test_engine_spec_is_windowed_and_excludes_api_dependencies(self) -> None:
        text = (ROOT / "packaging" / "rpa_engine.spec").read_text(
            encoding="utf-8"
        )
        self.assertIn('name="RpaEngine"', text)
        self.assertIn("console=False", text)
        self.assertIn('excludes=["fastapi", "uvicorn", "starlette", "rpa_api"]', text)
        self.assertEqual(1, text.count("COLLECT("))
        self.assertIn("PROJECT_ROOT = Path(SPECPATH).resolve().parent\n", text)

    def test_build_targets_and_release_names_are_stable(self) -> None:
        text = (ROOT / "build.ps1").read_text(encoding="utf-8")
        self.assertIn('ValidateSet("Engine", "Full")', text)
        self.assertIn("RpaPortable-$Target-$version-win-x64.zip", text)
        self.assertIn("InstallBuildRequirements", text)
        self.assertIn("New-ZipWithRetry", text)
        self.assertIn("CreateEntry", text)

    def test_full_build_creates_static_directory_and_documents_file_api(self) -> None:
        build = (ROOT / "build.ps1").read_text(encoding="utf-8")
        self.assertIn(
            'if ($Target -eq "Full") {\n'
            '    New-Item -ItemType Directory -Path '
            '(Join-Path $stageRoot "static")',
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

    def test_build_requirements_and_runtime_artifact_ignores_exist(self) -> None:
        requirements = (ROOT / "requirements-build.txt").read_text(encoding="utf-8")
        self.assertIn("-r requirements.txt", requirements)
        self.assertIn("pyinstaller==6.21.0", requirements.lower())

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
        ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        for item in ("/build/", "/dist/", "/release/"):
            self.assertIn(item, ignored)

    def test_configurable_ocr_providers_are_documented(self) -> None:
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        guide = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
        for text in (readme, guide):
            for fragment in (
                '"backend": "wind"',
                '"backend": "baidu"',
                '"api_key": ""',
                '"secret_key": ""',
                "RPA_BAIDU_OCR_API_KEY",
                "RPA_BAIDU_OCR_SECRET_KEY",
                "10 天",
                "110",
                "111",
                "修改后重启",
                "不会自动回退",
            ):
                self.assertIn(fragment, text)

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

    def test_verifier_covers_engine_and_full_lifecycle(self) -> None:
        text = (ROOT / "packaging" / "verify_package.ps1").read_text(
            encoding="utf-8"
        )
        self.assertIn("RpaEngine.exe", text)
        self.assertIn("run-job", text)
        self.assertIn("RpaApi.exe", text)
        for command in ("start", "status", "stop"):
            self.assertIn(f'"{command}"', text)
        self.assertIn("/health", text)
        self.assertIn("/api/v1/replays", text)
        self.assertIn("PACKAGE_SMOKE_OK", text)
        self.assertIn("UNICODE_PIPE_OK", text)
        self.assertIn("\\u6bcf\\u80a1", text)
        self.assertIn("docs\\PACKAGING.md", text)
        self.assertIn("UTF8Encoding", text)
        self.assertIn("Expand-ZipWithRetry", text)
        self.assertIn("System.Diagnostics.ProcessStartInfo", text)
        self.assertIn("WaitForExit", text)

    def test_new_packaging_text_files_are_utf8_without_bom(self) -> None:
        paths = [
            ROOT / "VERSION",
            ROOT / "requirements-build.txt",
            ROOT / "build.ps1",
            ROOT / "docs" / "PACKAGING.md",
            ROOT / "packaging" / "rpa_engine.spec",
            ROOT / "packaging" / "rpa_full.spec",
            ROOT / "packaging" / "verify_package.ps1",
        ]
        for path in paths:
            data = path.read_bytes()
            self.assertFalse(data.startswith(b"\xef\xbb\xbf"), path)
            data.decode("utf-8")

    def test_powershell_scripts_are_ascii_for_windows_powershell_compatibility(self) -> None:
        for path in (
            ROOT / "build.ps1",
            ROOT / "packaging" / "verify_package.ps1",
        ):
            data = path.read_bytes()
            self.assertTrue(all(byte < 128 for byte in data), path)


if __name__ == "__main__":
    unittest.main()
