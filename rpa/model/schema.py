"""录制数据模型 —— recording.json 的契约（权威格式见 docs/DESIGN.md §12）。

stdlib-only（dataclasses + json），不依赖 pydantic：核心层零三方依赖，可在任意环境
直接运行/测试。加载使用宽容编解码（rpa.model._codec），未知字段保留到 .extra。

recording.json 是整个系统的「唯一事实源」：录制端写出它，生成端/回放端读它。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Optional

from rpa.model._codec import from_dict, to_dict

# 操作类型
ActionType = Literal[
    "window_activate", "click", "double_click", "right_click",
    "input", "key", "hotkey", "select", "scroll", "wait", "wait_window",
]
# 定位策略种类（按稳定性高→低）
LocatorKind = Literal[
    "uia_auto_id", "uia_props", "uia_path", "image", "ocr", "relative_coord",
]
Confidence = Literal["high", "medium", "low"]
MatchMode = Literal["eq", "contains", "regex"]


@dataclass
class NameMatch:
    """控件名匹配规则（精确/包含/正则，应对控件名漂移）。"""
    value: str
    match: MatchMode = "eq"


@dataclass
class WindowRef:
    """目标窗口标识。回放永远先定位窗口对象，再在窗口内定位控件。"""
    title: Optional[str] = None
    title_re: Optional[str] = None
    class_name: Optional[str] = None
    process: Optional[str] = None
    rect: Optional[list[int]] = None          # [left, top, right, bottom]
    dpi: Optional[int] = None


@dataclass
class ControlInfo:
    """录制时抓到的控件原始语义信息。"""
    name: Optional[str] = None
    control_type: Optional[str] = None
    auto_id: Optional[str] = None
    class_name: Optional[str] = None
    runtime_id: Optional[str] = None


@dataclass
class Locator:
    """单条定位候选。回放期按 locators 列表逐级尝试，命中即停。

    不同 kind 用到的字段不同，统一放在一个宽松模型里（字段大多可选）：
      uia_auto_id / uia_props / uia_path → window/auto_id/control_type/name/control_path
      image                              → template/scales/threshold
      ocr                                → text/match/offset
      relative_coord                     → rx/ry/dpi
    """
    kind: LocatorKind
    # —— UIA 系 ——
    window: Optional[str] = None
    auto_id: Optional[str] = None
    control_type: Optional[str] = None
    name: Optional[NameMatch] = None
    control_path: Optional[list[tuple[str, int]]] = None  # [(ControlType, index), ...]
    # —— 图像模板 ——
    template: Optional[str] = None
    scales: Optional[list[float]] = None
    threshold: Optional[float] = None
    # —— OCR 文本锚点 ——
    text: Optional[str] = None
    match: Optional[MatchMode] = None
    offset: Optional[list[int]] = None        # 参照点 + 偏移 [dx, dy]
    offset_from: Optional[str] = None         # 偏移参照：left/right=文本 bbox 边缘中点，
                                              # None/center=文本中心（旧行为）。
                                              # 点击在文字旁的小控件（树形展开器/复选框）
                                              # 用最近边缘，避免 OCR 行合并导致中心漂移
    # —— 相对坐标 ——
    rx: Optional[float] = None                # 相对窗口客户区的归一化比例
    ry: Optional[float] = None
    dpi: Optional[int] = None


@dataclass
class Param:
    """可参数化标记（如把 688697.SH 抽成变量 stock_code）。"""
    is_param: bool = False
    name: Optional[str] = None
    pattern: Optional[str] = None


@dataclass
class Scroll:
    dx: int = 0
    dy: int = 0
    clicks: int = 0


@dataclass
class Target:
    """一步操作的目标：窗口 + 控件 + 有序定位候选 + 坐标兜底。"""
    window: Optional[WindowRef] = None
    control: Optional[ControlInfo] = None
    locators: list[Locator] = field(default_factory=list)
    raw_coord: Optional[list[int]] = None     # 屏幕绝对坐标，仅最终兜底
    confidence: Optional[Confidence] = None


@dataclass
class Step:
    """单步录制。字段为各 action 的并集，按需取用。"""
    index: int
    action: ActionType
    t_offset_ms: int = 0          # 相对上一步的时间间隔
    target: Optional[Target] = None
    value: Optional[str] = None   # input 文本 / key 名 / select 项
    ms: Optional[int] = None      # wait 时长
    param: Optional[Param] = None
    input_method: Optional[str] = None    # uia_value / keystrokes / ...
    screenshot: Optional[str] = None      # 全图
    control_shot: Optional[str] = None    # 点击点局部图（图像匹配模板）
    anchor_shot: Optional[str] = None     # 点击点周边锚点图（录制后 OCR 富化的输入）
    anchor_click: Optional[list[int]] = None  # 点击点在锚点图内的坐标 [px, py]
    scroll: Optional[Scroll] = None
    locator_hint: Optional[str] = None    # good_uia / poor_uia（自适应排序依据）
    fallback_order: Optional[str] = None  # auto / 自定义顺序
    option_click: Optional[bool] = None   # 点击的是「选项」（下拉/列表/单选列成员，
                                          # 富化时判定）：True=值得参数化；
                                          # False=开下拉/按钮/标签等非选项点击；
                                          # None=旧录制未判定（沿用旧参数化行为）
    row_label: Optional[str] = None       # 点击所在「行/组的标签」（参数编辑器里
                                          # 该行最左侧稳定文本，如 收费类型/交易日期，
                                          # 富化时从整屏截图提取）——结构化参数的键
    option_value: Optional[str] = None    # 弹层拾取步的「选值回读」：选完后 opener
                                          # 位置的组合框显示值（下一张编辑器截图里
                                          # 读出）。悬停高亮常让被点行 OCR 读不出/
                                          # 误锚邻行（点'年报'锚到'三季'），回读值
                                          # 是所选值最可靠的证据——结构化参数的值


@dataclass
class Env:
    os: Optional[str] = None
    screen: Optional[list[int]] = None
    primary_dpi: Optional[int] = None
    scale: Optional[float] = None
    user: Optional[str] = None
    dpi_source: Optional[str] = None    # "monitor"=真实显示器有效 DPI（新，跨缩放可适配）；
                                        # None/其它=旧的窗口 DPI 口径（GetDpiForWindow，
                                        # 对 DPI-unaware 应用恒 96）。回放据此选取当前 DPI
                                        # 的口径，保证与录制一致、不误触跨 DPI 换算


@dataclass
class TargetApp:
    process: Optional[str] = None
    main_title_re: Optional[str] = None


@dataclass
class Session:
    """一次完整录制 = 元信息 + 步骤序列。"""
    session_id: str
    created_at: Optional[str] = None
    env: Optional[Env] = None
    target_app: Optional[TargetApp] = None
    steps: list[Step] = field(default_factory=list)

    @classmethod
    def load(cls, path) -> "Session":
        return from_dict(cls, json.loads(Path(path).read_text(encoding="utf-8")))

    def to_dict(self) -> dict:
        return to_dict(self)

    def save(self, path) -> None:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(to_dict(self), ensure_ascii=False, indent=2), encoding="utf-8")
