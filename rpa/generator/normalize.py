"""录制清洗：聚焦目标应用、合并「组合框+下拉项」为选择、去噪。"""
from __future__ import annotations

from rpa.model import Session, Step

# 纯遮罩/过渡覆盖层：点击它多是过渡态误点（回放时不存在），属噪声
_OVERLAY_WINDOW_CLASSES = {"TfrmShader"}
_CLIPBOARD_HISTORY_HOTKEYS = {"cmd+v", "win+v", "windows+v"}
_PASTE_HOTKEYS = {"ctrl+v", "control+v"}
_CLIPBOARD_HISTORY_NAV_KEYS = {
    "up", "down", "left", "right", "home", "end", "page_up", "page_down", "tab",
}


def _drop_overlay_clicks(steps: list) -> list:
    out = []
    for s in steps:
        if s.action in ("click", "right_click"):
            win = s.target.window if s.target else None
            if win and win.class_name in _OVERLAY_WINDOW_CLASSES:
                continue
        out.append(s)
    return out


def _hotkey_value(s) -> str:
    return (s.value or "").replace("-", "+").lower() if s.action == "hotkey" else ""


def _key_value(s) -> str:
    return (s.value or "").lower() if s.action == "key" else ""


def _drop_clipboard_history_duplicate_paste(steps: list) -> list:
    """Win+V 剪贴板历史选择会在 Enter 后触发一次粘贴。

    pynput 可能同时录到系统派生的 Ctrl+V；回放时如果两者都保留，就会粘贴两次。
    """
    out: list = []
    i, n = 0, len(steps)
    while i < n:
        s = steps[i]
        if _hotkey_value(s) not in _CLIPBOARD_HISTORY_HOTKEYS:
            out.append(s)
            i += 1
            continue

        out.append(s)
        j = i + 1
        while j < n and _key_value(steps[j]) in _CLIPBOARD_HISTORY_NAV_KEYS:
            out.append(steps[j])
            j += 1
        if j < n and _key_value(steps[j]) in ("enter", "return"):
            out.append(steps[j])
            k = j + 1
            if (k < n and _hotkey_value(steps[k]) in _PASTE_HOTKEYS
                    and (steps[k].t_offset_ms or 0) <= 1000):
                i = k + 1
                continue
        i = j
    return out


def _filter_app(steps: list, app: str) -> list:
    kept = []
    for s in steps:
        win = s.target.window if s.target else None
        proc = win.process if win else None
        if proc is None or proc == app:      # 无窗口的 key 步/无进程的浮层也保留
            kept.append(s)
    return kept


def _is_combo_click(s) -> bool:
    return (s.action == "click" and s.target and s.target.control
            and s.target.control.control_type == "ComboBox")


def _combo_input_value(s):
    """s 是「对 ComboBox 的 input」则返回其值，否则 None。"""
    if (s.action == "input" and s.value and s.target and s.target.control
            and s.target.control.control_type == "ComboBox"):
        return s.value
    return None


def _listitem_name(s):
    if (s.action == "click" and s.target and s.target.control
            and s.target.control.control_type == "ListItem" and s.target.control.name):
        return s.target.control.name
    return None


def _select_step(src, value) -> Step:
    return Step(index=0, action="select", t_offset_ms=src.t_offset_ms,
                target=src.target, value=value, screenshot=src.screenshot,
                control_shot=src.control_shot, locator_hint=src.locator_hint)


def _absorb_trailing_enter(steps: list, idx: int) -> int:
    """select 已提交选择，紧跟的一个 enter 是多余的（会误确认/关闭对话框）→ 一并吃掉。"""
    k = idx + 1
    if k < len(steps) and steps[k].action == "key" and (steps[k].value or "").lower() in ("enter", "return"):
        return k
    return idx


def _merge_combobox_selects(steps: list) -> list:
    """把组合框交互统一成一个 select(值)：

    - 「点 ComboBox」紧跟「点下拉 ListItem」  → select(项名)
    - 「点 ComboBox」紧跟「向 ComboBox 输入」 → select(值)（去掉多余点击，避免展开态下 select 出错）
    - 独立的「向 ComboBox 输入」               → select(值)

    交给 combobox.select()：自行展开+选中，复用同类控件位置消歧；比点下拉弹窗/键入更稳。
    """
    out: list = []
    i, n = 0, len(steps)
    while i < n:
        s = steps[i]
        if _is_combo_click(s):
            j = i + 1
            while j < n and steps[j].action == "window_activate":   # 跳过下拉弹窗激活
                j += 1
            nxt = steps[j] if j < n else None
            val = _listitem_name(nxt) if nxt else None
            if val is None and nxt is not None:
                val = _combo_input_value(nxt)
            if val is not None:
                out.append(_select_step(s, val))
                i = _absorb_trailing_enter(steps, j) + 1            # 跳过 combobox/activate/listitem/input + 多余 enter
                continue
        standalone = _combo_input_value(s)                          # 独立的 combobox 输入
        if standalone is not None:
            out.append(_select_step(s, standalone))
            i = _absorb_trailing_enter(steps, i) + 1
            continue
        out.append(s)
        i += 1
    for idx, st in enumerate(out):                                  # 重编连续 index
        st.index = idx
    return out


def normalize(session: Session, app_only: bool = True) -> list[Step]:
    """返回用于生成脚本的步骤列表：过滤跨 App 噪声 + 合并组合框选择。

    下拉/勾选等选择类交互不再特判：点击选项即普通 click，其文字锚点由
    P7 参数化提成可选参数 pick_N（改参数=点别的文字），对任意控件形态通用。
    """
    steps = list(session.steps)
    app = session.target_app.process if session.target_app else None
    if app_only and app:
        steps = _filter_app(steps, app)
    steps = _drop_overlay_clicks(steps)      # 丢遮罩层噪声点击
    steps = _drop_clipboard_history_duplicate_paste(steps)
    steps = _merge_combobox_selects(steps)   # 旧 UIA 录制数据的组合框合并
    return steps
