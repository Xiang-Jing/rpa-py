"""「参数编辑器」弹窗适配：对话框圈定 / 组标签几何 / 逐行改值（edit_row）。

这里集中该弹窗的全部**布局不变量**（标题+确定按钮圈盒子、组标签在最左列且
垂直居中于组、组底=2×标签中心−组顶 对称递推），录制富化（分组标签提取）与
回放（Bot.edit_row 委托进来）共用同一套——两端对形态的理解不一致就会错位。

不回放录制像素：每次 OCR 当前画面按形态行事，同种编辑器的不同变体
（选项集合/行高不同）都能操作。定位/点击/快照等通用原语来自传入的 bot。
"""
from __future__ import annotations

import re
import time
from typing import Optional

from rpa.runtime.ocr_anchor import is_stable_anchor_text
from rpa.util.ocrutil import dialog_button_text, is_dialog_button_row, normalize_text


# —— 布局几何（纯函数，录制富化与回放共用）——

def find_dialog_box(items) -> Optional[tuple]:
    """「参数编辑器」标题 + 其下方「确定」按钮圈出的对话框盒子 (l,t,r,b)。
    找不到标题返回 None。录后富化（分组标签）与回放 edit_row 共用。"""
    ts = [i for i in items if "参数编辑器" in normalize_text(i.text)]
    if not ts:
        return None
    t0 = min(ts, key=lambda i: i.center[1])
    oks = [i for i in items
           if (dialog_button_text(i.text) == "确定" or is_dialog_button_row(i.text))
           and i.bbox[1] > t0.bbox[3]
           and abs(i.center[0] - t0.center[0]) < 900]
    if oks:
        k = min(oks, key=lambda i: i.bbox[1])
        return (t0.bbox[0] - 30, t0.bbox[1] - 15, k.bbox[2] + 70, k.bbox[3] + 30)
    return (t0.bbox[0] - 30, t0.bbox[1] - 15, t0.bbox[0] + 900, t0.bbox[1] + 700)


def _dialog_labels(items, box) -> tuple:
    """对话框最左列的组标签（title, [labels 按 y 排序]）。
    组标签=盒内、与标题左对齐（+60px 容差）的稳定文本；确定/取消按钮
    （含 OCR 合并成一行的 '确定(O)取消(C)'）排除。"""
    l, t, r, b = box
    inbox = [i for i in items if l <= i.center[0] <= r and t <= i.center[1] <= b]
    ts = [i for i in inbox if "参数编辑器" in normalize_text(i.text)]
    title = min(ts, key=lambda i: i.center[1]) if ts else None
    left_edge = title.bbox[0] if title else l + 30
    labels = sorted((i for i in inbox
                     if i.bbox[0] <= left_edge + 60
                     and i is not title
                     and not dialog_button_text(i.text)
                     and not is_dialog_button_row(i.text)
                     and is_stable_anchor_text(i.text)),
                    key=lambda i: i.center[1])
    return title, labels


def _walk_groups(title, labels, box):
    """逐组产出 (label, top, bottom)：标签**垂直居中**于自己的组 →
    组底 = 2×标签中心 − 组顶 对称递推（再夹下一标签顶）。布局不变量，
    分组标签（富化）与 edit_row 组带（回放）共用。"""
    top = (title.bbox[3] + 4) if title else box[1] + 30
    for i, lab in enumerate(labels):
        bottom = 2 * lab.center[1] - top
        if i + 1 < len(labels):
            bottom = min(bottom, labels[i + 1].bbox[1] - 4)
        yield lab, top, bottom
        top = bottom


def dialog_group_label(items, box, xy) -> Optional[str]:
    """点击点所属的「组标签」：对话框**最左列**的稳定文本是组标签
    （报告期/币种/单位设置…），组边界对称递推。比"点击附近找文字"可靠得多。"""
    l, t, r, b = box
    x, y = xy
    if not (l <= x <= r and t <= y <= b):
        return None
    title, labels = _dialog_labels(items, box)
    if not labels:
        return None
    for lab, _top, bottom in _walk_groups(title, labels, box):
        if y <= bottom:
            return lab.text.strip()
    return labels[-1].text.strip()                # 盒内但在末组之下（下拉延伸区）


