"""录制原始事件（stdlib only）。

钩子回调里只构造它并入队，绝不在回调里做控件解析/截图等慢操作。
时间戳用 time.perf_counter()（单调时钟，不受系统时间调整影响）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class RawEvent:
    kind: str                      # mouse_press|mouse_release|mouse_scroll|key_press|key_release
    t: float                       # perf_counter 时间戳（秒）
    x: Optional[int] = None
    y: Optional[int] = None
    button: Optional[str] = None   # left|right|middle
    dx: Optional[int] = None
    dy: Optional[int] = None
    key: Optional[str] = None      # 可读按键名
    hwnd: Optional[int] = None     # 点击**瞬间**光标下的顶层窗口句柄（钩子回调里
                                   # 抓，此刻点击还没被应用处理，弹层/菜单尚未盖上；
                                   # worker 消费时才 WindowFromPoint 会抓到后弹的浮层）

    def describe(self) -> str:
        if self.kind in ("mouse_press", "mouse_release"):
            return f"{self.kind:<14} ({self.x},{self.y}) {self.button}"
        if self.kind == "mouse_scroll":
            return f"{self.kind:<14} ({self.x},{self.y}) delta=({self.dx},{self.dy})"
        return f"{self.kind:<14} {self.key}"
