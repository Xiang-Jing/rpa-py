"""emit_structured：识别出「指标块」结构的录制 → 业务参数驱动的脚本。

生成物形态（与线性 run.py 的差异）：
- run_once(entry, codes, indicators)：入口命令 / 代码列表 / 指标列表三个业务参数；
- 参数编辑器操作**完全通用**：apply_editor 按 params 键序逐行 bot.edit_row
  （键=行标签，实时 OCR 定位；值可为列表——复合组如 报告期=["2025","年报"]），
  最后点确定。没有按种类分发的定制方法，编辑器种类/变体无关；
- add_indicator 复刻「点搜索框→键入查询→回车选中」手势后调 apply_editor；
- params.json 模板即业务 JSON：
  [{"entry": "...", "codes": [...],
    "indicators": [{"name": "...", "query": "...", "params": {"收费类型": "前端"}}]}]
"""
from __future__ import annotations

from rpa.generator.structure import FlowPlan
from rpa.generator.util import (
    clamp_wait_ms, entry_window_ref, has_real_rel, is_activatable, label_of,
    rel_of, runtime_kwargs, synth_entry_window, title_to_regex,
)

_DOC = '''"""自动生成（结构化版）—— 业务参数驱动：入口 / 代码列表 / 指标列表。
来源 recording: {sid}
目标应用: {proc}
参数: 改同目录 params.json —— JSON 列表，每个元素一组参数，逐组执行：
  [{{"entry": "{entry}",
    "codes": ["代码1", "代码2", ...],
    "indicators": [
      {{"name": "指标名(仅日志)", "query": "搜索词",
        "params": {{{params_demo}}} }},
      ...
    ]}}]
- indicators 数量/顺序随意；params 的键=编辑器**行标签**（收费类型/交易日期/
  报告期…），按键序逐行操作后点确定——编辑器种类/变体无关，找不到标签或
  选项会明确报错，不会乱点。
- 值可为**列表**：复合组按序应用，如 "报告期": ["2025", "年报"]（年份下拉
  选 2025，报告类型下拉选 年报）。
- params 为空/缺省 = 该指标没有参数编辑器（添加后不弹框）。
- 无 params.json 时按录制原样回放（RECORDED_INDICATORS）。
"""
'''

_HELPERS = '''

def load_params():
    if PARAMS_FILE.exists():
        rows = json.loads(PARAMS_FILE.read_text(encoding="utf-8"))
        if isinstance(rows, dict):
            rows = [rows]
        if rows:
            return rows
    return [{}]                     # 无参数文件：按录制时的默认值跑一遍


def _vals(v):
    """参数值可为单值或列表：列表 = 逐个「键入+回车」。"""
    return list(v) if isinstance(v, (list, tuple)) else [v]
'''

_RUN = '''

def run():
    rows = load_params()
    fails = []
    for i, row in enumerate(rows, 1):
        print(f"=== [{i}/{len(rows)}] 参数组 {i} ===")
        try:
            run_once(**{k: row[k] for k in ("entry", "codes", "indicators") if k in row})
        except Exception as e:
            print(f"!!! 第 {i} 组失败: {e!r}")
            fails.append(i)
    print(f"完成: {len(rows) - len(fails)} 成功 / {len(fails)} 失败"
          + (f"(第 {fails} 组)" if fails else ""))


if __name__ == "__main__":
    run()
'''

_BOOTSTRAP = '''import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in HERE.parents:
    if (_p / "rpa").is_dir():
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
        break

from rpa.runtime import Bot

PARAMS_FILE = Path(__file__).with_name("params.json")
RECORDING_DIR = Path(__file__).with_name("recordings")
'''


def _emit_click(s, body, indent, ocr_expr=None, verify_rel=None) -> None:
    ms = clamp_wait_ms(s.t_offset_ms)
    if ms:
        body.append(f"{indent}bot.wait({ms})")
    fn = {"click": "click", "right_click": "right_click",
          "double_click": "double_click"}[s.action]
    kw = runtime_kwargs(s.target, ocr_param=ocr_expr,
                        anchor=(s.anchor_shot, s.anchor_click))
    if verify_rel:
        kw += f", verify_rel=({verify_rel[0]}, {verify_rel[1]})"
    body.append(f"{indent}bot.{fn}({kw})  # [{s.index}] {label_of(s)}")


