"""OCR 文本锚点：通过可配置 Provider 调用 OCR，按文字找图内位置。

- ocr_image_items()：图片 → 配置的 OCR Provider → [OcrTextItem]。
- pick() / nearest_item()：纯函数，可用假数据离线单测。
- 返回坐标都是**所截图片的像素坐标**；调用方需再加截图原点偏移换回屏幕坐标。

ocrutil.extract_text_items 同时兼容 OCR/V2 原始返回（Data.Prediction.TextBlocks）
、旧 9999 代理的裁剪返回（顶层 TextBlocks）和百度 words_result。
"""
from __future__ import annotations

import math
import re
from typing import Optional

from rpa.util.ocr_errors import OcrServiceError, OcrTransportError
from rpa.util.ocr_providers import get_ocr_provider
from rpa.util.ocrutil import OcrTextItem, match_score, normalize_text

_WORD_CHARS = re.compile(r"[A-Za-z一-鿿]")
_TIME_PAT = re.compile(r"\d{1,2}:\d{2}")
# 行情数字的典型长相：百分比/涨跌符号/「数字+量额单位」尾缀。
# 单位尾缀必须跟在数字后（11924亿/3.5万手）——纯文字的"欧元/美元/日元"是正经选项
_QUOTE_PAT = re.compile(r"[%‰±]|^[+-]|\d[亿万手股倍元]$")


def is_stable_anchor_text(text: str) -> bool:
    """该文本适不适合做定位锚点。

    行情终端满屏都是**动态数字**（涨跌幅 -1.84%、时钟 16:42:25、成交额 11924亿），
    录成锚点后回放时要么找不到、要么恰好匹配到含义不同的数字点错地方。
    规则：至少 2 个字母/汉字、不含时间样式、数字占比 ≤ 50%。
    """
    t = (text or "").strip()
    if len(t) < 2:
        return False
    if _TIME_PAT.search(t):
        return False
    if len(_WORD_CHARS.findall(t)) < 2:
        return False
    compact = re.sub(r"\s", "", t)
    digits = len(re.findall(r"\d", compact))
    return digits <= len(compact) * 0.5


def is_weak_anchor_text(text: str) -> bool:
    """单个非字词字符（'+'/'×'/'>'——日期清空钮/箭头被 OCR 读出的符号）：
    做锚点必误匹配（行情满屏 +x.xx 都「包含」它），不如不记，走图像/坐标。"""
    t = normalize_text(text or "")
    return len(t) < 2 and not _WORD_CHARS.search(t)


def is_option_like_text(text: str) -> bool:
    """该文本像不像「可枚举的选项值」（年份 2025 / 代码 688697 / 档位名）。

    比 is_stable_anchor_text 宽：允许纯数字——下拉/列表里的年份、代码正是
    参数化最想要的值；但行情数字的典型长相（百分号/涨跌符号/时间/量额单位尾缀）
    仍然拒绝。仅用于「点击点落在该文本所在行」这种强上下文，不做通用锚点判稳。
    """
    t = (text or "").strip()
    if not 2 <= len(t) <= 20:
        return False
    if _TIME_PAT.search(t) or _QUOTE_PAT.search(t):
        return False
    return True


def ocr_image_items(path, url: Optional[str] = None,
                    timeout: Optional[float] = None) -> list[OcrTextItem]:
    """图片路径 → OCR 文本行列表。后端及参数取 rpa.config（可覆盖 Wind URL）。

    **快速失败**（连接被重置/服务瞬时抖动，<2s）重试一次：edit_row 等长流程
    中途一次网络抖动不该把整组参数带崩。慢失败（超时类）不重试——上层定位
    链本就在轮询，叠加重试会把单步拖爆。业务/鉴权错误不在此处重试。"""
    from dataclasses import replace
    import time

    from rpa import config

    selected = config.OCR_CONFIG
    if timeout is not None:
        selected = replace(selected, timeout_seconds=timeout)
    provider = get_ocr_provider(selected, wind_url_override=url)

    for attempt in (1, 2):
        t0 = time.monotonic()
        try:
            return provider.recognize(path)
        except OcrTransportError:
            if attempt == 2 or time.monotonic() - t0 > 2.0:
                raise
            time.sleep(0.3)
    raise AssertionError("unreachable")


