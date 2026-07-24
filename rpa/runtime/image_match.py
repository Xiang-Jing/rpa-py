"""图像模板匹配（OpenCV，多尺度）。cv2 延迟导入。

两轮匹配：
  1. 彩色(3 通道)——判别力最强、同机同状态分数最高；
  2. 彩色未过阈值 → **梯度幅值图**（Sobel magnitude）再匹配一轮：只看轮廓不看底色，
     对 hover 行高亮、选中色、主题色变化鲁棒（录制时鼠标悬停在控件上，模板常带
     高亮背景；回放匹配发生在鼠标移过去之前，底色不同，彩色匹配会掉分）。

near 参数：模板可能在屏幕上多处相似（同款按钮/图标/树形行），给出期望位置（按录制
相对坐标换算的点）时，从**所有过阈值候选**里选离它最近的，而非全局最高分。
过阈值候选多到离谱（>_MAX_CANDIDATES）说明模板毫无判别力（如悬停才出现的⊗清空钮，
回放时屏幕上根本没有，梯度轮廓跟满屏 ○/📅 都像）——此时**弃用图像**（mode=
"ambiguous"）让上层降级坐标，绝不能退回"全局最高分"（等于在噪声里随机点一处，
真实事故：三组相同日期字段的清空钮点串组，日期填反）。
"""
from __future__ import annotations

from typing import Optional

# 过阈值候选太多说明模板判别力不足（大片相似纹理），此时不做位置消歧、退回全局最高分
_MAX_CANDIDATES = 400
# 梯度图匹配阈值（梯度图信息量比彩色少，阈值独立设定）
_GRAD_THRESHOLD = 0.80
# 期望位置候选的阈值折扣：瞬态控件（悬停/激活才出现的⊗清空钮）在静止态略掉分
# （真实事故实测 0.857 vs 阈值 0.87），但位置是对的。折扣小（分差大=外观真变了，
# 低分匹配的位置也不可靠），且只给「距期望点一个模板尺寸以内」的候选
_NEAR_MARGIN = 0.05
# 远端命中的压倒性要求：命中点不在期望点附近时，其分数必须比「期望点附近的最高分」
# 高出这么多才可信。窗口真移动：旧位置只剩背景（分低）→ 轻松碾压 → 跟随新位置；
# 同款孪生控件抢镜（兄弟组的⊗处于瞬态、期望处静止态略掉分）→ 打不出这个分差 → 弃用
_FAR_SUPERIORITY = 0.30


def _scan(screen, template, scales, threshold: float, near: Optional[tuple]):
    """多尺度扫一遍 → (命中中心 or None, 命中分, distrust, 命中尺度)。
    命中尺度=模板被 resize 的倍数：上层据此按**实际匹配尺度**缩放点击偏移
    （模板在 1.1×dpi 命中，偏移也要 ×1.1×dpi，只按 dpi 缩放会错位）。
    distrust=True：给了 near 但命中不可判别 → 上层应弃用图像降级坐标。两种情形：
      ① 过阈值候选爆量（模板无判别力）；
      ② 远端命中相对期望位置不具压倒性优势（疑为同款孪生控件抢镜）。
    near 给定时命中分 = 所选候选的分数。screen/template 同为彩色或同为灰度。"""
    import cv2
    import numpy as np

    sh, sw = screen.shape[:2]
    best_score: float = -1.0
    best_center: Optional[tuple] = None
    best_scale: float = 1.0
    cands: list = []                      # (center, score, scale)，仅 near 消歧用
    too_many = False
    local_best: float = -1.0              # 期望点附近（不设下限）的最高分
    floor = threshold - _NEAR_MARGIN if near is not None else threshold
    # 期望点判定半径 = 模板**短边**（下限 24px）：语义是"同一位置的对位抖动"。
    # 不能用长边——120px 宽的盲截模板半径会够到相邻兄弟行（组间距常 ~100px）
    near_r = max(24.0, float(min(template.shape[:2])))

    for sc in (scales or (1.0,)):
        if sc <= 0:
            continue
        tpl = template if sc == 1.0 else cv2.resize(
            template, None, fx=sc, fy=sc, interpolation=cv2.INTER_AREA)
        th, tw = tpl.shape[:2]
        if th < 4 or tw < 4 or th > sh or tw > sw:
            continue
        res = cv2.matchTemplate(screen, tpl, cv2.TM_CCOEFF_NORMED)
        _mn, mx, _ml, mxloc = cv2.minMaxLoc(res)
        if mx > best_score:
            best_score = float(mx)
            best_center = (int(mxloc[0] + tw / 2), int(mxloc[1] + th / 2))
            best_scale = sc
        if near is not None:
            rh, rw = res.shape[:2]
            x0 = max(0, int(near[0] - tw / 2 - near_r))
            y0 = max(0, int(near[1] - th / 2 - near_r))
            x1 = min(rw, int(near[0] - tw / 2 + near_r) + 1)
            y1 = min(rh, int(near[1] - th / 2 + near_r) + 1)
            if x1 > x0 and y1 > y0:
                local_best = max(local_best, float(res[y0:y1, x0:x1].max()))
            if mx >= floor and not too_many:
                ys, xs = np.where(res >= floor)
                if len(xs) > _MAX_CANDIDATES:
                    too_many = True
                    cands.clear()
                else:
                    cands.extend(((int(x + tw / 2), int(y + th / 2)), float(res[y, x]), sc)
                                 for x, y in zip(xs, ys))

    if near is not None:
        if too_many:
            return None, best_score, True, best_scale   # ① 满屏"命中"＝没命中
        nx, ny = near

        def _d2(c):
            return (c[0] - nx) ** 2 + (c[1] - ny) ** 2

        # 合格候选：过正常阈值，或「打折过线且就在期望点上」（瞬态控件静止态）
        eligible = [(c, s, sc) for c, s, sc in cands
                    if s >= threshold or _d2(c) <= near_r ** 2]
        if eligible:
            center, s, sc = min(eligible, key=lambda csc: _d2(csc[0]))
            if _d2(center) > near_r ** 2 and local_best >= s - _FAR_SUPERIORITY:
                return None, s, True, sc      # ② 远端命中不具压倒性优势
            return center, s, False, sc
        return None, best_score, False, best_scale
    if best_score < threshold:
        return None, best_score, False, best_scale
    return best_center, best_score, False, best_scale


