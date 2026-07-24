"""Win32 驱动：把高层操作落到真实窗口/坐标。**无 UIA/COM**。

窗口对象就是 HWND（int）。窗口枚举/激活/矩形/焦点链全走 ctypes Win32；
截图用 mss；点击用 pyautogui；键入用 pywinauto.keyboard（纯 SendInput 实现，
与 UIA 后端无关，支持中文等 Unicode）。三方库均延迟导入，保证
`import rpa.runtime.driver` 在无这些库的环境（沙箱测试）也能成功。
"""
from __future__ import annotations

import ctypes
import re
from ctypes import wintypes
from typing import Optional

from rpa.generator.util import send_hotkey as _map_hotkey
from rpa.generator.util import send_key as _map_key
from rpa.generator.util import send_keys_literal

_user32 = ctypes.windll.user32


def _set_dpi_awareness() -> None:
    """与录制端一致的 Per-Monitor DPI 感知：保证截图像素与鼠标坐标同一物理坐标系。"""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PROCESS_PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            _user32.SetProcessDPIAware()
        except Exception:
            pass


def _enum_visible_top_windows() -> list:
    """Win32 EnumWindows 枚举可见顶层窗口 → [(hwnd, title, class_name)]。"""
    out: list = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if _user32.IsWindowVisible(hwnd):
            n = _user32.GetWindowTextLengthW(hwnd)
            tbuf = ctypes.create_unicode_buffer(n + 1)
            _user32.GetWindowTextW(hwnd, tbuf, n + 1)
            cbuf = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(hwnd, cbuf, 256)
            out.append((hwnd, tbuf.value, cbuf.value))
        return True

    _user32.EnumWindows(_cb, 0)
    return out


def _same_win_class(actual: Optional[str], expected: str) -> bool:
    """窗口类是否匹配录制窗口类。

    - 拿不到实际类名(None)时不据此否决（无法验证 ≠ 验证失败）；
    - 容忍尾部数字版本号漂移：TfrmSearchGuide2020 ≈ TfrmSearchGuide2021。
    """
    if actual is None:
        return True
    if actual == expected:
        return True
    a = re.sub(r"\d+$", "", actual)
    e = re.sub(r"\d+$", "", expected)
    return bool(a) and a == e


def _find_hwnd_by_class(win_class: str):
    """按窗口类名找 HWND：先顶层窗口，找不到再递归各顶层的子孙窗口
    （Wind 的弹窗/引导窗可能是顶层，也可能挂在主窗之下）。"""
    tops = _enum_visible_top_windows()
    for h, _t, c in tops:
        if c and _same_win_class(c, win_class):
            return h

    found: list = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def _cb(hwnd, _lparam):
        if _user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(hwnd, buf, 256)
            if buf.value and _same_win_class(buf.value, win_class):
                found.append(hwnd)
                return False                     # 找到即停
        return True

    for h, _t, _c in tops:
        _user32.EnumChildWindows(h, _cb, 0)      # 递归枚举所有子孙窗口
        if found:
            return found[0]
    return None


class _GUITHREADINFO(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.DWORD), ("flags", wintypes.DWORD),
                ("hwndActive", wintypes.HWND), ("hwndFocus", wintypes.HWND),
                ("hwndCapture", wintypes.HWND), ("hwndMenuOwner", wintypes.HWND),
                ("hwndMoveSize", wintypes.HWND), ("hwndCaret", wintypes.HWND),
                ("rcCaret", wintypes.RECT)]


def _match_windows(windows: list, title_re: Optional[str] = None,
                   class_name: Optional[str] = None) -> list:
    """按 标题正则 + 类名 匹配；宽容降级：两者都匹配 → 只标题 → 只类。返回 hwnd 列表。"""
    pat = re.compile(title_re) if title_re else None

    def t_ok(t):
        return (pat.match(t) is not None) if pat else True

    def c_ok(c):
        return (c == class_name) if class_name else True

    both = [h for h, t, c in windows if t_ok(t) and c_ok(c)]
    if both:
        return both
    if pat:
        only = [h for h, t, c in windows if t_ok(t)]
        if only:
            return only
    if class_name:
        only = [h for h, t, c in windows if c_ok(c)]
        if only:
            return only
    return []