def ocr_image_items_scaled(path, scale: float) -> list[OcrTextItem]:
    """小字增强：截图先放大 scale 倍再 OCR，坐标除回原图像素。

    跨 DPI 回放（150% 录 → 100% 放）时画面文字只有录制时的 2/3 大，OCR 服务
    对小字漏识别率明显升高——放大回录制字号后识别率恢复。scale≤1.05 或放大
    失败（图打不开等）退回原图直出：识别一次总比不识别强。"""
    if not scale or scale <= 1.05:
        return ocr_image_items(path)
    import os
    import tempfile
    try:
        from PIL import Image
        with Image.open(path) as img:
            big = img.resize((max(1, round(img.width * scale)),
                              max(1, round(img.height * scale))), Image.LANCZOS)
            fd, tmp = tempfile.mkstemp(prefix="rpa_ocr_up_", suffix=".png")
            os.close(fd)
            big.save(tmp)
    except Exception:
        return ocr_image_items(path)
    try:
        items = ocr_image_items(tmp)
    finally:
        try:
            os.remove(tmp)
        except Exception:
            pass
    inv = 1.0 / scale
    return [OcrTextItem(text=i.text,
                        bbox=tuple(v * inv for v in i.bbox),
                        confidence=i.confidence)
            for i in items]


def _dist_to_bbox(item: OcrTextItem, x: float, y: float) -> float:
    """点到文本行 bbox 的距离（在框内为 0）。比中心距更适合宽文本行。"""
    x1, y1, x2, y2 = item.bbox
    dx = max(x1 - x, 0.0, x - x2)
    dy = max(y1 - y, 0.0, y - y2)
    return math.hypot(dx, dy)


def nearest_item(items: list[OcrTextItem], xy,
                 max_dist: float = 60.0) -> Optional[OcrTextItem]:
    """离点 xy 最近的文本行（超过 max_dist 视为点击处无文字，返回 None）。录制富化用。"""
    if not items or xy is None:
        return None
    x, y = xy
    best, best_d = None, float("inf")
    for it in items:
        d = _dist_to_bbox(it, x, y)
        if d < best_d:
            best, best_d = it, d
    return best if best is not None and best_d <= max_dist else None


def pick_items(items: list[OcrTextItem], target: str,
               near: Optional[tuple] = None) -> list[OcrTextItem]:
    """在 OCR 结果里找 target 文本，返回**全部同档候选**（排好序，首个=默认选择）。

    评分用 ocrutil.match_score（精确 > 包含）；同文本多处命中时，
    有 near（期望位置，图内坐标）按离它最近排序，否则按最靠上。
    候选 >1 时上层可再做锚点图上下文消歧（见 LocatorEngine._pick_by_context）。
    「候选 ⊂ 目标」的碎片命中要求候选长度 ≥ 目标的 60%——否则状态栏里的
    "-1.84%" 会命中锚点 "-1.84% 三 三 16:42:25" 这类局部片段，点到完全无关的位置。
    """
    tn = normalize_text(target)
    exact_only = len(tn) < 2       # 单字符目标：包含匹配不可信（'+' ⊂ '+74.72' 满屏都是）
    scored = []
    for it in items:
        s = match_score(it.text, target)
        if s <= 0:
            continue
        if exact_only and s < 1000:
            continue
        if s < 800 and tn and len(normalize_text(it.text)) < 0.6 * len(tn):
            continue                                   # 碎片命中，不可信
        scored.append((s, it))
    if not scored:
        return []
    top = max(s for s, _ in scored)
    finalists = [it for s, it in scored if s >= top - 100]   # 同档次的都参与消歧
    if near is not None:
        finalists.sort(key=lambda i: _dist_to_bbox(i, near[0], near[1]))
    else:
        finalists.sort(key=lambda i: (i.center[1], i.center[0]))
    return finalists


