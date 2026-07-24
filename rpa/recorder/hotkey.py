"""全局热键识别（默认 Ctrl+Alt+K 结束录制）。

设计：不另起钩子——由键盘监听器把每个 press/release 喂进来，这里只维护
「当前按住的键集合」，集合涵盖组合键即触发。这样单钩子、**无需管理员权限**。

核心方法 feed_token() 是纯函数式（只认字符串 token），不依赖 pynput，便于单测；
press()/release() 负责把 pynput 的按键对象规范化成 token。
"""
from __future__ import annotations

from typing import Callable, Iterable, Optional


def _normalize(key) -> Optional[str]:
    """pynput Key/KeyCode → 规范 token（ctrl/alt/shift/字母/...）。"""
    from pynput import keyboard  # 延迟导入，保持本模块可无 pynput 导入/单测

    if isinstance(key, keyboard.Key):
        name = key.name
        if name.startswith("ctrl"):
            return "ctrl"
        if name.startswith("alt"):
            return "alt"
        if name.startswith("shift"):
            return "shift"
        if name.startswith("cmd"):
            return "cmd"
        return name
    # KeyCode：按住 Ctrl 时 char 常为 None，故优先用虚拟键码取字母
    vk = getattr(key, "vk", None)
    if vk is not None and 65 <= vk <= 90:      # A..Z
        return chr(vk).lower()
    char = getattr(key, "char", None)
    if char:
        return char.lower()
    return f"vk{vk}" if vk is not None else None


class HotkeyMatcher:
    def __init__(self, on_trigger: Callable[[], None], combo: Iterable[str] = ("ctrl", "alt", "k")):
        self._on_trigger = on_trigger
        self._combo = {t.lower() for t in combo}
        self._held: set[str] = set()
        self._fired = False           # 防抖：按住期间只触发一次

    # —— 纯逻辑核心（单测直接用）——
    def feed_token(self, token: str, pressed: bool) -> None:
        if pressed:
            self._held.add(token)
            if not self._fired and self._combo <= self._held:
                self._fired = True
                self._on_trigger()
        else:
            self._held.discard(token)
            if token in self._combo:   # 松开组合内任一键即可重新武装
                self._fired = False

    # —— 供监听器调用 ——
    def press(self, key) -> None:
        tok = _normalize(key)
        if tok:
            self.feed_token(tok, True)

    def release(self, key) -> None:
        tok = _normalize(key)
        if tok:
            self.feed_token(tok, False)
