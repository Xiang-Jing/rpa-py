"""生成器公共工具（stdlib only）。"""
from __future__ import annotations

import re
from typing import Optional

from rpa.model import ControlInfo, Target
from rpa.util.ocrutil import dialog_button_text

# 按键名 → pywinauto send_keys 语法
_KEY_SEND = {
    "enter": "{ENTER}", "return": "{ENTER}", "tab": "{TAB}", "esc": "{ESC}", "escape": "{ESC}",
    "space": "{SPACE}", "backspace": "{BACKSPACE}", "delete": "{DELETE}", "insert": "{INSERT}",
    "up": "{UP}", "down": "{DOWN}", "left": "{LEFT}", "right": "{RIGHT}",
    "home": "{HOME}", "end": "{END}", "page_up": "{PGUP}", "page_down": "{PGDN}",
}
_HOTKEY_MOD_SEND = {
    "ctrl": "^", "control": "^",
    "alt": "%",
    "shift": "+",
}
_WIN_HOTKEY_MODS = {"cmd", "win", "windows"}


def title_to_regex(title: Optional[str]) -> Optional[str]:
    """窗口标题 → title_re。截掉随会话变化的尾巴（用户名/数据名）。
    例：'Wind金融终端..Alice'→'Wind金融终端.*'；'参数编辑器 - 每股转增股本'→'参数编辑器.*'。
    """
    if not title:
        return None
    seg = re.split(r"\s[-–—]\s|\.\.|\\|/", title)[0].strip()
    return re.escape(seg or title) + ".*"


def send_key(name: Optional[str]) -> str:
    if not name:
        return ""
    if name in _KEY_SEND:
        return _KEY_SEND[name]
    if "+" in name and len(name) > 1:        # 组合键（ctrl+a 等）→ 统一走 send_hotkey
        mapped = send_hotkey(name)
        if mapped:
            return mapped
    if len(name) == 1:
        return name
    return "{" + name.upper() + "}"


def send_hotkey(combo: Optional[str]) -> str:
    if not combo:
        return ""
    parts = [p.strip().lower() for p in str(combo).replace("-", "+").split("+") if p.strip()]
    if not parts:
        return ""
    mods: list[str] = []
    use_win = False
    key = ""
    for part in parts:
        if part in _HOTKEY_MOD_SEND:
            mods.append(_HOTKEY_MOD_SEND[part])
        elif part in _WIN_HOTKEY_MODS:
            use_win = True
        else:
            key = part
    if not key:
        mapped = "".join(mods)
    else:
        mapped = "".join(mods) + send_key(key)
    if use_win:
        return "{VK_LWIN down}" + mapped + "{VK_LWIN up}"
    return mapped


SLEEP_CAP_S = 3.0       # 削掉超长“发呆”
SLEEP_FLOOR_S = 0.25    # 给 UI 反应的下限


def clamp_wait_ms(t_offset_ms) -> Optional[int]:
    """把录制间隔钳制成合理等待毫秒；近 0 间隔（同瞬间的窗口激活+点击）返回 None。"""
    if not t_offset_ms or t_offset_ms <= 60:
        return None
    ms = min(int(t_offset_ms), int(SLEEP_CAP_S * 1000))
    return max(ms, int(SLEEP_FLOOR_S * 1000))


def sleep_line(t_offset_ms, indent: str = "    "):
    """raw 版：按录制真实间隔生成 time.sleep 行。"""
    ms = clamp_wait_ms(t_offset_ms)
    return None if ms is None else f"{indent}time.sleep({ms / 1000:.2f})"


_SK_SPECIAL = set("^+%~(){}[]")


def send_keys_literal(text: str) -> str:
    """把普通文本转义成 send_keys 的字面量（特殊字符用 {x} 包裹）。
    例：'a+b(c)' → 'a{+}b{(}c{)}'，'{' → '{{}'。
    """
    return "".join("{" + ch + "}" if ch in _SK_SPECIAL else ch for ch in (text or ""))


def winkey(win) -> Optional[tuple]:
    return (win.process, win.title, win.class_name) if win else None


