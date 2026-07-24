"""emit_raw：把 recording.json 生成「原生 pywinauto/pyautogui」脚本。

特点：无项目依赖、独立可运行；每步先控件定位，失败退相对坐标。
"""
from __future__ import annotations

from rpa.generator.normalize import normalize
from rpa.generator.parameterize import plan_params
from rpa.generator.util import (
    entry_window_ref, is_activatable, label_of, pywin_criteria, raw_of, rel_of,
    send_hotkey, send_key, sleep_line, synth_entry_window, title_to_regex, winkey,
)
from rpa.model import Session

_HEADER = '''"""自动生成（原生 pywinauto/pyautogui 版）—— 可读、可手改、独立可运行。
来源 recording: {sid}
目标应用: {proc}    标题: {title}

定位策略：每步先用控件 child_window()，失败再退相对坐标(click_rel)。
输入：set_edit_text('') 静默清空 + 剪贴板粘贴式输入；失败时回退 send_keys；不按 END 键(会滚动下拉)。
参数：改同目录 params.json —— JSON 列表，每个元素一组参数；追加元素即批量执行。
注意：Wind 的数字 auto_id 可能跨重启变化；定位失败会自动走坐标兜底，
      也可手改成 name/class_name + found_index。更稳的多级定位见 runtime 版 run.py。
"""
import json
import time
from pathlib import Path

import pyautogui
from pywinauto import Desktop
from pywinauto.keyboard import send_keys

DESKTOP = Desktop(backend="uia")


def find_window(title_re=None, class_name=None):
    kw = {{}}
    if title_re:
        kw["title_re"] = title_re
    if class_name:
        kw["class_name"] = class_name
    matches = DESKTOP.windows(**kw)
    if matches:                       # 多窗口/歧义：按 handle 锁定首个匹配，避免 Ambiguous 报错
        return DESKTOP.window(handle=matches[0].handle)
    win = DESKTOP.window(**kw)
    win.wait("exists visible", timeout=10)
    return win


def click_rel(win, rx, ry, button="left", clicks=1):
    r = win.rectangle()
    pyautogui.click(int(r.left + rx * r.width()), int(r.top + ry * r.height()),
                    button=button, clicks=clicks, interval=0.05)


def find_ctrl(win, win_class=None, **crit):
    """控件定位。win_class=录制时控件所在窗口类：控件在弹窗/引导窗里时，
    先找到那个窗口(可能是顶层窗口，也可能在 UIA 树里挂在主窗之下)再取控件，
    避免在当前窗口误抓长得像的同类控件(如右下角键盘精灵)。"""
    if win_class:
        try:
            owners = DESKTOP.windows(class_name=win_class)
            if owners:                       # 弹窗是真顶层窗口
                owner = DESKTOP.window(handle=owners[0].handle)
            else:                            # 弹窗挂在主窗之下(Wind 常见)
                owner = win.child_window(class_name=win_class)
            c = owner.child_window(**crit)
            c.wrapper_object()               # 强制解析验证存在
            return c
        except Exception:
            pass                             # 弹窗不存在/类名变了 → 退回当前窗口找
    return win.child_window(**crit)
'''

# —— 以下常量是**纯文本**（不经过 .format），花括号无需转义 ——
_INPUT_HELPER = '''

_SK_SPECIAL = set("^+%~(){}[]")


def sk(text):
    """把参数值转义成 send_keys 字面量（^+%~(){}[] 用 {x} 包裹）。"""
    return "".join("{" + ch + "}" if ch in _SK_SPECIAL else ch for ch in str(text or ""))


def paste_text(text):
    text = "" if text is None else str(text)
    old_text = None
    had_text = False
    try:
        import win32clipboard
        import win32con
        win32clipboard.OpenClipboard()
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
        if had_text:
            time.sleep(0.05)
            win32clipboard.OpenClipboard()
            try:
                win32clipboard.EmptyClipboard()
                win32clipboard.SetClipboardText(old_text or "", win32con.CF_UNICODETEXT)
            finally:
                win32clipboard.CloseClipboard()
    except Exception:
        send_keys(sk(text), with_spaces=True)
'''

