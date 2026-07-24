# -*- mode: python ; coding: utf-8 -*-

from pathlib import Path

from PyInstaller.utils.hooks import collect_all


PROJECT_ROOT = Path(SPECPATH).resolve().parent


def collect_packages(packages):
    datas = []
    binaries = []
    hidden_imports = []
    for package in packages:
        package_datas, package_binaries, package_hidden = collect_all(package)
        datas += package_datas
        binaries += package_binaries
        hidden_imports += package_hidden
    return datas, binaries, hidden_imports


ENGINE_PACKAGES = [
    "rpa",
    "pynput",
    "keyboard",
    "uiautomation",
    "mss",
    "PIL",
    "pywinauto",
    "pyautogui",
    "cv2",
    "openpyxl",
    "jinja2",
    "win32com",
]
API_PACKAGES = [
    "rpa_api",
    "fastapi",
    "starlette",
    "uvicorn",
    "pydantic",
    "pydantic_core",
    "anyio",
    "httpx",
    "psutil",
]
ENGINE_DATAS, ENGINE_BINARIES, ENGINE_HIDDEN_IMPORTS = collect_packages(
    ENGINE_PACKAGES
)
API_DATAS, API_BINARIES, API_HIDDEN_IMPORTS = collect_packages(API_PACKAGES)

engine_analysis = Analysis(
    [str(PROJECT_ROOT / "rpa" / "engine_main.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=ENGINE_BINARIES,
    datas=ENGINE_DATAS,
    hiddenimports=ENGINE_HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["fastapi", "uvicorn", "starlette", "rpa_api"],
    noarchive=False,
)
api_analysis = Analysis(
    [str(PROJECT_ROOT / "rpa_api" / "__main__.py")],
    pathex=[str(PROJECT_ROOT)],
    binaries=API_BINARIES,
    datas=API_DATAS,
    hiddenimports=API_HIDDEN_IMPORTS,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
)
MERGE(
    (engine_analysis, "RpaEngine", "RpaEngine"),
    (api_analysis, "RpaApi", "RpaApi"),
)

engine_pyz = PYZ(engine_analysis.pure)
engine_exe = EXE(
    engine_pyz,
    engine_analysis.scripts,
    [],
    exclude_binaries=True,
    name="RpaEngine",
    debug=False,
    strip=False,
    upx=True,
    console=False,
)
api_pyz = PYZ(api_analysis.pure)
api_exe = EXE(
    api_pyz,
    api_analysis.scripts,
    [],
    exclude_binaries=True,
    name="RpaApi",
    debug=False,
    strip=False,
    upx=True,
    console=True,
)
bundle = COLLECT(
    engine_exe,
    api_exe,
    engine_analysis.binaries,
    engine_analysis.datas,
    api_analysis.binaries,
    api_analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="app",
)
