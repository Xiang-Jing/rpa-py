"""热键匹配冒烟测试（纯逻辑，feed_token，无需 pynput）。

跑法：python -m tests.smoke_hotkey
"""
from __future__ import annotations

from rpa.recorder.hotkey import HotkeyMatcher


def make():
    box = {"n": 0}
    m = HotkeyMatcher(lambda: box.__setitem__("n", box["n"] + 1), combo=("ctrl", "alt", "k"))
    return m, box


def main() -> int:
    # 1) 顺序按下 ctrl, alt, k → 触发一次
    m, box = make()
    m.feed_token("ctrl", True)
    m.feed_token("alt", True)
    assert box["n"] == 0, "组合未集齐不应触发"
    m.feed_token("k", True)
    assert box["n"] == 1, "组合集齐应触发一次"

    # 2) 按住期间重复（无松开）不应重复触发
    m.feed_token("k", True)
    assert box["n"] == 1, "防抖：按住期间只触发一次"

    # 3) 松开 k 再按 k（ctrl/alt 仍按住）应再次触发
    m.feed_token("k", False)
    m.feed_token("k", True)
    assert box["n"] == 2, "重新武装后应可再次触发"

    # 4) 乱序也行
    m2, box2 = make()
    for tok in ("alt", "k", "ctrl"):
        m2.feed_token(tok, True)
    assert box2["n"] == 1, "组合与顺序无关"

    # 5) 仅按 k（无修饰键）不触发
    m3, box3 = make()
    m3.feed_token("k", True)
    assert box3["n"] == 0, "缺少修饰键不应触发"

    print("OK  hotkey: 集齐触发 / 防抖 / 重新武装 / 乱序 / 误触保护 全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
