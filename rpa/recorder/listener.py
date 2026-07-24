"""全局输入监听（pynput）。鼠标点击/滚动 + 键盘按键。

注意：
- 回调里只构造 RawEvent + 入队（on_event）+ 喂热键，保持快、不阻塞 OS 钩子。
- 不抑制事件（suppress=False，默认）：录制时操作仍要正常传递给目标程序。
- 监听全局普通程序无需管理员权限。
"""
from __future__ import annotations

import time
from typing import Callable

from pynput import keyboard, mouse

from rpa.recorder.events import RawEvent
from rpa.recorder.hotkey import HotkeyMatcher
from rpa.recorder import winutil


def _key_str(key) -> str:
    if isinstance(key, keyboard.Key):
        return key.name
    char = getattr(key, "char", None)
    if char and char.isprintable() and ord(char) >= 32:
        return char
    vk = getattr(key, "vk", None)        # 按住 Ctrl 时 char 常为控制字符，回退到 vk
    return f"vk{vk}" if vk is not None else "unknown"


class InputRecorder:
    """启动/停止全局监听；每个事件回调到 on_event；命中热键回调 on_stop。"""

    def __init__(
        self,
        on_event: Callable[[RawEvent], None],
        on_stop: Callable[[], None],
        stop_combo=("ctrl", "alt", "k"),
    ):
        self._on_event = on_event
        self._user_on_stop = on_stop
        self._stopped = False
        self._hotkey = HotkeyMatcher(self._on_hotkey, stop_combo)
        self._mouse = mouse.Listener(on_click=self._on_click, on_scroll=self._on_scroll)
        self._kbd = keyboard.Listener(on_press=self._on_press, on_release=self._on_release)

    def _on_hotkey(self) -> None:
        self._stopped = True       # 触发后不再录后续事件（含热键自身的 K）
        self._user_on_stop()

    def start(self) -> None:
        self._mouse.start()
        self._kbd.start()

    def stop(self) -> None:
        self._mouse.stop()
        self._kbd.stop()

    # —— pynput 回调（务必短小；**绝不能抛异常**——回调异常会让 pynput 静默
    #     停掉监听器线程，录制"看似继续"实则从此丢事件，收尾才发现残缺）——
    def _emit(self, ev: RawEvent) -> None:
        try:
            self._on_event(ev)
        except Exception as e:
            print(f"  ! 录制事件入队失败（忽略该事件，继续监听）：{e!r}")

    def _on_click(self, x, y, button, pressed):
        if self._stopped:
            return
        # 在钩子回调里、点击**尚未被应用处理**时抓光标下的顶层窗口句柄——此刻
        # 弹层/菜单还没盖上来。WindowFromPoint+GetAncestor 是微秒级 Win32 调用，
        # 不会拖慢钩子；失败返回 0，worker 退回消费时解析（旧行为）。
        hwnd = 0
        if pressed:
            try:
                hwnd = winutil.window_from_point(int(x), int(y))
            except Exception:
                hwnd = 0
        self._emit(RawEvent(
            "mouse_press" if pressed else "mouse_release",
            time.perf_counter(), x=x, y=y, button=button.name, hwnd=hwnd or None,
        ))

    def _on_scroll(self, x, y, dx, dy):
        if self._stopped:
            return
        self._emit(RawEvent("mouse_scroll", time.perf_counter(), x=x, y=y, dx=dx, dy=dy))

    def _on_press(self, key):
        try:
            self._hotkey.press(key)
        except Exception as e:
            print(f"  ! 停止热键判定异常（忽略）：{e!r}")
        if self._stopped:
            return
        self._emit(RawEvent("key_press", time.perf_counter(), key=_key_str(key)))

    def _on_release(self, key):
        try:
            self._hotkey.release(key)
        except Exception as e:
            print(f"  ! 停止热键判定异常（忽略）：{e!r}")
        if self._stopped:
            return
        self._emit(RawEvent("key_release", time.perf_counter(), key=_key_str(key)))