_SW_RESTORE = 9


class Win32Driver:
    """窗口对象 = HWND。供 Bot/LocatorEngine 使用；沙箱测试用假驱动替换。"""

    def __init__(self):
        _set_dpi_awareness()                    # 必须在任何窗口/截图操作前
        self._mss = None

    def _grabber(self):
        import mss
        if self._mss is None:
            self._mss = mss.mss()
        return self._mss

    # —— 截图（供图像/OCR 定位）——
    def grab_screen(self):
        """整个虚拟桌面 → (BGR ndarray, (offset_x, offset_y))。"""
        import numpy as np
        sct = self._grabber()
        mon = sct.monitors[0]
        raw = sct.grab(mon)
        # 必须转成**连续** BGR 数组：非连续视图会让 cv2.matchTemplate 结果异常
        img = np.ascontiguousarray(
            np.frombuffer(raw.bgra, dtype=np.uint8).reshape(raw.height, raw.width, 4)[:, :, :3]
        )
        return img, (mon["left"], mon["top"])

    def grab_window_to_temp(self, window):
        """截目标窗口区域存临时 PNG → (path, (left, top))。"""
        import os
        import tempfile
        from PIL import Image
        l, t, r, b = self.window_rect(window)
        w, h = max(1, r - l), max(1, b - t)
        raw = self._grabber().grab({"left": l, "top": t, "width": w, "height": h})
        img = Image.frombytes("RGB", (raw.width, raw.height), raw.bgra, "raw", "BGRX")
        fd, path = tempfile.mkstemp(prefix="rpa_ocr_", suffix=".png")
        os.close(fd)
        img.save(path)
        return path, (l, t)

    # —— 窗口 ——
    def try_window(self, title_re=None, class_name=None, process=None):
        matches = _match_windows(_enum_visible_top_windows(), title_re, class_name)
        if not matches:
            return None
        fg = _user32.GetForegroundWindow()          # 模态框/刚弹出的对话框通常抢占前台
        return fg if fg in matches else matches[0]

    def set_focus(self, window) -> None:
        try:
            if _user32.IsIconic(window):
                _user32.ShowWindow(window, _SW_RESTORE)
            _user32.SetForegroundWindow(window)
        except Exception:
            pass

    def find_window_by_class(self, win_class):
        """按录制窗口类名找到那个窗口（顶层或挂在主窗下的弹窗/引导窗）。
        用途：① rel 坐标按它的矩形换算（rel 是相对它录的）；② OCR 截它的区域。"""
        if not win_class:
            return None
        return _find_hwnd_by_class(win_class)

    def focused_window_classes(self) -> list:
        """当前键盘焦点窗口的类名链（自身+各级父窗口）。纯 Win32，无 COM 开销。
        用途：键入前校验焦点真的落在录制窗口里，防止文字被键盘精灵截走。"""
        gti = _GUITHREADINFO()
        gti.cbSize = ctypes.sizeof(_GUITHREADINFO)
        if not _user32.GetGUIThreadInfo(0, ctypes.byref(gti)):
            return []
        h = gti.hwndFocus or gti.hwndActive
        out: list = []
        for _ in range(25):
            if not h:
                break
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetClassNameW(h, buf, 256)
            if buf.value:
                out.append(buf.value)
            h = _user32.GetParent(h)
        return out

    def window_rect(self, window):
        r = wintypes.RECT()
        _user32.GetWindowRect(window, ctypes.byref(r))
        return (r.left, r.top, r.right, r.bottom)

    def primary_screen(self) -> tuple:
        """当前主屏分辨率（物理像素）。分辨率适配的换算基准。"""
        return (int(_user32.GetSystemMetrics(0)), int(_user32.GetSystemMetrics(1)))

    def window_dpi(self, window) -> int:
        try:
            return int(_user32.GetDpiForWindow(window)) or 96
        except Exception:
            return 96

    def monitor_window_dpi(self, window) -> int:
        """窗口所在显示器的有效 DPI（真实 OS 缩放），与目标应用 DPI 感知级别无关。
        录制端用 monitor_dpi_for_window 记录的就是它；dpi_source='monitor' 的
        录制回放时用本方法取当前 DPI，两端同口径。拿不到退回窗口 DPI。"""
        try:
            hmon = _user32.MonitorFromWindow(window, 2)        # MONITOR_DEFAULTTONEAREST
            if hmon:
                dpix, dpiy = wintypes.UINT(), wintypes.UINT()
                hr = ctypes.windll.shcore.GetDpiForMonitor(
                    hmon, 0, ctypes.byref(dpix), ctypes.byref(dpiy))  # MDT_EFFECTIVE_DPI
                if hr == 0 and dpix.value:
                    return int(dpix.value)
        except Exception:
            pass
        return self.window_dpi(window)

    # —— 动作 ——
    def flash_point(self, x, y, pulses: int = 2, radius: int = 18) -> None:
        """点击点可视化：在 (x,y) 闪烁**红色十字 + 红圈**标记（人工核对回放点位）。

        实现：分层置顶小窗口（颜色键抠透黑底、WS_EX_TRANSPARENT 点击穿透、
        NOACTIVATE 不抢焦点），GDI 直画红色标记，闪两下后销毁——窗口没了标记就没了，
        不依赖底下应用重绘，无残影；负坐标副屏同样可用。窗口不进消息循环（存活仅
        ~0.4s，画面缓存在分层表面，无需 WM_PAINT）。
        """
        import time as _time
        _gdi32 = ctypes.windll.gdi32
        size = 2 * (radius + 12)                      # 十字臂比圆圈长 10px
        half = size // 2
        ex = 0x80000 | 0x20 | 0x8 | 0x80 | 0x8000000  # LAYERED|TRANSPARENT|TOPMOST|TOOLWINDOW|NOACTIVATE
        hwnd = _user32.CreateWindowExW(ex, "STATIC", None, 0x80000000,  # WS_POPUP
                                       int(x) - half, int(y) - half, size, size,
                                       None, None, None, None)
        if not hwnd:
            return
        try:
            _user32.SetLayeredWindowAttributes(hwnd, 0x000000, 0, 1)   # 黑=透明(LWA_COLORKEY)
            _user32.ShowWindow(hwnd, 4)               # SW_SHOWNOACTIVATE
            hdc = _user32.GetDC(hwnd)
            if not hdc:
                return
            try:
                bg = _gdi32.CreateSolidBrush(0x000000)
                rc = wintypes.RECT(0, 0, size, size)
                _user32.FillRect(hdc, ctypes.byref(rc), bg)
                pen = _gdi32.CreatePen(0, 3, 0x0000FF)                 # PS_SOLID 宽3 纯红(BGR)
                old_pen = _gdi32.SelectObject(hdc, pen)
                old_brush = _gdi32.SelectObject(hdc, _gdi32.GetStockObject(5))  # NULL_BRUSH
                arm = radius + 10
                _gdi32.Ellipse(hdc, half - radius, half - radius,
                               half + radius, half + radius)           # 红圈
                _gdi32.MoveToEx(hdc, half - arm, half, None)           # 横线（穿过圆心）
                _gdi32.LineTo(hdc, half + arm, half)
                _gdi32.MoveToEx(hdc, half, half - arm, None)           # 竖线
                _gdi32.LineTo(hdc, half, half + arm)
                _gdi32.SelectObject(hdc, old_pen)
                _gdi32.SelectObject(hdc, old_brush)
                _gdi32.DeleteObject(pen)
                _gdi32.DeleteObject(bg)
            finally:
                _user32.ReleaseDC(hwnd, hdc)
            for i in range(max(1, pulses)):           # 闪烁：显示→隐藏→再显示
                _time.sleep(0.14)
                if i + 1 < pulses:
                    _user32.ShowWindow(hwnd, 0)       # SW_HIDE
                    _time.sleep(0.07)
                    _user32.ShowWindow(hwnd, 4)
        finally:
            _user32.DestroyWindow(hwnd)

    def move_cursor(self, x, y) -> None:
        """只移光标不点击：定位截图前把光标从上一步点击处挪开，
        让残留的悬浮提示/hover 高亮离开目标区域（遮挡会让 OCR 漏找/错找）。"""
        _user32.SetCursorPos(int(x), int(y))

    def click_point(self, window, x, y, button="left", clicks: int = 1) -> None:
        import pyautogui
        pyautogui.FAILSAFE = False           # 我们自己算坐标；禁用"移到角落即中止"避免误崩
        vx = _user32.GetSystemMetrics(76)    # SM_X/YVIRTUALSCREEN（多屏可为负）
        vy = _user32.GetSystemMetrics(77)
        vw = _user32.GetSystemMetrics(78)
        vh = _user32.GetSystemMetrics(79)
        x = max(vx + 1, min(int(x), vx + vw - 2))   # 夹到虚拟桌面内，避开角落
        y = max(vy + 1, min(int(y), vy + vh - 2))
        # clicks=2 即双击；interval 远小于系统双击间隔，稳定触发
        pyautogui.click(x, y, button=button, clicks=int(clicks), interval=0.05)

    def type_focused(self, text) -> None:
        # pywinauto.keyboard = 纯 SendInput 键入（真实按键触发联动），与 UIA 无关
        from pywinauto.keyboard import send_keys
        send_keys(send_keys_literal(text), with_spaces=True)

    def paste_text(self, text) -> None:
        """剪贴板粘贴；剪贴板不可用时退键击。

        ⚠️ 键击兜底只许覆盖**粘贴发出之前**的失败——剪贴板是全局竞争资源，
        `OpenClipboard` 在粘贴后的**恢复阶段**偶发被占抛异常，旧实现的兜底把
        恢复也包了进去 → 同一段文字被键击再打一遍（真实事故：搜索框被输入
        '申购费率(支持历史)申购费率(支持历史)'，概率复现）。"""
        from pywinauto.keyboard import send_keys

        text = "" if text is None else str(text)
        pasted = False
        try:
            import time
            import win32clipboard
            import win32con

            def _open_clipboard(tries: int = 4) -> bool:
                for i in range(tries):          # 剪贴板锁竞争：短重试
                    try:
                        win32clipboard.OpenClipboard()
                        return True
                    except Exception:
                        time.sleep(0.02 * (i + 1))
                return False

            old_text = None
            had_text = False
            if not _open_clipboard():
                raise RuntimeError("clipboard busy")
            try:
                try:
                    old_text = win32clipboard.GetClipboardData(win32con.CF_UNICODETEXT)
                    had_text = True
                except Exception:
                    old_text = None
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(text, win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()

            send_keys("^v")
            pasted = True                       # 粘贴已发出：此后任何失败不许重打

            if had_text:
                time.sleep(0.05)
                if _open_clipboard():
                    try:
                        win32clipboard.EmptyClipboard()
                        win32clipboard.SetClipboardText(old_text or "",
                                                        win32con.CF_UNICODETEXT)
                    finally:
                        win32clipboard.CloseClipboard()
        except Exception:
            if not pasted:
                send_keys(send_keys_literal(text), with_spaces=True)
            # pasted=True：静默放弃剪贴板恢复——重打=文字翻倍

    def send_key(self, name) -> None:
        from pywinauto.keyboard import send_keys
        send_keys(_map_key(name))

    def send_hotkey(self, combo) -> None:
        from pywinauto.keyboard import send_keys
        send_keys(_map_hotkey(combo))

    def scroll(self, n, x=None, y=None) -> None:
        import pyautogui
        pyautogui.FAILSAFE = False
        if x is not None and y is not None:
            vx = _user32.GetSystemMetrics(76)
            vy = _user32.GetSystemMetrics(77)
            vw = _user32.GetSystemMetrics(78)
            vh = _user32.GetSystemMetrics(79)
            x = max(vx + 1, min(int(x), vx + vw - 2))
            y = max(vy + 1, min(int(y), vy + vh - 2))
            pyautogui.moveTo(x, y)
        pyautogui.scroll(int(n) * 100)
