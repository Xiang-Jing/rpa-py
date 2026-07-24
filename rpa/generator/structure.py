"""流程结构分析：把线性录制切成「入口 → 代码批量录入 → N 个指标块 → 收尾」。

指标块 = [点指标搜索框 → 键入查询 → 回车确认 → 参数编辑器交互 → 确定]。
识别信号是**重复**：同一个搜索框（rel 位置聚类）被点了 ≥2 次、每次后面跟输入。
编辑器种类 = 块内交互步骤的行标签集合（收费类型/交易日期…，富化时提取），
生成端每种编辑器抽一个方法，回放按业务 JSON 里 params 的键集合分发。

识别不出结构（无重复块/缺行标签）→ 返回 None，生成端退回线性脚本，零影响。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from rpa.generator.util import has_real_rel, ocr_loc_of, ocr_of, rel_of
from rpa.util.ocrutil import dialog_button_text, is_dialog_button_row

# 搜索框点击的 rel 聚类半径（同一个框，不同次点击/锚点漂移）
_CLUSTER_EPS = 0.08


@dataclass
class Slot:
    """编辑器里一个可参数化交互：pick=点选项文字 / input=键入值。"""
    step: object                 # 承载动作的 Step（pick=点击步 / input=输入步）
    key: str                     # 行标签（业务参数键，如 收费类型）
    default: str                 # 录制时的值
    kind: str                    # "pick" | "input"


@dataclass
class Block:
    """一个指标块。steps 含搜索点击到（含）确定的全部步骤。"""
    steps: list = field(default_factory=list)
    query_step: object = None    # 查询输入步
    gesture: list = field(default_factory=list)   # 搜索点击+查询输入+确认回车
    body: list = field(default_factory=list)      # 编辑器交互（含确定）
    slots: list = field(default_factory=list)     # [Slot]
    kind: tuple = ()             # 行标签元组（按出现顺序，键集合=分发依据）


@dataclass
class FlowPlan:
    prefix: list = field(default_factory=list)    # 入口段（含 entry 输入/代码批量）
    entry_step: object = None    # 入口命令输入步（参数 entry）
    codes_steps: list = field(default_factory=list)   # 连续代码输入步（参数 codes）
    blocks: list = field(default_factory=list)
    suffix: list = field(default_factory=list)
    editors: dict = field(default_factory=dict)   # frozenset(keys) → 模板 Block


def _next_real(steps, i) -> Optional[int]:
    """i 之后跳过 window_activate 的下一个实义步索引（越界返回 None）。"""
    j = i + 1
    while j < len(steps) and steps[j].action == "window_activate":
        j += 1
    return j if j < len(steps) else None


def _click_input_pairs(steps) -> list:
    """(索引, click步) —— 点击后（跳过 window_activate）紧跟输入步的候选。

    容忍点击与键入之间夹的 window_activate（点搜索框聚焦常触发切窗）——
    否则搜索框点击与查询输入之间只要插一个 activate，这一次就不算搜索框、
    该指标被漏掉，重复数不够 → 整体退回线性。"""
    out = []
    for i, s in enumerate(steps):
        if s.action == "click" and s.target and has_real_rel(s.target):
            j = _next_real(steps, i)
            if j is not None and steps[j].action == "input":
                out.append((i, s))
    return out


def _cluster(pairs) -> list:
    """按 rel 距离单链接聚类 → [索引列表]（每个列表按录制顺序）。"""
    clusters: list[list] = []
    for i, s in pairs:
        rx, ry = rel_of(s.target)
        placed = False
        for c in clusters:
            for j, (jx, jy) in c:
                if (rx - jx) ** 2 + (ry - jy) ** 2 <= _CLUSTER_EPS ** 2:
                    c.append((i, (rx, ry)))
                    placed = True
                    break
            if placed:
                break
        if not placed:
            clusters.append([(i, (rx, ry))])
    return [[i for i, _ in c] for c in clusters]


def _pick_dy(s) -> Optional[int]:
    """点击相对其文字锚点的垂直偏移。值型选项的点击落在文字行内（|dy| 小）；
    结构性点击（自定义行圆钮锚到邻近文字）dy 明显偏离。"""
    if not s.target:
        return None
    for lo in s.target.locators:
        if lo.kind == "ocr" and lo.offset:
            return int(lo.offset[1])
    return None


def _in_untitled_popup(s) -> bool:
    """步骤发生在无标题弹层（ComboLBox 下拉等瞬态窗口）里。"""
    w = s.target.window if s.target and s.target.window else None
    if w is None:
        return False
    return not (getattr(w, "title", None) or getattr(w, "title_re", None))


def _opens_popup(steps, i) -> bool:
    """本步之后的下一个点击是否落在无标题弹层里——是则本步是「开下拉」的
    opener：其锚点文字是组合框**显示值**（如年份框的 '2026'），绝不能当参数值。
    真实事故：opener 的 '2026' 抢了报告期组第一个值，真正点选的 '2025' 反而
    因回溯不到标签被静默丢弃。"""
    for j in range(i + 1, len(steps)):
        s = steps[j]
        if s.action in ("click", "right_click", "double_click"):
            return _in_untitled_popup(s)
        if s.action != "window_activate":
            return False
    return False


def _precedes_input(steps, i) -> bool:
    """本步之后（跳过 window_activate）紧跟输入步——「点输入框聚焦」的结构性
    点击：锚点文字是字段的**当前显示值**（可编辑组合框的 '原始币种'），绝不能
    当参数值；它的 row_label（币种）正是紧随输入的组键。真实事故：该点击被判
    值型选项 → '原始币种' 和键入的 'renmbi ' 双双流进上一组（报告期）。"""
    for j in range(i + 1, len(steps)):
        s = steps[j]
        if s.action == "input":
            return True
        if s.action != "window_activate":
            return False
    return False


def _is_value_pick(steps, i) -> bool:
    """真正「选了这个文字」的点击：选项标记 + 点击落在文字行内 + 不是 opener
    也不是输入框聚焦点击。自定义行圆钮这类点击会锚到邻近选项文字（dy 十几
    像素），不是参数值。"""
    s = steps[i]
    if s.action not in ("click", "right_click", "double_click"):
        return False
    if not getattr(s, "option_click", None):
        return False
    if _opens_popup(steps, i) or _precedes_input(steps, i):
        return False
    dy = _pick_dy(s)
    return dy is not None and abs(dy) <= 10


def _popup_pick_value(s) -> Optional[str]:
    """弹层内选项拾取的值，按证据强度取：

    ① |dy|≤8 的 OCR 锚点（点击落在文字行内=点的就是它）；
    ② 选值回读 option_value（选完后 opener 位置的显示值——悬停高亮让被点行
      读不出时，锚点要么缺失、要么误锚**邻行**：真实事故 点'年报'锚到'三季'
      dy=+10，参数值录反）；
    ③ 可疑锚点（dy 大）；④ row_label（就近行文字，'人民币' 案例救回来源；
      弹层右缘是滚动条带，就近文字不可信不取）。"""
    val = ocr_of(s.target)
    loc = ocr_loc_of(s.target)
    dy = abs(loc.offset[1]) if loc and loc.offset else 0
    if val and dy <= 8:
        return val
    back = getattr(s, "option_value", None)
    if back:
        return back
    if val:
        return val
    if not _in_untitled_popup(s):
        return None       # 同窗下拉的 row_label 是被下拉遮住的**别组**标签，不可用
    lbl = getattr(s, "row_label", None)
    if not lbl or not s.target or not s.target.raw_coord:
        return lbl
    w = s.target.window
    rect = getattr(w, "rect", None) if w else None
    if rect and s.target.raw_coord[0] > rect[2] - 22:
        return None
    return lbl


def _back_label(steps, idx, start) -> Optional[str]:
    """块内回溯最近一个「可信」行标签（不含 idx 自身）→ 组键。

    跳过：值型选项步与弹层内拾取步（其标签是下拉区噪声，如 row_label='人民币'
    正是被选的值）；标签==自身锚点文字的步（组合框显示值把自己当"标签"，
    如 '年报'）。opener/自定义行圆钮保留在链上——分组标签正是所在组（报告期）。"""
    for j in range(idx - 1, start - 1, -1):
        s = steps[j]
        if s.action not in ("click", "right_click", "double_click"):
            continue
        if _is_value_pick(steps, j) or _in_untitled_popup(s) \
                or getattr(s, "option_value", None):
            continue
        lbl = getattr(s, "row_label", None)
        if lbl and lbl != (ocr_of(s.target) or ""):
            return lbl
    return None


def _block_slots(steps, start, end) -> list:
    """块 body 里的可参数化交互 → [Slot]。键=组标签；同组多个值合并成**列表**
    （复合组：报告期=[年份, 报告类型]），值序=录制操作序。"""
    grouped: dict = {}
    order: list = []
    first_step: dict = {}
    kinds: dict = {}
    for i in range(start, end):
        s = steps[i]
        lbl, val, kind = None, None, None
        if s.action == "click" and (_in_untitled_popup(s)
                                    or getattr(s, "option_value", None)):
            # 拾取步：无标题弹层里的点击（老模块，结构信号，不依赖 option_click——
            # 高亮行 OCR 常读不出），或带「选值回读」的同窗下拉点击（新模块，
            # 下拉不弹独立窗口，靠"opener 显示值变了"判定）
            lbl = _back_label(steps, i, start)
            val, kind = _popup_pick_value(s), "pick"
        elif _is_value_pick(steps, i):
            lbl = _back_label(steps, i, start) or getattr(s, "row_label", None)
            val, kind = ocr_of(s.target), "pick"
        elif s.action == "input" and s.value:
            lbl = _back_label(steps, i, start)
            val, kind = s.value, "input"
        if not lbl or not val:
            continue
        if lbl not in grouped:
            grouped[lbl] = []
            order.append(lbl)
            first_step[lbl] = s
            kinds[lbl] = kind
        grouped[lbl].append(val)
    return [Slot(step=first_step[k], key=k,
                 default=(grouped[k][0] if len(grouped[k]) == 1 else grouped[k]),
                 kind=kinds[k]) for k in order]


def _is_confirm_click(s) -> bool:
    """点在「确定」按钮上的点击。三重坑都踩过，缺一不可：
    ① 按钮实文字 '确定(O)'，OCR 读出 确定(0)/确定（○） 等变体 → 精确比较必漏，
      走 dialog_button_text 归一；
    ② 别的控件会**锚到**确定文字（单位设置组合框 offset=(-47,-42) 参照 确定(0)）
      → 文字匹配还不够，点击必须落在按钮行内（|dy|≤14 且 |dx|≤60）；
    ③ OCR 有时把并排按钮读成一行 '确定(O)取消(C)' → 按行判 + 偏移在行内偏左
      （确定在左）才算点了确定。"""
    if s.action != "click":
        return False
    text = ocr_of(s.target) or ""
    loc = ocr_loc_of(s.target)
    off = tuple(loc.offset) if loc and loc.offset else (0, 0)
    side = getattr(loc, "offset_from", None) if loc else None
    if abs(off[1]) > 14:
        return False
    if dialog_button_text(text) == "确定":
        return abs(off[0]) <= 60
    if is_dialog_button_row(text):
        if side in (None, "center"):
            return off[0] < 0                  # 行中心左侧=确定
        return side == "left" and off[0] <= 60
    return False


def analyze(steps) -> Optional[FlowPlan]:
    """识别流程结构。返回 None（退回线性）仅在**确实不像**指标筛选工作流时：
    无重复搜索框（<2）、或所有块都没识别出任何参数。

    对录制噪声宽容（用户不熟练时的常见毛病都不再导致整体失败）：
    - 搜索框被连点多下（重新聚焦）→ 合并，不再因"空块"整体退回线性；
    - 某个指标的参数没识别出来（编辑器噪声/富化缺失）→ 该指标记为空参数
      （回放只添加、不改参数），不拖垮其它已识别的指标。"""
    pairs = _click_input_pairs(steps)
    clusters = [c for c in _cluster(pairs) if len(c) >= 2]
    if not clusters:
        return None
    members = sorted(max(clusters, key=len))  # 重复最多的搜索框（按录制序）

    # 合并"重复点搜索框"噪声：只保留其后（到下一成员前）**真有查询输入**的成员。
    # 用户不熟练时常连点搜索框两下 → 旧逻辑每次点击都当块边界，中间空块无输入
    # → return None → 整段退回线性。
    real = []
    for k, m in enumerate(members):
        nxt = members[k + 1] if k + 1 < len(members) else len(steps)
        if any(steps[j].action == "input" for j in range(m + 1, nxt)):
            real.append(m)
    members = real
    if len(members) < 2:
        return None
    first = members[0]

    plan = FlowPlan(prefix=list(steps[:first]))

    # —— 切块：成员之间各成一块。块的收尾=块内最后一个「确定」点击（参数编辑器
    # 的固定收尾），其后的尾巴丢弃（如给下一块多点的一次搜索框——真实事故：
    # 尾巴点击被当成了收尾，确定没发射）；末块 确定 之后的步骤=全局 suffix ——
    bounds = members + [len(steps)]
    raw_blocks = [(bounds[k], bounds[k + 1]) for k in range(len(members))]

    for bi, (st, en) in enumerate(raw_blocks):
        b = Block(steps=list(steps[st:en]))
        qi = next((j for j in range(st, en) if steps[j].action == "input"), None)
        if qi is None:
            continue                          # 防御：正常有输入（上面已保证），出现即跳过该块
        b.query_step = steps[qi]
        gi = qi + 1
        while gi < en and steps[gi].action == "key":       # 确认回车（可能多个）
            gi += 1
        ci = None
        for j in range(en - 1, gi - 1, -1):                # 最后一个 确定 点击
            if _is_confirm_click(steps[j]):
                ci = j
                break
        if ci is not None:
            if bi == len(raw_blocks) - 1:
                plan.suffix = list(steps[ci + 1:en])
            en = ci + 1
        b.gesture = list(steps[st:gi])
        b.body = list(steps[gi:en])
        b.slots = _block_slots(steps, gi, en)
        b.kind = tuple(sl.key for sl in b.slots)
        plan.blocks.append(b)                 # 空 slots 也保留=指标无参数编辑器/参数没识别出来

    # 至少 2 个块（重复=结构信号），且至少 1 个块识别出了参数——否则不像
    # 指标筛选工作流（无参数的重复搜索是别的场景），退回线性更安全
    if len(plan.blocks) < 2 or not any(b.slots for b in plan.blocks):
        return None

    for b in plan.blocks:                     # 每种编辑器取第一个块做模板
        plan.editors.setdefault(frozenset(b.kind), b)

    # —— 入口段：首个输入=entry；其余输入全部=codes（1 个也成列表参数——
    # 录一个代码回放多个是常态，绝不能把单个代码输入静默丢掉）——
    for s in plan.prefix:
        if s.action != "input":
            continue
        if plan.entry_step is None:
            plan.entry_step = s
        else:
            plan.codes_steps.append(s)
    return plan
