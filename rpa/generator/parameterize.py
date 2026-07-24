"""P7 参数化：自动识别录制里「可替换的值」→ 参数化脚本 + 参数 JSON（stdlib only）。

识别对象：
- input / select 步骤的 value —— 回放时最可能想换掉的东西，进 params 模板；
- **选项点击**（step.option_click=True，富化时判定「点中的文字是纵向对齐列的
  一员」= 下拉/列表/菜单/单选列成员）—— 提成参数且**进 params 模板**：改值即
  换选项（换下拉选项/勾别的行），回放严格按新文字定位。开下拉/按钮/标签等
  非选项点击（option_click=False）不再生成参数，避免 pick_N 泛滥。
- 旧录制（option_click=None，未重富化）沿用旧行为：带文字锚点的点击一律提成
  「可选参数」pick_N（不进模板）；跑一次 `rpa enrich` 即升级为新判定。

命名：能按模式识别的给语义名（stock_code / year / date），其余 text_N / choice_N /
     pick_N；同名不同值自动加序号（stock_code_2），同值复用同一参数。
参数文件：JSON **列表**，每个元素是一组参数(dict)——
     单组 = 列表里 1 个元素；批量 = 追加多个元素，脚本逐组执行且失败隔离。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional

# 语义命名模式（从上到下先匹配先得）
_SEMANTIC = [
    ("stock_code", re.compile(r"^\d{6}(\.(SH|SZ|BJ|HK))?$", re.I)),
    ("date", re.compile(r"^\d{4}[-/.]\d{1,2}[-/.]\d{1,2}$")),
    ("year", re.compile(r"^(19|20)\d{2}$")),
]


@dataclass
class ParamPlan:
    names: list = field(default_factory=list)      # 参数名（按首次出现顺序）
    defaults: dict = field(default_factory=dict)   # 参数名 → 录制时的值
    by_step: dict = field(default_factory=dict)    # id(step) → 参数名
    optional: set = field(default_factory=set)     # 仅点击类使用的参数：不进 params 模板


def _base_name(value: str, generic_base: str) -> tuple[str, bool]:
    """返回 (基础名, 是否通用名)。通用名(text/choice/pick)始终带序号。"""
    for name, pat in _SEMANTIC:
        if pat.match(value):
            return name, False
    return generic_base, True


def _click_ocr_text(s) -> Optional[str]:
    """点击类步骤的文字锚点（回放点击目标的语义）。"""
    if s.action not in ("click", "double_click", "right_click") or not s.target:
        return None
    for lo in s.target.locators:
        if lo.kind == "ocr" and lo.text and lo.text.strip():
            return lo.text.strip()
    return None


def plan_params(steps) -> ParamPlan:
    """扫描（已 normalize 的）步骤，产出参数计划。"""
    plan = ParamPlan()
    by_value: dict = {}      # (基础名, 值) → 已分配参数名：同值复用同参
    counters: dict = {}

    def assign(s, value: str, generic_base: str, dedup: bool = True) -> str:
        base, generic = _base_name(value, generic_base)
        key = (base, value)
        if dedup and key in by_value:
            plan.by_step[id(s)] = by_value[key]
            return by_value[key]
        counters[base] = counters.get(base, 0) + 1
        n = counters[base]
        name = f"{base}_{n}" if (generic or n > 1) else base
        by_value[key] = name
        plan.names.append(name)
        plan.defaults[name] = value
        plan.by_step[id(s)] = name
        return name

    required: set = set()
    for s in steps:                      # 先扫 input/select：进 params 模板，同值复用
        if s.action in ("input", "select") and s.value:
            required.add(assign(s, s.value, "choice" if s.action == "select" else "text"))
    for s in steps:                      # 再扫点击文字：仅「选项点击」参数化
        text = _click_ocr_text(s)
        if not text:
            continue
        opt = getattr(s, "option_click", None)
        if opt is False:                 # 富化判定为非选项（开下拉/按钮/标签）：不参数化
            continue
        # 点击参数**每步独立**（dedup=False）：组合框显示值与下拉选项文字常常相同，
        # 共用参数会「一改全改」——覆盖选项文字时把点组合框那步也改了，必失败
        name = assign(s, text, "pick", dedup=False)
        if opt is True:                  # 确认是选项：进 params 模板（就是要换的值）
            required.add(name)
    plan.optional = {n for n in plan.names if n not in required}
    return plan


def params_rows(session) -> list | None:
    """给 CLI 用：本次录制的参数模板（列表里 1 组默认值）。

    只含 input/select 参数；点击类可选参数(pick_N 等)不进模板——需要换点击目标时
    在 JSON 里手动加同名键（参数名见生成脚本 run_once 签名）。无参数返回 None。
    """
    from rpa.generator.normalize import normalize
    steps = normalize(session)
    from rpa.generator.structure import analyze
    plan_s = analyze(steps)
    if plan_s is not None:                    # 结构化录制：业务参数模板
        from rpa.generator.emit_structured import structured_params_rows
        return structured_params_rows(plan_s)
    plan = plan_params(steps)
    rows = {n: plan.defaults[n] for n in plan.names if n not in plan.optional}
    if not rows:
        return None
    return [rows]