_LOAD_PARAMS = '''

def load_params():
    if PARAMS_FILE.exists():
        rows = json.loads(PARAMS_FILE.read_text(encoding="utf-8"))
        if isinstance(rows, dict):
            rows = [rows]
        if rows:
            return rows
    return [{}]                     # 无参数文件：按录制时的默认值跑一遍
'''

_RUN_LOOP = '''

def run():
    rows = load_params()
    fails = []
    for i, row in enumerate(rows, 1):
        print(f"=== [{i}/{len(rows)}] 参数: {row} ===")
        try:
            run_once(**row)
        except Exception as e:
            print(f"!!! 第 {i} 组失败: {e!r}")
            fails.append(i)
    print(f"完成: {len(rows) - len(fails)} 成功 / {len(fails)} 失败" + (f"(第 {fails} 组)" if fails else ""))
'''

_FOOTER = '''

if __name__ == "__main__":
    run()
'''


def _popup_cls(win):
    """步骤窗口是「无标题弹窗」时返回其类名 → find_ctrl 按窗口类校验定位，防串框。"""
    return win.class_name if (win and not is_activatable(win) and win.class_name) else None


def _ctrl_expr(crit: str, win) -> str:
    pc = _popup_cls(win)
    if pc:
        return f"find_ctrl(win, {crit}, win_class={pc!r})"
    return f"win.child_window({crit})"


def _fb_click(s, win, rx, ry, btn: str = "left", clicks: int = 1) -> str:
    """坐标兜底调用：弹窗步骤优先用录制**绝对坐标**（浮层回放时不在，rel 参照系失真）。"""
    b = f", button={btn!r}" if btn != "left" else ""
    c = f", clicks={clicks}" if clicks > 1 else ""
    raw = raw_of(s.target if s else None)
    if _popup_cls(win) and raw:
        extra = c + (", interval=0.05" if clicks > 1 else "")
        return f"pyautogui.click({raw[0]}, {raw[1]}{b}{extra})  # 录制绝对坐标(浮层不在时 rel 失真)"
    return f"click_rel(win, {rx}, {ry}{b}{c})"


def _connect(win) -> list[str]:
    tr = (win.title_re or (title_to_regex(win.title) if win.title else None)) if win else None
    cls = win.class_name if win else None
    args = []
    if tr:
        args.append(f"title_re={tr!r}")
    if cls:
        args.append(f"class_name={cls!r}")
    label = (win.title or win.class_name) if win else "?"
    return [f"    win = find_window({', '.join(args)})  # {label}",
            "    win.set_focus()"]