def _emit_input(s, following, body, indent, value_expr=None) -> None:
    """输入步 + 紧跟的提交键折叠成批量循环。返回被吸收的 key 步集合。"""
    ms = clamp_wait_ms(s.t_offset_ms)
    if ms:
        body.append(f"{indent}bot.wait({ms})")
    kw = runtime_kwargs(s.target)
    expr = value_expr if value_expr is not None else repr(s.value)
    body.append(f"{indent}for _v in _vals({expr}):  # [{s.index}]")
    body.append(f"{indent}    bot.type(_v{', ' + kw if kw else ''})")
    if following is not None and following.action == "key" \
            and (following.value or "").lower() in ("enter", "return", "tab"):
        kms = clamp_wait_ms(following.t_offset_ms)
        if kms:
            body.append(f"{indent}    bot.wait({kms})")
        body.append(f"{indent}    bot.key({following.value!r})  # [{following.index}]")
        s._absorbed_key = following            # 调用方据此跳过


def _emit_seq(steps, body, indent, slot_by_step=None, skip=None) -> None:
    """按序发射一段步骤（click/input/key/scroll），输入自动折叠提交键。"""
    slot_by_step = slot_by_step or {}
    skip = skip or set()
    last_click_rel = None
    i = 0
    while i < len(steps):
        s = steps[i]
        if id(s) in skip:
            i += 1
            continue
        if s.action in ("click", "right_click", "double_click"):
            slot = slot_by_step.get(id(s))
            if slot is not None:
                expr = f"str(params.get({slot.key!r}, {slot.default!r}))"
                _emit_click(s, body, indent, ocr_expr=expr, verify_rel=last_click_rel)
            else:
                _emit_click(s, body, indent)
            if has_real_rel(s.target):
                last_click_rel = rel_of(s.target)
        elif s.action == "input":
            slot = slot_by_step.get(id(s))
            expr = f"params.get({slot.key!r}, {slot.default!r})" if slot else None
            nxt = steps[i + 1] if i + 1 < len(steps) else None
            _emit_input(s, nxt, body, indent, value_expr=expr)
            if getattr(s, "_absorbed_key", None) is nxt and nxt is not None:
                i += 1                          # 提交键已折叠进循环
        elif s.action == "key":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                body.append(f"{indent}bot.wait({ms})")
            body.append(f"{indent}bot.key({s.value!r})  # [{s.index}]")
        elif s.action == "hotkey":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                body.append(f"{indent}bot.wait({ms})")
            body.append(f"{indent}bot.hotkey({s.value!r})  # [{s.index}]")
        elif s.action == "scroll":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                body.append(f"{indent}bot.wait({ms})")
            clicks = (s.scroll.clicks or 1) if s.scroll else 1
            sign = -1 if (s.scroll and (s.scroll.dy or 0) < 0) else 1
            body.append(f"{indent}bot.scroll({sign * clicks})  # [{s.index}]")
        i += 1