def is_activatable(win) -> bool:
    """只有「有标题的真窗口」才值得 activate；无标题多为瞬态浮层(搜索结果/遮罩/下拉)。"""
    return bool(win and (getattr(win, "title", None) or getattr(win, "title_re", None)))


def entry_window_ref(steps):
    """第一个可激活(有标题)的窗口 —— 作为脚本入口先激活它。"""
    for s in steps:
        w = s.target.window if s.target else None
        if is_activatable(w):
            return w
    return None


def synth_entry_window(session):
    """步骤里都没有带标题窗口时，用 target_app 兜底造一个入口。"""
    from rpa.model import WindowRef
    app = session.target_app
    if app and app.main_title_re:
        return WindowRef(title_re=app.main_title_re)
    return None


def rel_of(target: Optional[Target]) -> tuple[float, float]:
    if target:
        for loc in target.locators:
            if loc.kind == "relative_coord" and loc.rx is not None and loc.ry is not None:
                return (loc.rx, loc.ry)
        if target.raw_coord and target.window and target.window.rect:
            l, t, r, b = target.window.rect
            return (round((target.raw_coord[0] - l) / max(1, r - l), 4),
                    round((target.raw_coord[1] - t) / max(1, b - t), 4))
    return (0.5, 0.5)


def image_loc_of(target: Optional[Target]):
    if target:
        for loc in target.locators:
            if loc.kind == "image" and loc.template:
                return loc
    return None


def image_of(target: Optional[Target]) -> Optional[str]:
    loc = image_loc_of(target)
    return loc.template if loc else None


def ocr_loc_of(target: Optional[Target]):
    """首个 ocr locator。锚点质量由富化端把关（动态数字过滤/点中例外，见 enrich.py）；
    旧录制里的坏锚点用 `rpa enrich` 重富化清理。回放端另有碎片拒判/距离闸/
    锚点环境比对三层防误点。"""
    if target:
        for loc in target.locators:
            if loc.kind == "ocr" and loc.text:
                return loc
    return None


def ocr_of(target: Optional[Target]) -> Optional[str]:
    """OCR 锚点文本：优先 locator 里录制时存的，退回控件名（兼容旧 UIA 录制数据）。"""
    loc = ocr_loc_of(target)
    if loc:
        return loc.text
    if target and target.control and target.control.name:
        return target.control.name
    return None


def raw_of(target: Optional[Target]) -> Optional[tuple]:
    """录制时的绝对屏幕坐标（rel 参照窗口回放时不存在时的最后锚点）。"""
    if target and target.raw_coord and len(target.raw_coord) == 2:
        return (int(target.raw_coord[0]), int(target.raw_coord[1]))
    return None


def label_of(step) -> str:
    c = step.target.control if step.target else None
    if c and (c.control_type or c.name):
        return f"{c.control_type or '?'} {c.name or ''}".strip()
    ocr = ocr_of(step.target)                # 无控件语义（Win32 录制）：用 OCR 锚点文本
    if ocr:
        return ocr
    raw = raw_of(step.target)
    return f"({raw[0]},{raw[1]})" if raw else step.action


def pywin_criteria(control: Optional[ControlInfo]) -> str:
    """child_window(**) 的 kwargs 字符串。

    优先级：name(title) > class_name > auto_id。
    原因：Wind 的数字 auto_id 跨会话不稳定（实测同一搜索框 858852→924490），
    而 class_name（TRzButtonEdit 等）稳定，故无名控件优先按 class_name 定位。
    """
    if not control:
        return ""
    parts = []
    if control.name:
        parts.append(f"title={control.name!r}")
        if control.control_type:
            parts.append(f"control_type={control.control_type!r}")
        if control.class_name:
            parts.append(f"class_name={control.class_name!r}")
    elif control.class_name:
        parts.append(f"class_name={control.class_name!r}")
        if control.control_type:
            parts.append(f"control_type={control.control_type!r}")
    elif control.auto_id:
        parts.append(f"auto_id={control.auto_id!r}")
        if control.control_type:
            parts.append(f"control_type={control.control_type!r}")
    return ", ".join(parts)


