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
ENGINE_DATAS, ENGINE_BINARIES, ENGINE_HIDDEN_IMPORTS = collect_packages(
    ENGINE_PACKAGES
)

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
engine_pyz = PYZ(engine_analysis.pure)
engine_exe = EXE(
    engine_pyz,
    engine_analysis.scripts,
    [],
    exclude_binaries=True,
    name="RpaEngine",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
bundle = COLLECT(
    engine_exe,
    engine_analysis.binaries,
    engine_analysis.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="app",
)
