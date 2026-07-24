"""点解析：屏幕点 (x, y) → Target（窗口 + 有序定位候选）。纯 Win32，无 UIA/COM。

之前用 uiautomation.ControlFromPoint 解析控件，在 Wind/Choice 这类自绘客户端上
极不稳定（COM 调用卡顿、遮罩劫持、随机挂起），且大多拿不到有意义的控件语义。
现在只用 WindowFromPoint 拿顶层窗口信息（快、稳、微秒级），定位锚点交给：
  ocr（录制后 OCR 富化补充）→ image（点击点周边模板）→ relative_coord → raw_coord。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from rpa.model import ControlInfo, Locator, Target
from rpa.model import WindowRef
from rpa.recorder import winutil


@dataclass
class ClickTarget:
    target: Target
    bbox: Optional[tuple]          # 兼容字段：Win32 路径下无控件 bbox，恒为 None
    label: str                     # 控制台一行反馈
    hint: Optional[str] = None     # 恒为 "no_uia"
    control_ref: Any = None        # 兼容字段：无活控件引用


def window_ref_from_hwnd(hwnd: int) -> WindowRef:
    """HWND → WindowRef（标题/类名/进程/矩形/DPI），全部 try 兜底不抛。"""
    if not hwnd:
        return WindowRef()
    title = winutil.window_title(hwnd)
    cls = winutil.window_class(hwnd)
    rect = winutil.window_rect(hwnd)
    pid = winutil.window_pid(hwnd)
    exe = winutil.exe_for_pid(pid) if pid else None
    # 用**显示器**有效 DPI（真实 OS 缩放）而非窗口 DPI——Wind 这类 DPI-unaware
    # 应用 GetDpiForWindow 恒返回 96，跨缩放回放就无从适配。见 monitor_dpi_for_window
    dpi = winutil.monitor_dpi_for_window(hwnd)
    return WindowRef(title=title, class_name=cls, process=exe, rect=list(rect), dpi=dpi)


class PointResolver:
    """屏幕点 → 顶层窗口 + 相对/绝对坐标锚点。image/ocr 锚点由 Worker/富化阶段补。"""

    def resolve_click(self, x: int, y: int, hwnd: Optional[int] = None) -> ClickTarget:
        # hwnd=点击瞬间钩子回调抓到的顶层窗口（listener 传入）：此刻弹层尚未盖上，
        # 比消费时 WindowFromPoint 准。缺省（旧调用/失败）退回消费时解析。
        hwnd = hwnd or winutil.window_from_point(x, y) or winutil.foreground_window()
        window = window_ref_from_hwnd(hwnd)

        wl, wt, wr, wb = window.rect or (0, 0, 1, 1)
        ww, wh = max(1, wr - wl), max(1, wb - wt)
        rx, ry = round((x - wl) / ww, 4), round((y - wt) / wh, 4)

        # 命中点最内层有句柄控件的类名：仅作录制信息参考，不参与回放定位
        child_cls = winutil.child_window_class_from_point(x, y)
        control = ControlInfo(class_name=child_cls) if child_cls else None

        locators = [
            # ocr 锚点：录制结束后由 enrich 阶段插到最前（若点击处有文字）
            Locator(kind="image", scales=[0.9, 1.0, 1.1], threshold=0.87),
            Locator(kind="relative_coord", rx=rx, ry=ry, dpi=window.dpi),
        ]
        target = Target(window=window, control=control, locators=locators,
                        raw_coord=[int(x), int(y)], confidence="medium")
        label = f"({x},{y}) @ '{window.title or window.class_name or '?'}'"
        return ClickTarget(target=target, bbox=None, label=label, hint="no_uia")

    def resolve_foreground(self) -> WindowRef:
        """当前前台窗口（打字开始瞬间记录输入所在窗口，供回放焦点校验）。"""
        return window_ref_from_hwnd(winutil.foreground_window())
