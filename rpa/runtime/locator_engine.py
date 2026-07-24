"""多级定位引擎（驱动可注入便于测试）。定位顺序（bot._resolve 编排）：

  1. ocr   ：截参照窗口 → OCR（rpa.util.ocrutil 直连）→ 按录制文本找行中心 + 偏移。
             文本锚点跨分辨率/换机最稳（坐标来自当前实况截图）；同文本多处命中时
             按「录制相对坐标换算出的期望位置」消歧。
  2. image ：录制模板 → OpenCV 多尺度匹配（尺度含 DPI 比例提示），同样按期望位置消歧。
  3. rel   ：相对参照窗口矩形的归一化坐标（窗口移动/改尺寸自适应）。
  4. raw   ：录制绝对屏幕坐标，按「当前分辨率/录制分辨率」比例缩放兜底。

分辨率适配：
  - rel/ocr 天然适配（跟窗口矩形/实况文字走）；
  - raw 按主屏分辨率比例缩放；
  - 模板尺度、点击偏移(ocr_off/img_off) 按 DPI 比例缩放（DPI 变了 UI 元素才会变大小）。

跨 DPI 适配（150% 录 → 100% 放）：同一块屏物理分辨率不变（res_ratio=1），但 UI
内容尺寸/位置缩到 2/3——rel 在「窗口没跟着 DPI 变小」的最大化主窗上系统性偏移。
新生成脚本每步携带 win_rect/win_dpi（录制窗口矩形+DPI），DPI 比偏离 1 时：
  - 期望位置/坐标兜底改按「窗口内像素偏移 × DPI 比、各轴锚最近窗口边缘」换算
    （对话框恰好等比缩放时与 rel 结果一致，最大化主窗时贴边控件跟对边走）；
  - OCR 截图先放大回录制字号再识别（低 DPI 小字漏识别是 OCR 锚点失效主因）；
  - 锚点环境比对多试几档尺度且下限放宽（字体渲染随 DPI 变化，真命中系统性掉分）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional


@dataclass
class Hit:
    kind: str                 # "point"
    strategy: str             # ocr | image | coord | raw
    point: Optional[tuple] = None


# 锚点环境相似度下限：所有候选都低于它 = 屏幕上没有一处长得像录制现场 →
# 文本命中是碎片/动态数字的伪命中（实测伪命中 0.02~0.04，真命中 ≥0.5），整体拒用
_CTX_FLOOR = 0.25

# 跨 DPI 判定阈值：窗口 DPI 比偏离 1 超过它才启用跨 DPI 坐标换算/比对放宽
_XDPI_EPS = 0.05

# 跨 DPI 回放的锚点环境相似度下限：字体渲染（hinting/字重）随 DPI 变化 + 锚点图
# 缩放插值，真命中的梯度相似度系统性掉分；伪命中仍在 0.02~0.04，降下限仍拦得住
_CTX_FLOOR_XDPI = 0.12

# 悬停即改选中高亮的弹层窗口类：光标停进去 = 高亮跟着光标跑，锚点图/模板里的
# 高亮位置被破坏（真实事故：光标停到年份下拉最远角恰在 2019 行 → 蓝条挪走，
# 正确的 OCR 命中被环境比对否决、蓝底模板反把点击吸到 2019）
_HOVER_MUTATING = ("combolbox", "listbox", "#32768")

# 「弹层」判定的尺寸上限：下拉列表/参数小对话框远小于它，主窗口/半屏面板超过它
_POPUP_MAX = 600


def _is_hover_popup(wcls: Optional[str]) -> bool:
    w = (wcls or "").lower()
    return any(k in w for k in _HOVER_MUTATING)


class LocatorEngine:
    def __init__(self, driver, recording_dir=None,
                 rec_screen: Optional[list] = None, rec_dpi: Optional[int] = None,
                 dpi_source: Optional[str] = None):
        self._driver = driver
        self._recording_dir = recording_dir
        self._rec_screen = rec_screen          # 录制时主屏 [w, h]
        self._rec_dpi = rec_dpi or 96
        # 录制的 DPI 口径："monitor"=显示器有效 DPI（真实缩放，新录制）；否则=窗口
        # DPI（GetDpiForWindow，老录制，对 DPI-unaware 应用恒 96）。当前 DPI 必须
        # 用**同口径**取，否则跨口径比较（如 monitor 144 vs window 96）会误算 dpi_r
        self._dpi_source = dpi_source
        self._res_ratio: Optional[tuple] = None

    # —— 分辨率/DPI 换算 ——
    def res_ratio(self) -> tuple:
        """(rx, ry)：当前主屏 / 录制主屏。录制分辨率未知则 (1, 1)。"""
        if self._res_ratio is None:
            r = (1.0, 1.0)
            if self._rec_screen and len(self._rec_screen) == 2:
                try:
                    cw, ch = self._driver.primary_screen()
                    rw, rh = self._rec_screen
                    if rw and rh:
                        r = (cw / rw, ch / rh)
                except Exception:
                    pass
            self._res_ratio = r
        return self._res_ratio

    def _cur_dpi(self, window) -> int:
        # 与录制口径一致：monitor 录制→取显示器有效 DPI；否则取窗口 DPI（老录制）
        try:
            if self._dpi_source == "monitor":
                fn = getattr(self._driver, "monitor_window_dpi", None)
                if fn is not None:
                    return int(fn(window)) or 96
            return int(self._driver.window_dpi(window)) or 96
        except Exception:
            return 96

    def _dpi_ratio(self, window, kw: Optional[dict] = None) -> float:
        """当前窗口 DPI / 录制 DPI：UI 元素实际渲染大小的比值（模板尺度/偏移用）。
        录制 DPI 优先取该步的 win_dpi（新生成脚本携带，弹窗与主屏可不同），
        缺省退回 recording.json 的主屏 DPI。"""
        rec = (kw or {}).get("win_dpi") or self._rec_dpi or 96
        return self._cur_dpi(window) / rec

    def _scale_offset(self, off, ratio: float) -> tuple:
        if not off:
            return (0, 0)
        return (int(round(off[0] * ratio)), int(round(off[1] * ratio)))

    def _xdpi_point(self, kw: dict, frame) -> Optional[tuple]:
        """跨 DPI 回放的坐标换算（需 raw+win_rect，新生成脚本携带）。

        UI 内容随 DPI 缩放，但**最大化主窗**的窗口矩形不跟着变（150% 录 →
        100% 放同样全屏 1920 宽），rel 等比换算必偏。改按「点击点在录制窗口内
        的像素偏移 × DPI 比」换算，且各轴锚到**较近的窗口边缘**（工具栏/面板
        贴边布局，右/下贴边控件跟右/下边走）。窗口尺寸恰好随 DPI 等比缩放的
        普通对话框，两种算法结果一致。同 DPI / 信息不全返回 None → 原 rel/raw 逻辑。
        """
        raw, rect = kw.get("raw"), kw.get("win_rect")
        if not raw or not rect or len(rect) != 4:
            return None
        l0, t0, r0, b0 = rect
        if not (l0 - 40 <= raw[0] <= r0 + 40 and t0 - 40 <= raw[1] <= b0 + 40):
            return None                       # raw 不在录制窗口内：数据异常，不换算
        k = self._dpi_ratio(frame, kw)
        if abs(k - 1.0) <= _XDPI_EPS:
            return None
        try:
            l1, t1, r1, b1 = self._driver.window_rect(frame)
        except Exception:
            return None
        x = l1 + (raw[0] - l0) * k if (raw[0] - l0) <= (r0 - raw[0]) \
            else r1 - (r0 - raw[0]) * k
        y = t1 + (raw[1] - t0) * k if (raw[1] - t0) <= (b0 - raw[1]) \
            else b1 - (b0 - raw[1]) * k
        return (int(round(x)), int(round(y)))

    def _xdpi_raw(self, window, kw: dict) -> Optional[tuple]:
        """raw 兜底的跨 DPI 修正（参照窗口已不存在时）：同一块屏 150% 录 →
        100% 放，分辨率没变（res_ratio=1）但内容缩到 2/3 → raw 按 DPI 比缩放，
        各轴锚最近**屏幕**边缘。同 DPI / 录制屏幕未知返回 None → 原 res_ratio 逻辑。"""
        raw = kw.get("raw")
        if not raw or not self._rec_screen or len(self._rec_screen) != 2:
            return None
        rw0, rh0 = self._rec_screen
        if not (0 <= raw[0] <= rw0 and 0 <= raw[1] <= rh0):
            return None                       # 副屏坐标（可为负/超主屏）：边缘锚定无意义
        k = self._dpi_ratio(window, kw)
        if abs(k - 1.0) <= _XDPI_EPS:
            return None
        try:
            cw, ch = self._driver.primary_screen()
        except Exception:
            return None
        rw, rh = self._rec_screen
        x = raw[0] * k if raw[0] <= rw - raw[0] else cw - (rw - raw[0]) * k
        y = raw[1] * k if raw[1] <= rh - raw[1] else ch - (rh - raw[1]) * k
        return (int(round(x)), int(round(y)))

    # —— 参照窗口：rel/OCR/位置消歧都相对录制窗口，回放优先按录制窗口类找回它 ——
    def _frame_window(self, window, kw: dict):
        wcls = kw.get("win_class")
        if wcls:
            try:
                w = self._driver.find_window_by_class(wcls)
                if w is not None:
                    return w
            except Exception:
                pass
        return window

    def park_cursor(self, window, kw: dict) -> bool:
        """定位截屏前把光标停到参照窗口内**离期望点最远**的角落（内缩）。

        上一步点击后光标就停在旧点击处，悬浮提示/hover 高亮可能正遮着本步目标
        （OCR 漏找，或 tooltip 复读了目标文字导致错找）。回放只重放点击，
        click 打开的弹层不会因光标移开而关闭，停靠是安全的。
        返回是否真的移动了（假驱动无 move_cursor / 出错时 False，调用方免等）。
        """
        mover = getattr(self._driver, "move_cursor", None)
        if mover is None:
            return False
        try:
            import math
            frame = self._frame_window(window, kw)
            l, t, r, b = self._driver.window_rect(frame)
            pad = 40
            if _is_hover_popup(kw.get("win_class")):
                # 列表/菜单弹层内没有"死区"：停在里面=悬停某一行 → 选中高亮
                # 跟着光标跑，破坏锚点图/模板依赖的高亮位置 → 停到弹层**外**。
                # 弹层贴屏幕边时，越界的角会被 SetCursorPos 夹回屏内——可能恰好
                # 夹回弹层里（右下角下拉是重灾区）→ 先夹屏内、再剔除仍在弹层内的角
                corners = [(l - pad, t - pad), (r + pad, t - pad),
                           (l - pad, b + pad), (r + pad, b + pad)]
                try:
                    sw, sh = self._driver.primary_screen()
                    corners = [(min(max(cx, 2), sw - 3), min(max(cy, 2), sh - 3))
                               for cx, cy in corners]
                    outside = [c for c in corners
                               if not (l <= c[0] <= r and t <= c[1] <= b)]
                    corners = outside or corners
                except Exception:
                    pass
            else:
                corners = ((l + pad, t + pad), (r - pad, t + pad),
                           (l + pad, b - pad), (r - pad, b - pad))
            ex, ey = self.expected_point(window, kw) or ((l + r) // 2, (t + b) // 2)
            mover(*max(corners, key=lambda c: math.hypot(c[0] - ex, c[1] - ey)))
            return True
        except Exception:
            return False

    # —— OCR 小字增强（跨 DPI 低分辨率回放）——
    def ocr_upscale_for(self, window, kw: Optional[dict] = None) -> float:
        """低 DPI 回放的 OCR 前置放大倍数（1.0=不放大）。

        150% 录 → 100% 放时字号只有录制时的 2/3（约 12px），OCR 服务对小字
        漏识别率明显升高 → 截图放大回录制字号再识别（坐标由调用方换回）。
        RPA_OCR_UPSCALE=0 关闭；倍数封顶防止大图拖慢 OCR 服务。"""
        from rpa import config
        if not config.OCR_UPSCALE_ENABLED:
            return 1.0
        rec = (kw or {}).get("win_dpi") or self._rec_dpi or 96
        cur = self._cur_dpi(window)
        if cur >= rec:
            return 1.0
        return min(rec / cur, config.OCR_UPSCALE_MAX)

    def ocr_window_items(self, window, kw: Optional[dict] = None) -> tuple:
        """截窗口 → OCR → (items, 窗口原点)。低 DPI 回放自动放大小字（坐标已换回
        原图像素）。Bot 的 edit_row/后验快照统一走这里，与定位链同一套增强。"""
        import os
        from rpa.runtime import ocr_anchor
        path, org = self._driver.grab_window_to_temp(window)
        try:
            items = ocr_anchor.ocr_image_items_scaled(
                path, self.ocr_upscale_for(window, kw))
            return items, org
        finally:
            try:
                os.remove(path)
            except Exception:
                pass

    def expected_point(self, window, kw: dict) -> Optional[tuple]:
        """按录制信息推算的期望屏幕位置（用于同名文本/同款模板的候选消歧）。

        kw["_drift"]（Bot 注入的锚点偏差：本会话前面步骤 实际命中-录制期望 的差）
        会叠加进来——对话框高度变化/整体位移时，期望位置跟着已命中的步骤走。"""
        dx, dy = kw.get("_drift") or (0, 0)
        rel = kw.get("rel")
        wcls = kw.get("win_class")
        frame = None
        if wcls:
            try:
                frame = self._driver.find_window_by_class(wcls)
            except Exception:
                frame = None
        if frame is not None or not wcls:
            p = self._xdpi_point(kw, frame if frame is not None else window)
            if p is not None:                     # 跨 DPI：rel 等比换算会系统性偏移
                return (p[0] + dx, p[1] + dy)
        if rel and (frame is not None or not wcls):
            w = frame if frame is not None else window
            try:
                l, t, r, b = self._driver.window_rect(w)
                return (int(l + rel[0] * (r - l)) + dx, int(t + rel[1] * (b - t)) + dy)
            except Exception:
                pass
        raw = kw.get("raw")
        if raw:
            p = self._xdpi_raw(window, kw)
            if p is not None:
                return (p[0] + dx, p[1] + dy)
            rx, ry = self.res_ratio()
            return (int(raw[0] * rx) + dx, int(raw[1] * ry) + dy)
        return None

    # —— 1. OCR 文本锚点 ——
    def resolve_ocr(self, window, kw: dict, explain: bool = True) -> Optional[Hit]:
        """explain=True 时打印未命中的具体原因（首轮/最后一轮）；命中总是打印。"""
        text = kw.get("ocr")
        if not text:
            return None
        import os
        path = None
        try:
            from rpa.runtime import ocr_anchor
            frame = self._frame_window(window, kw)
            path, (ox, oy) = self._driver.grab_window_to_temp(frame)
            # 低 DPI 回放（150% 录 → 100% 放）：截图先放大回录制字号再 OCR，
            # 坐标已换回原图——小字漏识别是跨 DPI 下 OCR 锚点整体失效的主因
            items = ocr_anchor.ocr_image_items_scaled(path, self.ocr_upscale_for(frame, kw))
            expected = self.expected_point(window, kw)
            near = (expected[0] - ox, expected[1] - oy) if expected else None
            finalists = ocr_anchor.pick_items(items, text, near=near)
            if not finalists:
                if explain:
                    self._explain_ocr_miss(text, items, near)
                return None
            side = kw.get("ocr_from")
            dpi_r = self._dpi_ratio(frame, kw)
            dx, dy = self._scale_offset(kw.get("ocr_off"), dpi_r)
            it = finalists[0]
            # 锚点环境比对（有锚点图就做，单候选也验）：比"离期望位置最近"更强的
            # 证据是**候选周边长得像不像录制时的锚点图**（组合框显示值 vs 下拉同名
            # 选项、状态栏 '+74.72' 伪命中 '+'）。全部候选都不像 → 拒用 OCR 降级。
            best, ctx_score = self._pick_by_context(finalists, kw, path, side,
                                                    (dx, dy), dpi_r)
            # 跨 DPI 时字体渲染不同 + 锚点图缩放插值，真命中系统性掉分 → 下限放宽
            floor = _CTX_FLOOR if abs(dpi_r - 1.0) <= _XDPI_EPS else _CTX_FLOOR_XDPI
            if best is not None:
                if ctx_score < floor:
                    # 小弹层内唯一精确命中例外：锚点图常带录制时的悬停/选中
                    # 高亮，回放高亮位置不同 → 环境比对整体掉分是**预期内**的；
                    # 此时文字命中比图像/坐标可靠得多（图像会被高亮吸走误点）
                    if self._trusted_popup_text(kw, text, finalists):
                        print(f"  · 周边环境与录制锚点图不像（{ctx_score:.2f} < "
                              f"{floor}），但为唯一精确文字命中（对话框按钮/"
                              f"稳定标签/小弹层选项：环境差异来自变体/跨机布局/"
                              f"高亮移位）→ 信文字，不降级")
                    else:
                        print(f"  × 文本命中 ×{len(finalists)} 处，但周边环境与录制锚点图"
                              f"都不像（最高相似度 {ctx_score:.2f} < {floor}）"
                              f"→ 疑为碎片/动态文本伪命中，拒用 OCR，降级")
                        return None
                else:
                    it = best
            # 偏移参照点：left/right=文本 bbox 边缘中点（文字旁小控件，抗 OCR 行合并），
            # 缺省=文本中心；合并行（目标+同行尾巴）按目标子串的估算区间取参照
            rx, ry = ocr_anchor.target_ref_point(it, text, side)
            if expected is not None:
                # 命中点离期望位置离谱（>窗口对角线 35%）→ 多半是动态文本/碎片误匹配，
                # 宁可降级到图像/坐标，也不点到别处（如底部状态栏的数字）
                import math
                l, t, r, b = self._driver.window_rect(frame)
                limit = max(250.0, 0.35 * math.hypot(r - l, b - t))
                dist = math.hypot(rx + ox - expected[0], ry + oy - expected[1])
                if dist > limit:
                    print(f"  × OCR 命中 {it.text!r}@{(rx + ox, ry + oy)} 但离期望位置 "
                          f"{expected} 有 {int(dist)}px（>上限 {int(limit)}，疑为动态文本"
                          f"误匹配）→ 拒用，降级")
                    return None
            point = (rx + ox + dx, ry + oy + dy)
            n = f" ×{len(finalists)}处取1" if len(finalists) > 1 else ""
            print(f"  ✓ OCR 命中 {it.text!r}{n} @({rx + ox},{ry + oy})"
                  f" 偏移({dx:+d},{dy:+d}) → 点击点 {point}")
            return Hit("point", "ocr", point=point)
        except Exception as e:
            if explain:
                print(f"  × OCR 定位异常: {e!r}")
            return None
        finally:
            if path:
                try:
                    os.remove(path)
                except Exception:
                    pass

    def _trusted_popup_text(self, kw: dict, text, finalists) -> bool:
        """「唯一精确文字命中」在两种场景下可信度高于锚点环境比对：

        ① 小弹层内（下拉列表/参数小对话框，win_class **真的找到了**且两边
          ≤ _POPUP_MAX）：弹层内没有行情数字那类动态噪声，环境比对掉分几乎
          总是悬停/选中高亮位置不同（锚点图录自鼠标悬停目标行时）；
        ② 目标是**对话框按钮**（确定/取消，快捷键变体归一比较）：编辑器变体间
          按钮周边环境本就不同（对话框高度/内容不同），环境比对必掉分——
          真实事故：换指标后唯一精确的 确定 被否决，rel 按旧变体高度兜底点空。
        两者都要求候选唯一、目标 ≥2 字符、文本精确相等——多个同名命中时
        环境比对防线原样生效。"""
        if len(finalists) != 1:
            return False
        from rpa.util.ocrutil import dialog_button_text, normalize_text
        tn = normalize_text(str(text))
        if len(tn) < 2:
            return False

        def norm(s):
            return dialog_button_text(s) or normalize_text(s)

        if norm(finalists[0].text) != norm(str(text)):
            return False
        if dialog_button_text(str(text)):
            return True                            # ② 对话框按钮
        # ③ 稳定长文本（≥4字、非数字主导、无时间样式）：环境比对防的是动态
        #   数字/碎片伪命中；跨机器回放（会议室录制→工位回放）布局不同，真命中
        #   的环境相似度实测掉到 0.16~0.30——唯一精确命中一个 UI 标签
        #   （'按拼音查找指标'）不该被否决（否决后 rel 兜底继承了对话框位移，
        #   点到了下方的私募基金面板）
        from rpa.runtime.ocr_anchor import is_stable_anchor_text
        if len(tn) >= 4 and is_stable_anchor_text(str(text)):
            return True
        wcls = kw.get("win_class")
        if not wcls:
            return False
        try:
            w = self._driver.find_window_by_class(wcls)
            if w is None:
                return False
            l, t, r, b = self._driver.window_rect(w)
        except Exception:
            return False
        # 尺寸上限按当前 DPI 缩放：150% 下同一个下拉物理像素是 96dpi 的 1.5 倍，
        # 固定 600px 会把高 DPI 下的正常弹层误判成大窗口
        lim = _POPUP_MAX * self._cur_dpi(w) / 96.0
        return (r - l) <= lim and (b - t) <= lim                 # ① 小弹层

    def _verify_point(self, frame, kw: dict, rel) -> tuple:
        """后验参照点：rel（相对录制窗口）→ 当前屏幕点。跨 DPI 时按 win_rect
        把 rel 还原成录制像素点，再走与坐标兜底同一口径的边缘锚定换算——
        否则 150% 录 → 100% 放时回读位置偏出 radius，正确的选择被误判失败。"""
        rect = kw.get("win_rect")
        if rect and len(rect) == 4:
            raw = (rect[0] + rel[0] * (rect[2] - rect[0]),
                   rect[1] + rel[1] * (rect[3] - rect[1]))
            p = self._xdpi_point({"raw": raw, "win_rect": rect,
                                  "win_dpi": kw.get("win_dpi")}, frame)
            if p is not None:
                return p
        l, t, r, b = self._driver.window_rect(frame)
        return (l + rel[0] * (r - l), t + rel[1] * (b - t))

    def text_shown_near(self, window, kw: dict, text: str, rel,
                        radius: float = 150.0) -> Optional[bool]:
        """参照窗口 rel 位置附近 radius px 内是否 OCR 得到 text。

        选择后验用：点完下拉选项后，所选值应出现在组合框显示区（verify_rel=
        打开下拉那一步的位置）。截图/OCR 异常返回 None——无法验证 ≠ 验证失败。
        """
        import math
        import os
        path = None
        try:
            from rpa.runtime import ocr_anchor
            from rpa.util.ocrutil import match_score
            frame = self._frame_window(window, kw)
            ddx, ddy = kw.get("_drift") or (0, 0)
            vx, vy = self._verify_point(frame, kw, rel)
            vx, vy = vx + ddx, vy + ddy
            path, (ox, oy) = self._driver.grab_window_to_temp(frame)
            for it in ocr_anchor.ocr_image_items_scaled(path,
                                                        self.ocr_upscale_for(frame, kw)):
                if match_score(it.text, text) <= 0:
                    continue
                cx, cy = it.center
                if math.hypot(cx + ox - vx, cy + oy - vy) <= radius:
                    return True
            return False
        except Exception:
            return None
        finally:
            if path:
                try:
                    os.remove(path)
                except Exception:
                    pass

    def _explain_ocr_miss(self, target, items, near) -> None:
        """OCR 没找到目标文字时说清楚为什么：没识别出字 / 碎片被丢 / 屏幕上确实没有。"""
        from rpa.util.ocrutil import match_score, normalize_text
        if not items:
            print(f"  × OCR 未命中 {target!r}：截图内未识别到任何文字（画面未渲染/被遮挡）")
            return
        tn = normalize_text(target)
        frags = [i for i in items
                 if 0 < match_score(i.text, target) < 800
                 and tn and len(normalize_text(i.text)) < 0.6 * len(tn)]
        if frags:
            print(f"  × OCR 未命中 {target!r}：{len(frags)} 处疑似命中因是碎片文本被丢弃"
                  f"（如 {frags[0].text!r}，不足目标长度 60%）")
            return

        def _d(i):
            return (abs(i.center[0] - near[0]) + abs(i.center[1] - near[1])) if near else 0

        sample = "、".join(repr(i.text.strip()[:12])
                          for i in sorted(items, key=_d)[:5])
        where = "期望位置附近依次是" if near else "识别到的文字有"
        print(f"  × OCR 未命中 {target!r}：识别到 {len(items)} 行文字均不含它；"
              f"{where}: {sample}")

    def _pick_by_context(self, finalists, kw: dict, shot_path, side, off, dpi_r):
        """候选周边环境 vs 录制锚点图（梯度域相似度）→ (最像的候选, 其相似度)。
        无锚点图信息（旧录制/未传 anchor）或比对异常返回 (None, 0.0) →
        调用方沿用「离期望位置最近」。"""
        anchor_name, anchor_at = kw.get("anchor"), kw.get("anchor_at")
        if not anchor_name or not anchor_at or not self._recording_dir:
            return None, 0.0
        from pathlib import Path
        apath = Path(self._recording_dir) / anchor_name
        if not apath.exists():
            return None, 0.0
        try:
            import cv2
            import numpy as np
            from rpa.runtime import image_match, ocr_anchor
            anchor = cv2.imdecode(np.fromfile(str(apath), dtype=np.uint8), cv2.IMREAD_COLOR)
            screen = cv2.imdecode(np.fromfile(str(shot_path), dtype=np.uint8), cv2.IMREAD_COLOR)
            if anchor is None or screen is None:
                return None, 0.0
            # 跨 DPI 时多试几档尺度取最高：dpi_r 是主屏比例的推算值，实际渲染
            # 尺寸受字体舍入影响可差几个百分点
            scs = (dpi_r,) if abs(dpi_r - 1.0) <= _XDPI_EPS \
                else (dpi_r * 0.94, dpi_r, dpi_r * 1.06)
            scored = []
            for it in finalists:
                rx, ry = ocr_anchor.target_ref_point(it, kw.get("ocr"), side)
                predicted = (rx + off[0], ry + off[1])          # 窗口截图坐标系
                s = max(image_match.context_score(screen, anchor, predicted,
                                                  anchor_at, scale=sc)
                        for sc in scs)
                scored.append((s, it))
            scored.sort(key=lambda si: -si[0])
            print(f"  · 候选 ×{len(scored)} → 锚点环境相似度 "
                  + ", ".join(f"{s:.2f}@{i.center}" for s, i in scored))
            return scored[0][1], scored[0][0]
        except Exception as e:
            print(f"  · 上下文消歧异常（退回位置就近）: {e!r}")
            return None, 0.0

    # —— 2. 图像模板 ——
    def resolve_image(self, window, kw: dict, explain: bool = True) -> Optional[Hit]:
        """explain=True 时打印未达阈值的分数（首轮/最后一轮）；命中总是打印。"""
        template = kw.get("image")
        if not template or not self._recording_dir:
            return None
        from pathlib import Path
        tpath = Path(self._recording_dir) / template
        if not tpath.exists():
            return None
        try:
            import cv2
            import numpy as np
            from rpa.runtime import image_match
            tpl = cv2.imdecode(np.fromfile(str(tpath), dtype=np.uint8), cv2.IMREAD_COLOR)  # 兼容中文路径
            if tpl is None:
                return None
            screen, (ox, oy) = self._driver.grab_screen()

            frame = self._frame_window(window, kw)
            dpi_r = self._dpi_ratio(frame, kw)
            # 跨 DPI 时加密尺度网格：模板缩放到目标 DPI 后与重新渲染的 UI 仍有
            # 字体舍入级的尺寸差，粗网格容易全部落空
            base = (0.9, 1.0, 1.1) if abs(dpi_r - 1.0) <= _XDPI_EPS \
                else (0.9, 0.95, 1.0, 1.05, 1.1)
            scales = sorted({round(s * dpi_r, 3) for s in base} | {1.0})
            # near 消歧用的偏移先按 dpi_r 估算（只是位置提示）；命中后再按**实际
            # 匹配尺度**重算最终偏移——模板在 1.1×dpi 命中，偏移也得 ×1.1×dpi
            off = self._scale_offset(kw.get("img_off"), dpi_r)

            # 期望的**模板中心**位置 = 期望点击点 - 偏移（换到截图坐标系做消歧）
            expected = self.expected_point(window, kw)
            near = (expected[0] - off[0] - ox, expected[1] - off[1] - oy) if expected else None

            threshold = float(kw.get("threshold") or 0.87)
            center, score, mode, msc = image_match.match_full(
                screen, tpl, scales=scales, threshold=threshold, near=near)
            off = self._scale_offset(kw.get("img_off"), msc)   # 按实际匹配尺度重算
            if mode == "ambiguous":
                # 命中不可判别：候选爆量（模板无判别力），或远端命中相对期望位置
                # 不具压倒性优势（同款孪生控件抢镜，如三组相同日期字段的⊗清空钮）
                # → 弃用图像，降级坐标。绝不能硬选——日期填反事故的根源
                print(f"  × 图像 {template} 命中不可判别（候选爆量/远端命中与期望"
                      f"位置分数打平，疑为同款孪生控件）→ 弃用图像，降级")
                return None
            tag = "梯度" if mode == "grad" else "彩色"
            if center:
                point = (center[0] + ox + off[0], center[1] + oy + off[1])
                if expected is not None:
                    # 与 OCR 同款距离闸：命中点离期望位置离谱 → 多半是相似纹理误匹配
                    import math
                    l, t, r, b = self._driver.window_rect(frame)
                    limit = max(250.0, 0.35 * math.hypot(r - l, b - t))
                    dist = math.hypot(point[0] - expected[0], point[1] - expected[1])
                    if dist > limit:
                        print(f"  × 图像 {template} 命中 {point} 但离期望位置 {expected} "
                              f"有 {int(dist)}px（>上限 {int(limit)}，疑为相似纹理"
                              f"误匹配）→ 拒用，降级")
                        return None
                note = "" if score >= threshold else "（期望位置打折候选，瞬态控件静止态）"
                print(f"  ✓ 图像 {template} 匹配 {score:.3f}({tag}){note} "
                      f"@{(center[0] + ox, center[1] + oy)}"
                      f" 偏移({off[0]:+d},{off[1]:+d}) → 点击点 {point}")
                return Hit("point", "image", point=point)
            if explain:
                print(f"  × 图像 {template} 最高分 {score:.3f}({tag}) <阈值{threshold}"
                      f" → 未采用")
        except Exception as e:
            if explain:
                print(f"  × 图像匹配异常: {e!r}")
        return None

    # —— 3/4. 坐标兜底 ——
    def resolve_coord(self, window, kw: dict) -> Optional[Hit]:
        rel = kw.get("rel")
        raw = kw.get("raw")
        wcls = kw.get("win_class")
        # 锚点偏差继承：⊗清空钮这类无锚点步骤，跟随前面 OCR/图像命中步骤的实际
        # 偏差平移（对话框变高/位移时，同一行的有锚点步骤已经量出了位移量）
        dx, dy = kw.get("_drift") or (0, 0)
        if dx or dy:
            print(f"  · 坐标兜底继承锚点偏差 ({dx:+d},{dy:+d})")
        frame = None
        if wcls:
            try:
                frame = self._driver.find_window_by_class(wcls)
            except Exception:
                frame = None

        def _by_rel(w) -> Hit:
            l, t, r, b = self._driver.window_rect(w)
            return Hit("point", "coord",
                       point=(int(l + rel[0] * (r - l)) + dx,
                              int(t + rel[1] * (b - t)) + dy))

        # 跨 DPI（150% 录 → 100% 放）：rel 在最大化主窗上系统性偏移 →
        # 按「窗口内偏移 × DPI 比、锚最近边缘」换算（见 _xdpi_point）
        if frame is not None or not wcls:
            ref = frame if frame is not None else window
            p = self._xdpi_point(kw, ref)
            if p is not None:
                k = self._dpi_ratio(ref, kw)
                print(f"  · 跨 DPI 回放（录制 {kw.get('win_dpi') or self._rec_dpi} → "
                      f"当前 {self._cur_dpi(ref)}）：坐标按窗口边缘锚定 ×{k:.2f} 换算")
                return Hit("point", "coord", point=(p[0] + dx, p[1] + dy))
        # rel 是相对**录制窗口**矩形的：参照窗口在（或本就以当前窗口为参照）才按矩形换算
        if rel and (frame is not None or not wcls):
            return _by_rel(frame if frame is not None else window)
        if raw:
            # 录制参照窗口现在不存在（如点击才会弹出的引导浮层）→ rel 参照系失效，
            # 退回录制时的绝对屏幕坐标（跨 DPI 按 DPI 比锚屏幕边缘，否则按分辨率比例）
            p = self._xdpi_raw(window, kw)
            if p is not None:
                return Hit("point", "raw", point=(p[0] + dx, p[1] + dy))
            rx, ry = self.res_ratio()
            return Hit("point", "raw", point=(int(raw[0] * rx) + dx, int(raw[1] * ry) + dy))
        if rel:
            return _by_rel(window)      # 没有 raw 可退：硬套当前窗口，聊胜于无
        return None
