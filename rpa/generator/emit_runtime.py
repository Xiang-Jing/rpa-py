"""emit_runtime：把 recording.json 生成「运行时库」脚本。

特点：一行一步、可读、所有锚点都传给 rpa.runtime.Bot，由运行时多级定位择优
（UIA→文本→图像→OCR→坐标）。需配合 P5 的 rpa.runtime.Bot 才能运行。
P7：input/select 的值自动提成 run_once() 形参；配套 params.json（列表，
每个元素一组参数）逐组执行，失败隔离不中断后续组。
"""
from __future__ import annotations

from rpa.generator.normalize import normalize
from rpa.generator.parameterize import plan_params
from rpa.generator.util import (
    clamp_wait_ms, entry_window_ref, has_real_rel, is_activatable, label_of,
    rel_of, runtime_kwargs, raw_of, synth_entry_window, title_to_regex, winkey,
)
from rpa.model import Session

_DOC = '''"""自动生成（运行时库版）—— 简洁、可读、可参数化；多级定位与等待/重试封装在 rpa.runtime。
来源 recording: {sid}
目标应用: {proc}
参数: 改同目录 {pfile} —— JSON 列表，每个元素一组参数；追加元素即批量执行。
     输入类参数的值也可以是**列表**（如 "stock_code": ["688697", "600519"]）：
     该输入步骤会逐个「键入+回车」，实现单流程内的批量录入。
     选项参数（下拉/列表里点的选项，如 year）已在 JSON 模板里：改值即换选项，
     回放严格按新文字定位（可视区没有会自动滚动翻找），点完回读选择框位置校验，
     失败报错而不是点回旧位置。其余 run_once 签名里的可选参数（pick_N 等）默认
     不在 JSON 里，需要时加同名键即可换点击目标。
"""
'''

_DOC_NOPARAM = '''"""自动生成（运行时库版）—— 简洁、可读；多级定位与等待/重试封装在 rpa.runtime。
来源 recording: {sid}
目标应用: {proc}
"""
'''

# 参数装载：JSON 列表逐组执行；无文件则按录制默认值跑一遍（不用 .format，避免花括号转义）
_LOAD_PARAMS = '''

def load_params():
    if PARAMS_FILE.exists():
        rows = json.loads(PARAMS_FILE.read_text(encoding="utf-8"))
        if isinstance(rows, dict):
            rows = [rows]
        if rows:
            return rows
    return [{}]                     # 无参数文件：按录制时的默认值跑一遍


def _vals(v):
    """参数值可为单值或列表：列表 = 该输入步骤逐个键入（如批量证券代码）。"""
    return list(v) if isinstance(v, (list, tuple)) else [v]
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

_BOOTSTRAP = '''import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _p in HERE.parents:
    if (_p / "rpa").is_dir():
        if str(_p) not in sys.path:
            sys.path.insert(0, str(_p))
        break