def pick_item(items: list[OcrTextItem], target: str,
              near: Optional[tuple] = None) -> Optional[OcrTextItem]:
    """pick_items 的首个候选（含 bbox），无命中返回 None。"""
    finalists = pick_items(items, target, near=near)
    return finalists[0] if finalists else None


def pick(items: list[OcrTextItem], target: str,
         near: Optional[tuple] = None) -> Optional[tuple]:
    """pick_item 的薄包装：只要命中行中心 (cx, cy)。"""
    it = pick_item(items, target, near=near)
    return it.center if it else None


# 「参数编辑器」对话框的圈定/组标签几何已移至 rpa.adapters.param_editor
# （特定界面形态的适配层）；本模块只保留通用的 OCR 文本锚点能力。


def ref_point(item: OcrTextItem, side: Optional[str]) -> tuple:
    """OCR 偏移的参照点：left/right=文本 bbox 对应边缘中点，其他=文本中心。

    点击在文字**旁边**的小控件（树形展开器/复选框/下拉箭头）必须以最近边缘为参照：
    回放 OCR 的行切分可能把该行与尾部文本合并，行"中心"会漂移，边缘不会。
    """
    x1, y1, x2, y2 = item.bbox
    cy = int((y1 + y2) / 2)
    if side == "left":
        return (int(x1), cy)
    if side == "right":
        return (int(x2), cy)
    return item.center


_CJK_CHAR = re.compile(r"[一-鿿]")


def _target_span(item: OcrTextItem, target: str) -> Optional[tuple]:
    """target 在**合并行**内的估算横向区间 (x1, x2)。

    回放 OCR 的行切分与录制时不同：录制点的 '财务数据' 回放常被并进
    '财务数据 123.45 6.7%' 一整行——整行中心右移半个尾巴宽，按行中心点击会
    点到行情数字上；'确定(0)取消(C)' 合并按钮行的行中心更是落在两个按钮
    **之间**。按字符占位插值估算目标子串的位置（CJK 字符按 2 个单位宽，
    与 edit_row 的合并行切段同一思路）。

    仅在候选比目标长出 ≥4 个有效字符时启用——'确定(O)' 这类短尾缀行，整行
    参照本就落在控件内，不值得引入插值误差。非包含/找不到子串返回 None。"""
    tn = normalize_text(target)
    if len(tn) < 2:
        return None
    raw = item.text
    idx = [i for i, ch in enumerate(raw) if not ch.isspace()]
    ncand = "".join(raw[i] for i in idx).lower()
    if len(ncand) < len(tn) + 4:
        return None
    p = ncand.find(tn)
    if p < 0:
        return None
    s_orig, e_orig = idx[p], idx[p + len(tn) - 1] + 1
    units = [2.0 if _CJK_CHAR.match(ch) else 1.0 for ch in raw]
    total = sum(units) or 1.0
    x1, _y1, x2, _y2 = item.bbox
    w = x2 - x1
    pre = sum(units[:s_orig])
    span = sum(units[s_orig:e_orig])
    return (x1 + w * pre / total, x1 + w * (pre + span) / total)


def target_ref_point(item: OcrTextItem, target: Optional[str],
                     side: Optional[str]) -> tuple:
    """ref_point 的目标感知版：候选行是合并行（目标文字+同行尾巴/邻列）时，
    参照点取行内**目标子串**的估算区间而非整行 bbox。精确命中/无法定位子串
    时与 ref_point 行为一致。"""
    span = _target_span(item, target) if target else None
    if span is None:
        return ref_point(item, side)
    x1s, x2s = span
    cy = int((item.bbox[1] + item.bbox[3]) / 2)
    if side == "left":
        return (int(x1s), cy)
    if side == "right":
        return (int(x2s), cy)
    return (int((x1s + x2s) / 2), cy)
