"""Windows 系统工具（纯 ctypes，无三方依赖）：DPI 感知、窗口/进程信息。"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Optional

_user32 = ctypes.windll.user32
_kernel32 = ctypes.windll.kernel32


def set_dpi_awareness() -> None:
    """进程级 Per-Monitor DPI 感知。必须在任何窗口/截图操作前尽早调用一次，
    保证坐标与截图都用物理像素、跨缩放一致。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass


def dpi_for_window(hwnd: int) -> int:
    try:
        dpi = int(_user32.GetDpiForWindow(hwnd))
        return dpi or 96
    except Exception:
        return 96


_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0


def monitor_dpi_for_window(hwnd: int) -> int:
    """窗口所在显示器的**有效 DPI**（真实 OS 缩放：144=150%，120=125%）。

    与 dpi_for_window(GetDpiForWindow) 的区别是根本性的：后者返回窗口**按自身
    DPI 感知级别渲染**的 DPI——DPI-unaware 的老应用（Wind 等 Delphi 终端）
    "以为"自己在 96 渲染、系统再整体拉伸其画面，故 GetDpiForWindow 对它**恒返回
    96**，OS 调到 150% 也是 96。本函数取**显示器**的有效缩放，与目标应用感知级别
    无关（前提：本进程 per-monitor 感知，录制/回放端都已设）。拿不到时退回窗口 DPI。"""
    try:
        hmon = _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST)
        if hmon:
            dpix, dpiy = wintypes.UINT(), wintypes.UINT()
            hr = ctypes.windll.shcore.GetDpiForMonitor(
                hmon, _MDT_EFFECTIVE_DPI, ctypes.byref(dpix), ctypes.byref(dpiy))
            if hr == 0 and dpix.value:
                return int(dpix.value)
    except Exception:
        pass
    return dpi_for_window(hwnd)


def exe_for_pid(pid: int) -> Optional[str]:
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    h = _kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
    if not h:
        return None
    try:
        buf = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(buf))
        if _kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return None
    finally:
        _kernel32.CloseHandle(h)


def foreground_window() -> int:
    return _user32.GetForegroundWindow()


class _POINT(ctypes.Structure):
    _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]


_GA_ROOT = 2


def window_from_point(x: int, y: int) -> int:
    """屏幕点 → 顶层窗口 HWND（WindowFromPoint 再上溯到 GA_ROOT）。纯 Win32，无 COM。"""
    hwnd = _user32.WindowFromPoint(_POINT(int(x), int(y)))
    if not hwnd:
        return 0
    root = _user32.GetAncestor(hwnd, _GA_ROOT)
    return root or hwnd


def child_window_class_from_point(x: int, y: int) -> Optional[str]:
    """屏幕点命中的最内层**有窗口句柄**的控件类名（自绘控件拿不到更细的，返回宿主类名）。"""
    hwnd = _user32.WindowFromPoint(_POINT(int(x), int(y)))
    return window_class(hwnd) if hwnd else None


def window_class(hwnd: int) -> Optional[str]:
    buf = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buf, 256)
    return buf.value or None


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


def focused_control_hwnd() -> int:
    """当前键盘焦点控件的 HWND（GetGUIThreadInfo，跨进程可用，无需附加线程）。"""
    gti = _GUITHREADINFO()
    gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
    if not _user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
        return 0
    return gti.hwndFocus or gti.hwndActive or 0


_WM_GETTEXT = 0x000D
_WM_GETTEXTLENGTH = 0x000E
_SMTO_ABORTIFHUNG = 0x0002


def focused_control_text(timeout_ms: int = 200) -> Optional[str]:
    """读焦点控件文本（WM_GETTEXT + SendMessageTimeout 防挂）。

    Delphi VCL（Wind 的 TEdit/TRzButtonEdit 等）是真窗口控件，WM_GETTEXT 能拿到
    IME 上屏后的最终文本 —— 这是去掉 UIA 后输入框终值的主要来源；
    CEF/自绘控件读不到（返回 None），调用方退回按键流重建。
    """
    hwnd = focused_control_hwnd()
    if not hwnd:
        return None
    try:
        result = ctypes.c_size_t()
        if not _user32.SendMessageTimeoutW(hwnd, _WM_GETTEXTLENGTH, 0, 0,
                                           _SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)):
            return None
        n = int(result.value)
        if n <= 0 or n > 4096:
            return None
        buf = ctypes.create_unicode_buffer(n + 1)
        if not _user32.SendMessageTimeoutW(hwnd, _WM_GETTEXT, n + 1, ctypes.addressof(buf),
                                           _SMTO_ABORTIFHUNG, timeout_ms, ctypes.byref(result)):
            return None
        return buf.value or None
    except Exception:
        return None


def window_rect(hwnd: int) -> tuple[int, int, int, int]:
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    return r.left, r.top, r.right, r.bottom


def window_title(hwnd: int) -> Optional[str]:
    n = _user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    _user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value or None


def window_pid(hwnd: int) -> int:
    pid = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def primary_screen_size() -> tuple[int, int]:
    return int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1))


def double_click_metrics() -> tuple[int, int]:
    """系统双击判定参数 → (最大间隔毫秒, 最大位移像素)。
    与 OS 判定一致：OS 认为是双击的，录制也合并成 double_click。"""
    try:
        ms = int(_user32.GetDoubleClickTime()) or 500
    except Exception:
        ms = 500
    try:
        px = max(int(_user32.GetSystemMetrics(36)), int(_user32.GetSystemMetrics(37)), 4)
    except Exception:
        px = 4
    return ms, px