'''


def _activate(win) -> str:
    tr = (win.title_re or (title_to_regex(win.title) if win.title else None)) if win else None
    if tr:
        return f"    bot.activate(title_re={tr!r}, class_name={win.class_name!r})"
    cls = win.class_name if win else None
    return f"    bot.activate(class_name={cls!r})"


def emit_runtime(session: Session, rec_dir: str | None = None) -> str:
    """rec_dir：录制目录（建议传绝对路径——生成脚本可能从任意工作目录运行，
    相对路径会让图像模板/分辨率适配静默失效）。缺省用仓库相对路径（兼容旧行为）。"""
    steps = normalize(session)
    # 结构化路径：识别出「重复指标块」→ 业务参数驱动脚本（入口/代码/指标列表）
    from rpa.generator.structure import analyze
    plan_s = analyze(steps)
    if plan_s is not None:
        from rpa.generator.emit_structured import emit_structured
        return emit_structured(session, plan_s, rec_dir=rec_dir)
    plan = plan_params(steps)
    body: list[str] = []
    cur = None
    last_click_rel = None          # 上一个点击步的 rel：选项点击的后验参照（组合框位置）

    # 参数化输入 + 紧跟的提交键（enter/tab）→ 折叠成批量循环：参数给列表时逐个键入
    folds: dict[int, object] = {}
    skip_keys: set[int] = set()
    for j, s in enumerate(steps):
        if (s.action == "input" and plan.by_step.get(id(s))
                and j + 1 < len(steps) and steps[j + 1].action == "key"
                and (steps[j + 1].value or "").lower() in ("enter", "return", "tab")):
            folds[id(s)] = steps[j + 1]
            skip_keys.add(id(steps[j + 1]))

    entry = entry_window_ref(steps) or synth_entry_window(session)   # 入口先激活主窗口
    if entry is not None:
        body.append(_activate(entry))
        cur = winkey(entry)

    for s in steps:
        if id(s) in skip_keys:              # 已折叠进输入循环的提交键
            continue
        win = s.target.window if s.target else None

        ms = clamp_wait_ms(s.t_offset_ms)   # 按录制真实间隔等待（待选/加载出来再走下一步）
        if ms:
            body.append(f"    bot.wait({ms})")

        if s.action == "window_activate":
            # 瞬态无标题浮层不 activate；已在该窗口也不重复 activate
            if is_activatable(win) and winkey(win) != cur:
                body.append(_activate(win))
                cur = winkey(win)
            continue

        if win and is_activatable(win) and winkey(win) != cur:
            body.append(_activate(win))
            cur = winkey(win)

        if s.action in ("click", "right_click", "double_click"):
            fn = {"click": "click", "right_click": "right_click",
                  "double_click": "double_click"}[s.action]
            pname = plan.by_step.get(id(s))          # 命中文字锚点的点击 → 可选参数
            kw = runtime_kwargs(s.target, ocr_param=pname,
                                anchor=(s.anchor_shot, s.anchor_click))
            # 选项点击的后验参照：上一个点击步（通常就是打开下拉的组合框）的位置。
            # 参数被改时，回放点完会回读该位置附近是否出现新值，没出现重试/报错。
            if pname and getattr(s, "option_click", None) and last_click_rel:
                kw += f", verify_rel=({last_click_rel[0]}, {last_click_rel[1]})"
            note = f"  # [{s.index}] {label_of(s)}" + \
                   (f"  ← 可选参数 {pname}（改它=点别的文字）" if pname else "")
            body.append(f"    bot.{fn}({kw}){note}")
            if has_real_rel(s.target):
                last_click_rel = rel_of(s.target)
        elif s.action == "input":
            kw = runtime_kwargs(s.target)
            pname = plan.by_step.get(id(s))
            if pname:
                # 批量输入：参数给列表时逐个「键入(+提交键)」；单值行为不变
                body.append(f"    for _v in _vals({pname}):"
                            f"  # [{s.index}] ← 参数 {pname}（列表=逐个键入）")
                body.append(f"        bot.type(_v{', ' + kw if kw else ''})")
                k = folds.get(id(s))
                if k is not None:
                    kms = clamp_wait_ms(k.t_offset_ms)
                    if kms:
                        body.append(f"        bot.wait({kms})")
                    body.append(f"        bot.key({k.value!r})  # [{k.index}]")
            else:
                body.append(f"    bot.type({s.value!r}{', ' + kw if kw else ''})  # [{s.index}]")
        elif s.action == "select":
            # 下拉选择：不带录制值的 ocr/image 锚点——回放用参数值文本在下拉弹窗里定位
            kw = runtime_kwargs(s.target, for_select=True)
            if has_real_rel(s.target):
                rx, ry = rel_of(s.target)      # select 的 target=组合框本身 → 后验参照
                kw += f"{', ' if kw else ''}verify_rel=({rx}, {ry})"
            pname = plan.by_step.get(id(s))
            val = pname if pname else repr(s.value or "")
            note = f"  # [{s.index}] ← 参数 {pname}" if pname else f"  # [{s.index}]"
            body.append(f"    bot.select({val}{', ' + kw if kw else ''}){note}")
        elif s.action == "key":
            body.append(f"    bot.key({s.value!r})  # [{s.index}]")
        elif s.action == "hotkey":
            body.append(f"    bot.hotkey({s.value!r})  # [{s.index}]")
        elif s.action == "scroll":
            clicks = (s.scroll.clicks or 1) if s.scroll else 1
            sign = -1 if (s.scroll and (s.scroll.dy or 0) < 0) else 1
            raw = raw_of(s.target)
            if raw:
                body.append(f"    bot.scroll({sign * clicks}, {raw[0]}, {raw[1]})  # [{s.index}]")
            else:
                body.append(f"    bot.scroll({sign * clicks})  # [{s.index}]")
        elif s.action == "wait":
            body.append(f"    bot.wait({s.ms or 500})  # [{s.index}]")

    if not body:
        body = ["    pass"]

    app = session.target_app
    proc = app.process if app else None
    rec = rec_dir
    pfile = "params.json"

    parts: list[str] = []
    if plan.names:
        parts.append(_DOC.format(sid=session.session_id, proc=proc, pfile=pfile))
        parts.append("import json\n")
        parts.append(_BOOTSTRAP)
        parts.append("from rpa.runtime import Bot\n\n")
        parts.append(f"PARAMS_FILE = Path(__file__).with_name({pfile!r})\n")
        parts.append('RECORDING_DIR = Path(__file__).with_name("recordings")\n')
        parts.append(_LOAD_PARAMS)
        sig = ", ".join(f"{n}={plan.defaults[n]!r}" for n in plan.names)
        parts.append(f"\n\ndef run_once({sig}):\n")
    else:
        parts.append(_DOC_NOPARAM.format(sid=session.session_id, proc=proc))
        parts.append(_BOOTSTRAP)
        parts.append("from rpa.runtime import Bot\n")
        parts.append('RECORDING_DIR = Path(__file__).with_name("recordings")\n')
        parts.append("\n\ndef run():\n")
    rec_expr = repr(rec) if rec else "str(RECORDING_DIR)"
    parts.append(f"    bot = Bot(process={proc!r}, recording_dir={rec_expr})\n")
    parts.append("\n".join(body))
    if plan.names:
        parts.append(_RUN_LOOP)
    parts.append(_FOOTER)
    return "".join(parts)