def has_real_rel(target: Optional[Target]) -> bool:
    """是否有真实坐标信息（relative_coord 定位，或可由 raw_coord+窗口 rect 算出）。"""
    if not target:
        return False
    if any(l.kind == "relative_coord" for l in target.locators):
        return True
    return bool(target.raw_coord and target.window and target.window.rect)


def runtime_kwargs(target: Optional[Target], for_select: bool = False,
                   ocr_param: Optional[str] = None,
                   anchor: Optional[tuple] = None) -> str:
    """rpa.runtime.Bot 调用的 kwargs：把所有可用锚点都传进去，运行时自行择优。

    锚点顺序即运行时定位顺序：ocr → image → rel → raw。
    win_class（录制窗口类）用于：找回参照窗口换算 rel / 键入前焦点校验，防串框。
    无真实坐标时不输出假的 rel（否则会退化成点窗口正中、把焦点移走）。

    for_select=True（下拉选择步骤）：不输出录制值的 ocr/image 锚点——回放由
    bot.select 用**参数值文本**在下拉弹窗里 OCR 定位，录制值的文字/截图会把
    换了参数的选择劫持回旧值。rel/raw 仅作候选消歧参照保留。

    ocr_param（点击类可选参数名）：ocr= 输出参数变量而非字面量，并附
    ocr_rec='录制文字'——运行时据此判断参数是否被改：没改=原行为（全部兜底可用）；
    改了=严格按新文字定位（图像模板会点回旧值，运行时自动弃用）。

    anchor=(锚点图文件名, 点击点在图内坐标)：屏幕出现同名文本时，运行时用它比对
    候选周边环境（梯度域），选长得像录制现场的那个，比"离期望位置最近"更可靠。
    """
    parts = []
    w = target.window if target else None
    if not for_select:
        ocr_loc = ocr_loc_of(target)
        ocr = ocr_loc.text if ocr_loc else ocr_of(target)   # 退回控件名（兼容旧录制）
        if ocr:
            if ocr_param and ocr_loc:
                parts.append(f"ocr={ocr_param}")
                parts.append(f"ocr_rec={ocr!r}")
            else:
                # 确定/取消按钮：录制读到的快捷键后缀（确定(0)/确定（○））跨次
                # OCR 不稳定，发射归一形 '确定'——回放按包含匹配吃下所有变体
                parts.append(f"ocr={(dialog_button_text(ocr) or ocr)!r}")
            if ocr_loc and ocr_loc.offset and any(ocr_loc.offset):
                parts.append(f"ocr_off=({ocr_loc.offset[0]}, {ocr_loc.offset[1]})")
            if ocr_loc and ocr_loc.offset_from and ocr_loc.offset_from != "center":
                parts.append(f"ocr_from={ocr_loc.offset_from!r}")   # 偏移参照文本边缘
            if ocr_loc and anchor and anchor[0] and anchor[1]:
                parts.append(f"anchor={anchor[0]!r}")               # 同名文本环境消歧
                parts.append(f"anchor_at=({anchor[1][0]}, {anchor[1][1]})")
        img_loc = image_loc_of(target)
        if img_loc:
            parts.append(f"image={img_loc.template!r}")
            if img_loc.offset and any(img_loc.offset):
                parts.append(f"img_off=({img_loc.offset[0]}, {img_loc.offset[1]})")
    if w and w.class_name:
        parts.append(f"win_class={w.class_name!r}")
    if w and w.rect and len(w.rect) == 4:
        # 录制窗口矩形+DPI：跨 DPI 回放（150% 录 → 100% 放）时运行时据此按
        # 「窗口内偏移 × DPI 比、锚最近边缘」换算坐标——rel 在最大化主窗上必偏
        l, t, r, b = w.rect
        parts.append(f"win_rect=({l}, {t}, {r}, {b})")
    if w and w.dpi:
        parts.append(f"win_dpi={w.dpi}")
    if has_real_rel(target):
        rx, ry = rel_of(target)
        parts.append(f"rel=({rx}, {ry})")
    raw = raw_of(target)                   # 录制绝对坐标：参照窗口消失时 rel 的替补
    if raw:
        parts.append(f"raw=({raw[0]}, {raw[1]})")
    return ", ".join(parts)