def emit_structured(session, plan: FlowPlan, rec_dir=None) -> str:
    app = session.target_app
    proc = app.process if app else None
    entry_default = plan.entry_step.value if plan.entry_step else ""
    codes_default = [s.value for s in plan.codes_steps]

    # —— 通用编辑器操作：按 params 键序逐行 edit_row + 录制的确定收尾 ——
    # 模板取**第一个识别出参数的块**（其 body 必含编辑器交互+确定收尾）——
    # 允许空参数指标后，blocks[0] 可能是无编辑器的块（body 空），不能拿它做模板。
    # analyze 已保证 any(b.slots)，故此处必有值。
    tpl0 = next((b for b in plan.blocks if b.slots), plan.blocks[0])
    apply_lines = [
        "\n\ndef apply_editor(bot, params):",
        '    """参数编辑器通用操作：按 params 键序逐行 bot.edit_row（键=行标签，\n'
        '    实时 OCR 定位；值可为列表——复合组如 报告期=["2025","年报"]），\n'
        '    最后点确定。编辑器种类/变体无关。"""',
    ]
    first_ms = clamp_wait_ms(tpl0.body[0].t_offset_ms)
    if first_ms:
        apply_lines.append(f"    bot.wait({first_ms})")         # 等编辑器弹出
    apply_lines.append("    for _k, _v in params.items():")
    apply_lines.append("        bot.edit_row(_k, _v)")
    closer = tpl0.body[-1]
    if closer.action == "click":                                # 录制的 确定（文字稳定）
        _emit_click(closer, apply_lines, "    ")
    else:
        # 录制里对话框是用**回车**提交的（没有确定点击可复刻）。不能回放回车：
        # "回车=默认按钮"只在部分变体成立，别的变体日期/组合控件会把它吞掉。
        # 合成语义确定：纯 OCR 找按钮（对话框按钮唯一精确命中豁免环境比对，
        # 变体/模块无关），语义与录制的回车提交等价
        w = next((s.target.window for s in reversed(tpl0.body)
                  if s.target and s.target.window
                  and s.target.window.class_name), None)
        wc = f", win_class={w.class_name!r}" if w is not None else ""
        apply_lines.append(f"    bot.click(ocr='确定'{wc})"
                           f"  # 录制以回车提交 → 合成确定点击")

    # —— add_indicator（手势=模板块；所有块手势同构，用有参数的那个更稳） ——
    tpl = tpl0
    add_lines = ["\n\ndef add_indicator(bot, query=None, params=None, name=None, **_extra):",
                 '    """添加一个指标：搜索→回车选中→（有 params 时）操作参数编辑器。"""',
                 "    query = query or name",
                 "    if not query:",
                 "        raise RuntimeError('indicator 缺少 query/name')",
                 "    print(f'—— 指标: {name or query} ——')"]
    gesture = list(tpl.gesture)
    # 手势发射：查询输入用 query 变量
    i = 0
    while i < len(gesture):
        s = gesture[i]
        if s.action in ("click", "right_click", "double_click"):
            _emit_click(s, add_lines, "    ")
        elif s.action == "input":
            nxt = gesture[i + 1] if i + 1 < len(gesture) else None
            _emit_input(s, nxt, add_lines, "    ",
                        value_expr="query" if s is tpl.query_step else None)
            if getattr(s, "_absorbed_key", None) is nxt and nxt is not None:
                i += 1
        elif s.action == "key":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                add_lines.append(f"    bot.wait({ms})")
            if (s.value or "").lower() in ("enter", "return"):
                # 选中搜索结果的回车：有的指标第一个回车就已添加并弹出编辑器，
                # 再回车会把编辑器关掉——见到弹窗就跳过
                add_lines.append(f"    bot.key_unless({s.value!r}, "
                                 f"seen='参数编辑器')  # [{s.index}]")
            else:
                add_lines.append(f"    bot.key({s.value!r})  # [{s.index}]")
        elif s.action == "hotkey":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                add_lines.append(f"    bot.wait({ms})")
            add_lines.append(f"    bot.hotkey({s.value!r})  # [{s.index}]")
        i += 1
    add_lines.append("    if params:")
    add_lines.append("        apply_editor(bot, params)")

    # —— run_once：入口段（entry/codes 参数化）→ 指标循环 → 收尾 ——
    ro = [f"\n\ndef run_once(entry={entry_default!r}, codes=None, indicators=None):"]
    rec_expr = repr(rec_dir) if rec_dir else "str(RECORDING_DIR)"
    ro.append(f"    bot = Bot(process={proc!r}, recording_dir={rec_expr})")
    win = entry_window_ref(plan.prefix) or synth_entry_window(session)
    if win is not None:
        tr = (win.title_re or (title_to_regex(win.title) if win.title else None))
        if tr:
            ro.append(f"    bot.activate(title_re={tr!r}, class_name={win.class_name!r})")
        else:
            ro.append(f"    bot.activate(class_name={win.class_name!r})")

    codes_set = {id(s) for s in plan.codes_steps}
    emitted_codes = False
    i = 0
    prefix = [s for s in plan.prefix if s.action != "window_activate"]
    while i < len(prefix):
        s = prefix[i]
        if s.action == "input" and id(s) in codes_set:
            if not emitted_codes:
                first = plan.codes_steps[0]
                ms = clamp_wait_ms(first.t_offset_ms)
                if ms:
                    ro.append(f"    bot.wait({ms})")
                kw = runtime_kwargs(first.target)
                dft = ", ".join(repr(v) for v in codes_default)
                ro.append(f"    for _c in _vals(codes if codes is not None else [{dft}]):")
                ro.append(f"        bot.type(_c{', ' + kw if kw else ''})")
                nxt = prefix[i + 1] if i + 1 < len(prefix) else None
                if nxt is not None and nxt.action == "key":
                    kms = clamp_wait_ms(nxt.t_offset_ms)
                    if kms:
                        ro.append(f"        bot.wait({kms})")
                    ro.append(f"        bot.key({nxt.value!r})")
                emitted_codes = True
            # 跳过本代码输入及其提交键
            if i + 1 < len(prefix) and prefix[i + 1].action == "key":
                i += 1
        elif s.action == "input" and s is plan.entry_step:
            nxt = prefix[i + 1] if i + 1 < len(prefix) else None
            _emit_input(s, nxt, ro, "    ", value_expr="entry")
            if getattr(s, "_absorbed_key", None) is nxt and nxt is not None:
                i += 1
        elif s.action in ("click", "right_click", "double_click"):
            _emit_click(s, ro, "    ")
        elif s.action == "key":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                ro.append(f"    bot.wait({ms})")
            ro.append(f"    bot.key({s.value!r})  # [{s.index}]")
        elif s.action == "hotkey":
            ms = clamp_wait_ms(s.t_offset_ms)
            if ms:
                ro.append(f"    bot.wait({ms})")
            ro.append(f"    bot.hotkey({s.value!r})  # [{s.index}]")
        i += 1

    ro.append("    for _ind in (indicators if indicators is not None"
              " else RECORDED_INDICATORS):")
    ro.append("        add_indicator(bot, **_ind)")
    if plan.suffix:
        _emit_seq([s for s in plan.suffix if s.action != "window_activate"], ro, "    ")

    # —— 录制默认的指标序列 ——
    rec_inds = []
    for b in plan.blocks:
        p = ", ".join(f"{sl.key!r}: {sl.default!r}" for sl in b.slots)
        rec_inds.append(f'    {{"query": {b.query_step.value!r}, "params": {{{p}}}}},')

    demo = ", ".join(f'"{k}": "..."' for k in plan.blocks[-1].kind) or '"行标签": "值"'
    parts = [_DOC.format(sid=session.session_id, proc=proc,
                         entry=entry_default, params_demo=demo),
             _BOOTSTRAP,
             "\nRECORDED_INDICATORS = [   # 录制时的指标序列（无 params.json 时按此回放）\n"
             + "\n".join(rec_inds) + "\n]\n",
             _HELPERS]
    parts.append("\n".join(apply_lines))
    parts.append("\n".join(add_lines))
    parts.append("\n".join(ro))
    parts.append(_RUN)
    return "".join(parts)


def structured_params_rows(plan: FlowPlan) -> list:
    """业务参数模板（params.json 内容）：录制值为默认。"""
    inds = []
    for b in plan.blocks:
        inds.append({"name": b.query_step.value, "query": b.query_step.value,
                     "params": {sl.key: sl.default for sl in b.slots}})
    row = {}
    if plan.entry_step is not None:
        row["entry"] = plan.entry_step.value
    if plan.codes_steps:
        row["codes"] = [s.value for s in plan.codes_steps]
    row["indicators"] = inds
    return [row]