def dialog_group_bounds(items, box, label_item) -> Optional[tuple]:
    """label_item 所在组的垂直边界 (top, bottom)（对称递推，同 dialog_group_label
    的布局不变量）。edit_row 的组带曾用「上/下邻标签的 bbox 边缘」直接当边界——
    报告期这类**高组**的标签居中在组中部，下一组（币种）的组带会从报告期标签
    下缘开始，把报告期组下半段（自定义行的年份/类型下拉）整个吞进去，
    找'人民币'点开了类型下拉（真实事故）。label 不在标签列时返回 None。"""
    title, labels = _dialog_labels(items, box)
    for lab, top, bottom in _walk_groups(title, labels, box):
        if lab is label_item or (abs(lab.center[1] - label_item.center[1]) <= 6
                                 and abs(lab.bbox[0] - label_item.bbox[0]) <= 12):
            return (top, bottom)
    return None


# —— 回放：逐行改值（Bot.edit_row 委托到这里）——

def edit_row(bot, label, value, **kw) -> None:
    """按「行标签」实时定位参数编辑器的一行，把它设置成 value。

    不回放录制像素——每次 OCR 当前画面按形态行事，同种编辑器的**不同变体**
    （选项集合/行高不同，如 最高认购费率 vs 申购费率(支持历史)）都能操作：
      · value == 行内当前显示值 → 已是目标，跳过；
      · value 在组内可见（单选选项/已开的下拉）→ 直接点它；
      · value 是日期/数值样 且 组内有输入框（日期样文本/「请…」占位）→
        点自定义单选钮 → 点输入框 → Ctrl+A 全选替换键入 → 回车；
      · 行内只有一个显示值 → 按组合框：点开下拉 → 严格按文字选 → 回读校验。
    找不到行标签/选项会明确报错，绝不瞎点。
    """
    label_n = normalize_text(str(label))

    def _snapshot():
        if bot._engine.park_cursor(bot._win, kw):
            time.sleep(0.15)
        return bot._engine.ocr_window_items(bot._win)

    # 1) 轮询等「参数编辑器」弹窗 + 行标签渲染出来。**必须**先见到弹窗标题——
    #    没有弹窗时在整屏找标签必然误中背景表格列头（'[收费类型]前端'）
    deadline = time.monotonic() + bot._timeout
    seen_dialog = False
    while True:
        bot._check_stop()
        items, (ox, oy) = _snapshot()
        box = find_dialog_box(items)
        if box is not None:
            seen_dialog = True
            items = [i for i in items
                     if box[0] <= i.center[0] <= box[2]
                     and box[1] <= i.center[1] <= box[3]]
            labs = [i for i in items if normalize_text(i.text) == label_n]
            if labs:
                lab = min(labs, key=lambda i: i.center[1])
                break
        if time.monotonic() >= deadline:
            if not seen_dialog:
                raise RuntimeError(
                    f"edit_row: 画面上没见到「参数编辑器」弹窗——指标可能没有"
                    f"添加成功，或编辑器被多余的回车关掉了（回车=默认按钮 确定）")
            raise RuntimeError(f"edit_row: 编辑器弹窗里找不到行标签 {label!r}"
                               f"（该变体没有这一行？）")
        time.sleep(bot._interval)

    lx1, ly1, lx2, ly2 = lab.bbox
    # 2) 组带：与分组标签同一套「标签列+对称递推」布局不变量（组底=2×标签
    #    中心−组顶）。曾用上/下邻标签的 bbox 边缘当边界——报告期这类高组的
    #    标签居中在组中部，币种的组带会从报告期标签下缘开始，把报告期组
    #    下半段（自定义行的年份/类型下拉）吞进去 → 找'人民币'点开了类型下拉
    bounds = dialog_group_bounds(items, box, lab)
    if bounds is not None:
        band_top, band_bot = bounds
    else:                                     # 标签不在最左列：退回邻标签边缘法
        col_above = [i for i in items
                     if abs(i.bbox[0] - lx1) <= 12 and i.bbox[3] < ly1]
        col_below = [i for i in items
                     if abs(i.bbox[0] - lx1) <= 12 and i.bbox[1] > ly2]
        band_top = max(i.bbox[3] for i in col_above) + 8 if col_above else ly1 - 140
        band_bot = min(i.bbox[1] for i in col_below) - 6 if col_below else ly2 + 420
    band = [i for i in items
            if i.bbox[0] > lx2 and band_top <= i.center[1] <= band_bot]

    # —— 逐值应用（值可为列表：复合组如 报告期=[年份, 报告类型]）——
    values = list(value) if isinstance(value, (list, tuple)) else [value]
    shape_used: dict = {}                     # 同形态计数：两个年份下拉按出现顺序配对
    for k, v in enumerate(values):
        if k > 0:                             # 上一个值改变了界面 → 重新快照组带
            items, (ox, oy) = _snapshot()
            box = find_dialog_box(items)
            if box is not None:
                items = [i for i in items
                         if box[0] <= i.center[0] <= box[2]
                         and box[1] <= i.center[1] <= box[3]]
            band = [i for i in items
                    if i.bbox[0] > lx2 and band_top <= i.center[1] <= band_bot]
        _apply_group_value(bot, label, str(v), band, (ox, oy), shape_used,
                           (ly1 + ly2) / 2, items)