def _grad(img):
    """BGR/灰度 → Sobel 梯度幅值图（uint8）。只保留轮廓信息，抹掉底色差异。"""
    import cv2
    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if img.ndim == 3 else img
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    return cv2.convertScaleAbs(cv2.magnitude(gx, gy))


def match_full(screen_bgr, template_bgr, scales=(1.0, 0.95, 1.05),
               threshold: float = 0.85, near: Optional[tuple] = None):
    """在 screen(BGR) 里找 template(BGR) → (center 或 None, score, mode, scale)。
    mode："color"=彩色命中 / "grad"=梯度命中（底色变了轮廓还在）/
          "ambiguous"=命中不可判别（候选爆量 / 远端命中无压倒性优势），
          center 恒为 None，上层应降级坐标。
    scale=命中时模板的缩放倍数：上层据此按实际匹配尺度（而非仅 DPI 比）缩放偏移。"""
    if screen_bgr is None or template_bgr is None:
        return None, -1.0, "color", 1.0
    center, score, amb, sc = _scan(screen_bgr, template_bgr, scales, threshold, near)
    if center is not None:
        return center, score, "color", sc
    if amb:
        return None, score, "ambiguous", sc   # 彩色已满屏命中，梯度更滥，不再试
    gc, gs, gamb, gsc = _scan(_grad(screen_bgr), _grad(template_bgr), scales,
                              _GRAD_THRESHOLD, near)
    if gc is not None:
        return gc, gs, "grad", gsc
    if gamb:
        return None, score, "ambiguous", sc
    return None, score, "color", sc           # 未命中：报彩色最高分便于诊断


def match(screen_bgr, template_bgr, scales=(1.0, 0.95, 1.05),
          threshold: float = 0.85, near: Optional[tuple] = None):
    """兼容旧签名：返回 (center 或 None, best_score)。"""
    center, score, _mode, _sc = match_full(screen_bgr, template_bgr,
                                           scales=scales, threshold=threshold, near=near)
    return center, score


def context_score(screen_bgr, anchor_bgr, predicted_xy, anchor_click_xy,
                  margin: int = 16, scale: float = 1.0) -> float:
    """候选点周边环境与录制锚点图的相似度（梯度域，0~1）。同名文本消歧用。

    对齐方式：让候选点击点与锚点图内的录制点击点重合，从屏幕截取锚点图大小
    ±margin 的区域，在其中匹配锚点图——容忍 ±margin 的对位误差。
    梯度域比对只看轮廓不看底色，抗 hover 高亮/主题色差异。
    scale：DPI 比例（锚点图录制自不同缩放时先缩放对齐）。
    """
    import cv2
    if screen_bgr is None or anchor_bgr is None:
        return 0.0
    anchor = anchor_bgr if scale == 1.0 else cv2.resize(
        anchor_bgr, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ah, aw = anchor.shape[:2]
    ax, ay = int(anchor_click_xy[0] * scale), int(anchor_click_xy[1] * scale)
    sh, sw = screen_bgr.shape[:2]
    l = int(predicted_xy[0]) - ax - margin
    t = int(predicted_xy[1]) - ay - margin
    r, b = l + aw + 2 * margin, t + ah + 2 * margin
    l, t = max(0, l), max(0, t)
    r, b = min(sw, r), min(sh, b)
    region = screen_bgr[t:b, l:r]
    rh, rw = region.shape[:2]
    if rh < ah or rw < aw:                    # 贴近窗口边缘：裁锚点中心部分到可比大小
        ch, cw = min(ah, rh), min(aw, rw)
        if ch < 24 or cw < 24:
            return 0.0
        y0, x0 = (ah - ch) // 2, (aw - cw) // 2
        anchor = anchor[y0:y0 + ch, x0:x0 + cw]
    res = cv2.matchTemplate(_grad(region), _grad(anchor), cv2.TM_CCOEFF_NORMED)
    _mn, mx, _ml, _mxl = cv2.minMaxLoc(res)
    return float(mx)