def emit_raw(session: Session) -> str:
    steps = normalize(session)
    plan = plan_params(steps)
    body: list[str] = []
    cur = None

    entry = entry_window_ref(steps) or synth_entry_window(session)   # 入口先连主窗口
    if entry is not None:
        body += _connect(entry)
        cur = winkey(entry)

    for s in steps:
        win = s.target.window if s.target else None

        sl = sleep_line(s.t_offset_ms)   # 按录制真实间隔等待，避免抢在 UI 加载前操作
        if sl:
            body.append(sl)

        if s.action == "window_activate":
            # 瞬态无标题浮层不切窗；已在该窗口也不重复连接
            if is_activatable(win) and winkey(win) != cur:
                body += _connect(win)
                cur = winkey(win)
            continue

        # 内容步骤：切到有标题的真窗口才重连；瞬态浮层沿用当前窗口上下文
        if win and is_activatable(win) and winkey(win) != cur:
            body += _connect(win)
            cur = winkey(win)

        if s.action in ("click", "right_click", "double_click"):
            crit = pywin_criteria(s.target.control if s.target else None)
            rx, ry = rel_of(s.target)
            btn = "right" if s.action == "right_click" else "left"
            clicks = 2 if s.action == "double_click" else 1
            method = {"click": "click_input", "right_click": "right_click_input",
                      "double_click": "double_click_input"}[s.action]
            body.append(f"    # [{s.index}] {s.action}: {label_of(s)}")
            if crit:
                body.append("    try:")
                body.append(f"        {_ctrl_expr(crit, win)}.{method}()")
                body.append("    except Exception:")
                body.append(f"        {_fb_click(s, win, rx, ry, btn, clicks)}")
            else:
                body.append(f"    {_fb_click(s, win, rx, ry, btn, clicks)}")

        elif s.action == "input":
            crit = pywin_criteria(s.target.control if s.target else None)
            val = s.value or ""
            pname = plan.by_step.get(id(s))
            rx, ry = rel_of(s.target)
            has_rel = bool(s.target and any(l.kind == "relative_coord" for l in s.target.locators))
            # 清空用 set_edit_text('')（静默、无导航副作用），输入用剪贴板粘贴（失败回退 send_keys）
            tag = f"← 参数 {pname}" if pname else f"({s.input_method})"
            body.append(f"    # [{s.index}] input: {val!r}  {tag} —— 静默清空 + 剪贴板粘贴")
            if crit:
                body.append("    try:")
                body.append(f"        _fld = {_ctrl_expr(crit, win)}")
                body.append("        _fld.click_input()")
                body.append("        try:")
                body.append("            _fld.set_edit_text('')  # 静默清空，避免 {END} 滚动下拉/Ctrl+A 失效")
                body.append("        except Exception:")
                body.append("            pass")
                body.append("    except Exception:")
                body.append(f"        {_fb_click(s, win, rx, ry)}" if has_rel
                            else "        pass  # 无坐标信息，沿用当前焦点")
            elif has_rel:
                body.append(f"    {_fb_click(s, win, rx, ry)}")
            # 否则：无控件也无坐标 → 不点击，沿用上一步点击建立的焦点
            if pname:
                body.append(f"    paste_text({pname})")
            else:
                body.append(f"    paste_text({val!r})")

        elif s.action == "select":
            crit = pywin_criteria(s.target.control if s.target else None)
            val = s.value or ""
            pname = plan.by_step.get(id(s))
            val_expr = pname if pname else repr(val)
            rx, ry = rel_of(s.target)
            body.append(f"    # [{s.index}] select: {val!r}" + (f"  ← 参数 {pname}" if pname else ""))
            if crit:
                body.append("    try:")
                body.append(f"        {_ctrl_expr(crit, win)}.select({val_expr})")
                body.append("    except Exception:")
                body.append(f"        {_fb_click(s, win, rx, ry)}")
            else:
                body.append(f"    {_fb_click(s, win, rx, ry)}")

        elif s.action == "key":
            body.append(f"    send_keys({send_key(s.value)!r})  # [{s.index}] key {s.value}")

        elif s.action == "hotkey":
            body.append(f"    send_keys({send_hotkey(s.value)!r})  # [{s.index}] hotkey {s.value}")

        elif s.action == "scroll":
            clicks = (s.scroll.clicks or 1) if s.scroll else 1
            sign = -1 if (s.scroll and (s.scroll.dy or 0) < 0) else 1
            raw = raw_of(s.target)
            if raw:
                body.append(f"    pyautogui.moveTo({raw[0]}, {raw[1]})  # [{s.index}] scroll hover")
            body.append(f"    pyautogui.scroll({sign * clicks * 100})  # [{s.index}] scroll")

        elif s.action == "wait":
            body.append(f"    time.sleep({(s.ms or 500) / 1000:.2f})  # [{s.index}] wait")

    if not body:
        body = ["    pass"]

    app = session.target_app
    header = _HEADER.format(
        sid=session.session_id,
        proc=(app.process if app else "?"),
        title=(app.main_title_re if app else "?"),
    )
    pfile = "params.json"
    parts: list[str] = [header, _INPUT_HELPER]
    if plan.names:
        parts.append(f"\nPARAMS_FILE = Path(__file__).with_name({pfile!r})\n")
        parts.append(_LOAD_PARAMS)
        sig = ", ".join(f"{n}={plan.defaults[n]!r}" for n in plan.names)
        parts.append(f"\n\ndef run_once({sig}):\n")
    else:
        parts.append("\n\ndef run():\n")
    parts.append("\n".join(body))
    if plan.names:
        parts.append(_RUN_LOOP)
    parts.append(_FOOTER)
    return "".join(parts)