def _value_shape(text: str):
    """值/显示值的「形态」：同枚举域的组合框显示值与目标值形态一致
    （'2025'↔'2026' 同为4位数字；'中报'↔'年报' 同为短中文）。"""
    n = normalize_text(text)
    if re.fullmatch(r"[\d./:\- ]+", n):
        return ("num", len(n))
    return ("txt", min(len(n), 6))


def _apply_group_value(bot, label, value, band, origin, shape_used: dict,
                       label_cy: float, all_items=None) -> None:
    """在组带内应用一个值：可见选项直接点 / 日期数值走输入框 /
    否则按形态匹配找组合框——点开后弹了下拉走「严格选+回读」，没弹下拉
    （**可编辑组合框**：点文字只进编辑态）走「全选替换键入」。
    all_items=整个对话框的 OCR 条目（判断下拉是否弹出的基线）。"""
    ox, oy = origin

    def _row_noise(t: str) -> bool:
        n = normalize_text(t)
        return len(n) < 2 and not re.search(r"[一-鿿]", n)

    # ① 值在组内可见：直接点。点完复查——若点的是组合框显示值（值==当前显示），
    #    点击会把下拉打开，需在下拉里再点一次同值把它收回去
    exact = [i for i in band if normalize_text(i.text) == normalize_text(value)]
    if not exact and re.search(r"[一-鿿]", normalize_text(value)):
        # ①' 单选网格被 OCR 合并成一行：按圆钮字符切段后——
        #   · 段落**精确等于**目标值（'○今年中报○去年中报' 选 去年中报）；
        #   · 或段落以目标值**开头**且后面还跟着别的选项（圆钮被 OCR 丢掉的
        #     两列合并行：'昨天上年末' 选 昨天、'○今天上月末' 选 今天——
        #     真实事故：截止日期='昨天' 因行里没读出 ○ 而三路全空）。
        # 只认前缀不认后缀/中缀：'中报' 是 '去年中报' 的后缀，后缀匹配会点错
        # 单选（报告期的 中报 应走 ③ 的类型下拉）；数字形值不进此分支
        # （'2025' 会前缀命中日期输入 '2025-04-03'）。新模块单选是独立条目，
        # 走上面的精确命中
        vn0 = normalize_text(value)
        vraw = str(value).strip()
        for i in band:
            x1, _y1, x2, _y2 = i.bbox
            cw = (x2 - x1) / max(1, len(i.text))
            # 精确段落只认**含圆钮的行**（无圆钮行的独立段落可能是组合框
            # 显示值——' 一季' 值==显示时须走 ③ 的点开收回，不能当单选点）
            has_circle = bool(re.search(r"[○◎●⊙]", i.text))
            for m in re.finditer(r"[^○◎●⊙\s]+", i.text):
                seg = normalize_text(m.group())
                if has_circle and seg == vn0:
                    s0, e0 = m.start(), m.end()
                elif seg.startswith(vn0) and len(seg) - len(vn0) >= 2:
                    s0, e0 = m.start(), m.start() + len(vraw)
                else:
                    continue
                cx = int(x1 + cw * (s0 + e0) / 2)
                bot._do_click((cx + ox, i.center[1] + oy))
                print(f"  ✓ {label}: 点选单选 {value!r}"
                      f"（合并行 {i.text!r} 内按字符占位定位）")
                return
    if exact:
        it = min(exact, key=lambda i: i.center[1])
        bot._do_click((it.center[0] + ox, it.center[1] + oy))
        time.sleep(0.35)
        try:
            fresh, (fx, fy) = bot._snapshot_items()
            pre = all_items if all_items is not None else band

            def _preexisting(j) -> bool:
                """该同值条目点击前就已在同一位置——是**下一组的同名选项**
                （交易日期/起始交易日期 都有'3月前'，真实事故：复查把
                下一组的单选点了下去），不是点击弹开的下拉项。"""
                return any(normalize_text(k.text) == normalize_text(j.text)
                           and abs(k.center[0] + ox - (j.center[0] + fx)) < 12
                           and abs(k.center[1] + oy - (j.center[1] + fy)) < 12
                           for k in pre)

            below = [j for j in fresh
                     if normalize_text(j.text) == normalize_text(value)
                     and j.center[1] + fy > it.center[1] + oy + 8
                     and abs(j.center[0] + fx - (it.center[0] + ox)) < 120
                     and not _preexisting(j)]
            if below:                          # 下拉被点开了：选同值收回
                jt = min(below, key=lambda j: j.center[1])
                bot._do_click((jt.center[0] + fx, jt.center[1] + fy))
        except Exception:
            pass
        print(f"  ✓ {label}: 点选 {value!r}")
        return

    # ② 日期/数值 且组内有输入框：自定义钮 → 输入框 → 全选替换键入
    inputs = [i for i in band
              if re.fullmatch(r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}", i.text.strip())
              or re.match(r"^请(选择|输入)", i.text.strip())]
    if inputs and re.fullmatch(r"[0-9][\d\-/.: ]*", value) \
            and re.search(r"[-/.]", value):    # 带分隔符=日期样；纯 '2025' 是年份下拉
        it = max(inputs, key=lambda i: i.center[1])      # 输入行在组的最下方
        x1, cy = it.bbox[0], it.center[1]
        dpi_r = bot._engine._dpi_ratio(bot._win)
        rx0 = int(x1 - 26 * dpi_r) + ox
        bot._do_click((rx0, cy + oy))                          # 自定义日期单选钮
        time.sleep(0.3)
        bot._do_click((it.center[0] + ox, cy + oy))            # 输入框
        time.sleep(0.2)
        bot._driver.send_key("ctrl+a")                         # 全选替换（代替⊗清空）
        bot._driver.type_focused(value)
        # 提交=再点一次自定义单选钮（已是选中态，无副作用）：夺走输入框焦点
        # 即提交日期。不用回车——部分变体回车=默认按钮直接关框（区间每股股利
        # 事故）；也不用 Tab——焦点会落到确定按钮上，聚焦默认按钮被高亮渲染，
        # 按钮文字 OCR 读不出 → 收尾确定点击扑空（申购费率 20:37 事故，
        # 整窗 230 行无一含'确定'，而回车时代同一画面能读到）
        time.sleep(0.15)
        bot._do_click((rx0, cy + oy))
        print(f"  ✓ {label}: 键入 {value!r}")
        return

    # ③ 形态匹配组合框：组里与目标值同形态的显示值 = 同一枚举域的下拉
    #    （'2025'→显示'2026'的年份框；'中报'→显示'年报'的报告类型框）。
    #    数字型按等长匹配（年份/年份），文本型=纯中文词（'人民币'↔'原始币种'）。
    #    「像组合框」优先：旁边有箭头字符（OCR 成 '<'/'L' 的下拉箭头），或与
    #    数字型显示值同行（复合组的自定义行）——防止把单选选项文字当显示值。
    #    同形态多个（两个年份框）按出现顺序与本次的多个值一一配对
    vcat, vlen = _value_shape(value)
    vn = normalize_text(value)

    nums = [i for i in band if _value_shape(i.text)[0] == "num"]

    def _combo_score(it) -> int:
        """像组合框显示值的证据强度：3=旁有箭头字符（OCR 成 '<'/'L' 的下拉箭头）
        2=与数字型显示值同行（复合组的自定义行） 1=与组标签同行（简单组）"""
        if any(_row_noise(j.text) and abs(j.center[1] - it.center[1]) <= 10
               and 0 < j.bbox[0] - it.bbox[2] <= 260 for j in band):
            return 3
        if any(n is not it and abs(n.center[1] - it.center[1]) <= 10
               for n in nums):
            return 2
        if abs(it.center[1] - label_cy) <= 12:
            return 1
        return 0

    def _clean_core(t: str):
        """像「单个显示值」的干净实义内容（图标/箭头等噪声字符剥除后判定，
        OCR 常把下拉箭头并进显示值：' 一季'——真实事故：纯净判定
        误杀它，候选全灭直接报错）。单选行（含 ○◎ 圆钮字符）、包含目标值
        的合并行（'○今年中报○去年中报'⊃'中报'）、数字中文混排行不是显示值。
        返回 (实义文本, 是否混有噪声字符)；不是显示值返回 (None, False)。"""
        if re.search(r"[○◎●⊙]", t):
            return None, False
        n = normalize_text(t)
        if vn and vn in n and n != vn:
            return None, False
        core = re.sub(r"[^0-9a-z一-鿿./:\-]", "", n)
        noisy = len(core) < len(n)
        if vcat == "num":
            ok = bool(re.fullmatch(r"[\d./:\-]+", core)) and len(core) == vlen
        else:
            ok = bool(re.fullmatch(r"[一-鿿]{1,8}", core))
        return (core, noisy) if ok else (None, False)

    cands = []                                # (score, cx, cy, 显示文本)
    for i in band:
        if _row_noise(i.text) or dialog_button_text(i.text):
            continue
        core, noisy = _clean_core(i.text)
        if core is None:
            continue
        cx = i.center[0]
        if noisy:
            # 图标混在文本里：点行中心可能点到箭头/图标上——按字符占位
            # 估算实义段落中心（' 一季' → 点 '一季' 段）
            pat = re.compile(r"[一-鿿]+" if vcat == "txt" else r"[\d./:\-]+")
            runs = list(pat.finditer(i.text))
            if runs:
                x1, _y1, x2, _y2 = i.bbox
                cw = (x2 - x1) / max(1, len(i.text))
                cx = int(x1 + cw * (runs[0].start() + runs[-1].end()) / 2)
        cands.append((_combo_score(i), cx, i.center[1], core))
    if not any(s > 0 for s, *_ in cands):
        # OCR 行切分是非确定性的：自定义行有时被读成一行（'2024 ˅ 一季'），
        # 年份/类型显示值双双消失，单选行反以"与组标签同行"胜出（真实事故：
        # '中报' 点到 今年中报/去年中报 之间）。既含 4 位数字又含中文的行
        # = 复合组自定义行本身，其中与目标同形态的段落就是显示值
        # （按字符占位估算段落中心，点开下拉后仍走严格文字定位兜底）
        pat = re.compile(r"[一-鿿]{1,8}" if vcat == "txt" else r"\d{4}")
        for i in band:
            t = i.text
            if re.search(r"[○◎●⊙]", t) \
                    or not (re.search(r"\d{4}", t) and re.search(r"[一-鿿]", t)):
                continue
            x1, _y1, x2, _y2 = i.bbox
            cw = (x2 - x1) / max(1, len(t))
            for m in pat.finditer(t):
                if vcat == "num" and len(m.group()) != vlen:
                    continue
                cx = int(x1 + cw * (m.start() + m.end()) / 2)
                cands.append((2, cx, i.center[1], m.group()))
    cands.sort(key=lambda c: (-c[0], c[2], c[1]))
    idx = shape_used.get((vcat, vlen), 0)
    shape_used[(vcat, vlen)] = idx + 1
    if cands and vcat == "txt" and len(cands) > 1 and cands[0][0] == 0:
        cands = []            # 多个文本候选且没有一个像组合框：宁可报错不点单选
    if cands:
        _score, cx0, cy0, disp_text = cands[min(idx, len(cands) - 1)]
        dx0, dy0 = cx0 + ox, cy0 + oy

        pre_items = all_items if all_items is not None else band

        def _dropdown_opened(fresh, fx, fy) -> bool:
            """显示值下方是否出现**点击前不存在**的文本条目=下拉弹开了。
            不能数条目总量：下拉会**盖住**下方原有的行（盖三行露两项，
            总量反而变少）——真实事故：收费类型的标准下拉被误判成
            可编辑组合框，键入 '后端' 无效报错。"""
            for j in fresh:
                jx, jy = j.center[0] + fx, j.center[1] + fy
                if not (abs(jx - dx0) < 160 and dy0 + 8 < jy <= dy0 + 260):
                    continue
                if not any(normalize_text(k.text) == normalize_text(j.text)
                           and abs(k.center[0] + ox - jx) < 12
                           and abs(k.center[1] + oy - jy) < 12
                           for k in pre_items):
                    return True
            return False

        # 点显示值：真下拉弹选项，可编辑组合框（币种）只进编辑态。**轮询**判定
        # 弹没弹——下拉渲染有快有慢（冷启动/首次交互更慢），单次快照会抢在渲染前
        # 误判"没弹下拉"，对年份/报告类型这类**真下拉不可键入**的控件键入无效、
        # 静默留旧值（真实事故 20260722：同一 150% 环境上午冷启动误判成可编辑框
        # 键入 '2025' 无效、留 '2026'，下午下拉秒开就正常）。首轮命中即返回，
        # 不给正常路径加延迟。
        def _wait_dropdown() -> bool:
            for _k in range(3):               # 首轮 + 2 轮重试，覆盖 ~1.2s 慢渲染
                time.sleep(0.4)
                fr, (frx, fry) = bot._snapshot_items()
                if _dropdown_opened(fr, frx, fry):
                    return True
            return False

        bot._do_click((dx0, dy0))
        opened = _wait_dropdown()
        if not opened and vcat == "num":
            # 数字型（年份）真下拉不可键入。轮询没抓到多半是渲染慢/冷启动 →
            # 再点一次重开并轮询；仍无则报错——绝不对真下拉键入年份、也不静默留旧值
            bot._do_click((dx0, dy0))
            if not _wait_dropdown():
                raise RuntimeError(
                    f"edit_row: {label!r} 的年份下拉（原显示 {disp_text!r}）两次点击都"
                    f"未弹出，无法选 {value!r}——渲染太慢或控件形态特殊，请检查录制")
            opened = True
        elif not opened:
            # 非数字值轮询后仍无下拉 = 可编辑组合框（币种：点显示文字只进编辑态，
            # 点右侧展开图标才弹下拉）→ 全选替换键入。键击而非粘贴：拼音联想
            # （'renmbi '→人民币）要逐键才触发
            bot._driver.send_key("ctrl+a")
            bot._driver.type_focused(value)
            bot._driver.send_key("enter")
            time.sleep(0.5)
            fresh2, (gx, gy) = bot._snapshot_items()
            shown = [normalize_text(j.text) for j in fresh2
                     if abs(j.center[0] + gx - dx0) < 120
                     and abs(j.center[1] + gy - dy0) < 14]
            took = (any(vn in t for t in shown) if re.search(r"[一-鿿]", vn)
                    else any(vn == t for t in shown))
            if not took and shown and all(t == normalize_text(disp_text) for t in shown) \
                    and vn != normalize_text(disp_text):
                # 键入后显示值原样没变 = 其实是没及时渲染的真下拉（而非可编辑框）→
                # 重开当下拉严格选，不再静默留旧值
                print(f"  · {label}: 键入 {value!r} 显示值未变（仍 {disp_text!r}）→ "
                      f"疑为渲染慢的真下拉，改按下拉重开严格选")
                bot._do_click((dx0, dy0))
                if not _wait_dropdown():
                    raise RuntimeError(
                        f"edit_row: {label!r} 键入 {value!r} 未生效、重开也未弹下拉——"
                        f"控件形态特殊或渲染过慢，请检查")
                opened = True                 # 落到下面下拉严格选
            elif re.search(r"[一-鿿]", vn) and not took:
                raise RuntimeError(
                    f"edit_row: {label!r} 可编辑组合框键入 {value!r} 后显示位置"
                    f"未出现该值（现为 {shown[:3]}）——键入可能未生效")
            else:                             # 拼音/映射值：显示值已变（弱校验通过）
                print(f"  ✓ {label}: 键入 {value!r}（可编辑组合框，原显示 {disp_text!r}）")
                return
        # 下拉已弹出（首次/重开）：严格找目标值点它 + 回读校验
        l, t, r, b = bot._driver.window_rect(bot._win)
        w, h = max(1, r - l), max(1, b - t)
        kw2 = {"ocr": value,
               "rel": (round((dx0 - l) / w, 4), round((dy0 + 40 - t) / h, 4))}
        hit = bot._resolve_text_strict(kw2)
        bot._do_click(hit.point)
        disp_rel = (round((dx0 - l) / w, 4), round((dy0 - t) / h, 4))
        bot._verify_selection(value, disp_rel, kw2)
        print(f"  ✓ {label}: 组合框（原显示 {disp_text!r}）已改为 {value!r}")
        return

    raise RuntimeError(
        f"edit_row: {label!r} 组内可视范围找不到 {value!r}，不像可键入日期，"
        f"也没有同形态的组合框显示值——检查参数值或该编辑器变体。"
        f"现场：组内={[i.text for i in band][:14]}")
