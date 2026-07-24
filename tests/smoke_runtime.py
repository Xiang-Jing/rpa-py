"""运行时引擎冒烟测试（假驱动 + 假 OCR，无需真实屏幕/OCR 服务）。

覆盖：OCR 锚点（含偏移/同文本按位置消歧/轮询等待/服务失败降级）、图像模板
（真 cv2 匹配 + 偏移）、相对坐标按参照窗口换算、绝对坐标按分辨率缩放、
键入焦点校验、窗口匹配。
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from rpa.runtime.bot import Bot
from rpa.util.ocrutil import OcrTextItem


class FakeDriver:
    def __init__(self):
        self.log = []
        self.class_windows = {}      # win_class -> (窗口对象, rect)：find_window_by_class 用
        self.focus_chain = []        # focused_window_classes() 返回值
        self.screen = (1920, 1080)   # 当前主屏分辨率
        self.dpi = 96
        self.screen_img = None       # grab_screen 返回的 BGR ndarray（图像测试用）
        self.window_img = None       # grab_window_to_temp 落盘的窗口截图（上下文消歧测试用）

    def try_window(self, title_re=None, class_name=None, process=None):
        return "WIN"

    def set_focus(self, window):
        pass

    def window_rect(self, window):
        for w, rect in self.class_windows.values():
            if window == w:
                return rect
        return (0, 0, 1000, 800)

    def find_window_by_class(self, win_class):
        entry = self.class_windows.get(win_class)
        return entry[0] if entry else None

    def focused_window_classes(self):
        return self.focus_chain

    def primary_screen(self):
        return self.screen

    def window_dpi(self, window):
        return self.dpi

    def monitor_window_dpi(self, window):
        return getattr(self, "monitor_dpi", self.dpi)

    def grab_screen(self):
        assert self.screen_img is not None, "本用例不应触发图像匹配"
        return self.screen_img, (0, 0)

    def grab_window_to_temp(self, window):
        fd, path = tempfile.mkstemp(prefix="rpa_test_ocr_", suffix=".png")
        os.close(fd)
        if self.window_img is not None:
            import cv2
            cv2.imwrite(path, self.window_img)
        l, t, _r, _b = self.window_rect(window)
        return path, (l, t)

    def move_cursor(self, x, y):
        self.log.append(("move", (x, y)))

    def flash_point(self, x, y, pulses=2, radius=18):
        self.log.append(("flash", (x, y)))

    def click_point(self, window, x, y, button="left", clicks=1):
        self.log.append(("point", (x, y), button) if clicks == 1
                        else ("dbl", (x, y), button))

    def type_focused(self, text):
        self.log.append(("type_focused", text))

    def paste_text(self, text):
        self.log.append(("paste_text", text))

    def send_key(self, name):
        self.log.append(("key", name))

    def send_hotkey(self, combo):
        self.log.append(("hotkey", combo))

    def scroll(self, n, x=None, y=None):
        self.log.append(("scroll", n, x, y))


@contextmanager
def fake_ocr(fn):
    """把 ocr_anchor.ocr_image_items 换成假实现。"""
    import rpa.runtime.ocr_anchor as oa
    old = oa.ocr_image_items
    oa.ocr_image_items = fn
    try:
        yield
    finally:
        oa.ocr_image_items = old


def _bot(drv, timeout=0.2, recording_dir=None, show_clicks=False):
    # 默认关闭点击可视化：flash 现在在点击**后**触发（见 test_click_marker_flash），
    # 断言 log[-1]==point 的用例不该被尾部的 flash 干扰；需要验 flash 的用例显式开启
    b = Bot(driver=drv, timeout=timeout, interval=0.02, recording_dir=recording_dir,
            show_clicks=show_clicks)
    b.activate(title_re="D")
    return b


def _item(text, cx, cy, w=60, h=16):
    return OcrTextItem(text=text, bbox=(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


def test_match_windows() -> None:
    from rpa.runtime.driver import _match_windows
    wins = [
        (1, "Wind金融终端..Alice", "TMasterForm"),
        (2, "参数编辑器 - 每股转增股本", "TfrmIndicationParamsEditor"),
        (3, "别的", "Other"),
    ]
    assert _match_windows(wins, r"参数编辑器.*", "TfrmIndicationParamsEditor") == [2]
    assert _match_windows(wins, r"参数编辑器.*", "WrongClass") == [2]      # 类名错→退回按标题
    assert _match_windows(wins, None, "TMasterForm") == [1]
    assert _match_windows(wins, r"不存在.*", None) == []


def test_same_win_class() -> None:
    from rpa.runtime.driver import _same_win_class
    assert _same_win_class("TfrmSearchGuide2020", "TfrmSearchGuide2020")
    assert _same_win_class("TfrmSearchGuide2021", "TfrmSearchGuide2020")   # 版本尾号漂移容忍
    assert not _same_win_class("TMasterForm", "TfrmSearchGuide2020")
    assert not _same_win_class("TfrmSearchResult", "TfrmSearchGuide2020")
    assert _same_win_class(None, "TfrmX")                                  # 拿不到类名不据此否决


def test_ocr_hit_with_offset() -> None:
    """OCR 命中文本行中心 + 录制偏移（点击点不在文字正中时点回原处）。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("栏目及内容搜索", 500, 400)]):
        _bot(drv).click(ocr="栏目及内容搜索", ocr_off=(30, -5), rel=(0.5, 0.5))
    assert drv.log[-1] == ("point", (530, 395), "left"), drv.log


def test_ocr_position_disambiguation() -> None:
    """同名文本两处（如两个「确定」按钮）→ 按录制相对坐标的期望位置选对的那个。"""
    drv = FakeDriver()
    items = [_item("确定", 200, 600), _item("确定", 800, 600)]
    with fake_ocr(lambda p: items):
        b = _bot(drv)
        b.click(ocr="确定", rel=(0.8, 0.75))     # 期望 (800, 600)
        assert drv.log[-1] == ("point", (800, 600), "left"), drv.log
        b.click(ocr="确定", rel=(0.2, 0.75))     # 期望 (200, 600)
        assert drv.log[-1] == ("point", (200, 600), "left"), drv.log


def test_ocr_edge_reference_left() -> None:
    """树形展开器场景：偏移参照文字**左边缘**。回放时该行被 OCR 合并了尾部文本
    （bbox 变宽、中心右移 120px）也不影响——左边缘不动，仍点到文字左侧的图标。"""
    drv = FakeDriver()
    wide = OcrTextItem(text="财务数据 123.45 6.7%", bbox=(200, 292, 520, 308))
    with fake_ocr(lambda p: [wide]):
        _bot(drv).click(ocr="财务数据", ocr_off=(-18, 0), ocr_from="left", rel=(0.2, 0.375))
    assert drv.log[-1] == ("point", (182, 300), "left"), drv.log   # 中心参照会点到 342


def test_ocr_window_origin_offset() -> None:
    """OCR 坐标是窗口截图坐标，须加窗口原点换回屏幕坐标。"""
    drv = FakeDriver()
    drv.class_windows["TfrmGuide"] = ("GUIDE", (500, 500, 900, 700))
    with fake_ocr(lambda p: [_item("搜索", 100, 50)]):
        _bot(drv).click(ocr="搜索", win_class="TfrmGuide", rel=(0.25, 0.25))
    assert drv.log[-1] == ("point", (600, 550), "left"), drv.log


def test_ocr_polls_until_ready() -> None:
    """文字第 3 次截图才渲染出来 → 轮询等到它。"""
    drv = FakeDriver()
    calls = {"n": 0}

    def late(path):
        calls["n"] += 1
        return [_item("加载完成", 300, 200)] if calls["n"] >= 3 else []

    with fake_ocr(late):
        _bot(drv, timeout=1.0).click(ocr="加载完成", rel=(0.3, 0.25))
    assert calls["n"] >= 3 and drv.log[-1] == ("point", (300, 200), "left"), (calls, drv.log)


def test_ocr_far_hit_rejected() -> None:
    """OCR 命中点离期望位置离谱（动态文本误匹配的典型症状）→ 拒用，坐标兜底。"""
    drv = FakeDriver()
    # 文本完全匹配，但出现在窗口右下角(990,700)；期望位置 rel→(500,200)
    with fake_ocr(lambda p: [_item("十大股东明细", 990, 700)]):
        _bot(drv, timeout=0.1).click(ocr="十大股东明细", rel=(0.5, 0.25))
    assert drv.log[-1] == ("point", (500, 200), "left"), drv.log


def test_ocr_down_falls_to_coord() -> None:
    """OCR 服务不可用 → 超时后相对坐标兜底，不整段崩。"""
    drv = FakeDriver()

    def broken(path):
        raise ConnectionError("ocr down")

    with fake_ocr(broken):
        _bot(drv, timeout=0.1).click(ocr="不可达", rel=(0.5, 0.25))
    assert drv.log[-1] == ("point", (500, 200), "left"), drv.log


def test_image_template_with_offset() -> None:
    """真 cv2 模板匹配：命中中心 + img_off 偏移。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(42)
    screen = np.full((400, 600, 3), 100, dtype=np.uint8)
    patch = rng.integers(0, 255, size=(24, 30, 3), dtype=np.uint8)
    screen[100:124, 150:180] = patch                    # 中心 (165, 112)

    with tempfile.TemporaryDirectory() as d:
        cv2.imwrite(str(Path(d) / "tpl_01.png"), patch)
        drv = FakeDriver()
        drv.screen_img = screen
        with fake_ocr(lambda p: []):                    # OCR 无结果 → 落到图像
            _bot(drv, timeout=0.3, recording_dir=d).click(
                ocr="不存在的字", image="tpl_01.png", img_off=(5, 3), rel=(0.27, 0.14))
    assert drv.log[-1][0] == "point", drv.log
    (x, y) = drv.log[-1][1]
    assert abs(x - 170) <= 2 and abs(y - 115) <= 2, drv.log


def test_rel_uses_recorded_window_frame() -> None:
    """rel 是相对**录制窗口**(引导窗)录的，坐标兜底必须按找到的引导窗矩形换算。"""
    drv = FakeDriver()
    drv.class_windows["TfrmSearchGuide2020"] = ("GUIDE", (500, 500, 900, 700))
    _bot(drv, timeout=0.1).click(win_class="TfrmSearchGuide2020", rel=(0.5, 0.5))
    assert drv.log[-1] == ("point", (700, 600), "left"), drv.log   # 引导窗中心，非主窗中心


def test_raw_when_frame_missing() -> None:
    """录制参照窗口回放时不存在（点击才弹出的浮层）→ rel 失效 → 用录制绝对坐标。"""
    drv = FakeDriver()
    _bot(drv, timeout=0.1).click(win_class="TfrmGone", rel=(0.43, 0.95), raw=(825, 982))
    assert drv.log[-1] == ("point", (825, 982), "left"), drv.log


def test_raw_scaled_by_resolution() -> None:
    """换分辨率回放：raw 绝对坐标按 当前/录制 主屏比例缩放。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 96}}), encoding="utf-8")
        drv = FakeDriver()
        drv.screen = (3840, 2160)                       # 当前是 4K
        _bot(drv, timeout=0.1, recording_dir=d).click(win_class="TfrmGone",
                                                      rel=(0.1, 0.1), raw=(400, 300))
    assert drv.log[-1] == ("point", (800, 600), "left"), drv.log


def test_dpi_source_monitor_uses_monitor_dpi() -> None:
    """dpi_source='monitor' 的录制（用显示器有效 DPI）回放时，当前 DPI 也取显示器
    DPI（与录制同口径）——否则对 DPI-unaware 应用（窗口 DPI 恒 96）会误算 dpi_r：
    同 150% 回放本该 dpi_r=1.0 不动，误用窗口 96 会算成 0.667 把坐标缩错。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 144,
                     "dpi_source": "monitor"}}), encoding="utf-8")
        drv = FakeDriver()
        drv.dpi = 96                 # 窗口 DPI：Wind unaware 恒 96（陷阱值）
        drv.monitor_dpi = 144        # 显示器有效 DPI：当前真实 150%
        drv.class_windows["TMasterForm"] = ("MAIN", (0, 0, 1920, 1080))
        b = _bot(drv, timeout=0.1, recording_dir=d)
        # 录制在 144（150%）、当前也 144（150%）→ 同口径 dpi_r=1.0 → 不做跨 DPI 换算
        b.click(win_class="TMasterForm", win_rect=(0, 0, 1920, 1080), win_dpi=144,
                rel=(0.3125, 0.2778), raw=(600, 300))
        # 正确：rel×窗口=(600,300)。若错用窗口 DPI 96 → dpi_r=0.667 → 边缘锚定缩成 (400,200)
        assert drv.log[-1] == ("point", (600, 300), "left"), drv.log


def test_cross_dpi_edge_anchored_coord() -> None:
    """150% 录 → 100% 放（同屏物理分辨率不变，res_ratio=1）：UI 内容缩到 2/3，
    rel 在最大化主窗上必偏。新脚本携带 win_rect/win_dpi → 坐标兜底按
    「窗口内偏移 × DPI 比、各轴锚最近窗口边缘」换算：左上区目标缩向左上，
    右下贴边目标跟右下边走。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 144}}), encoding="utf-8")
        drv = FakeDriver()
        drv.dpi = 96
        drv.class_windows["TMasterForm"] = ("MAIN", (0, 0, 1920, 1080))
        b = _bot(drv, timeout=0.1, recording_dir=d)
        b.click(win_class="TMasterForm", win_rect=(0, 0, 1920, 1080), win_dpi=144,
                rel=(0.3125, 0.2778), raw=(600, 300))
        assert drv.log[-1] == ("point", (400, 200), "left"), drv.log   # 600·⅔, 300·⅔
        b.click(win_class="TMasterForm", win_rect=(0, 0, 1920, 1080), win_dpi=144,
                rel=(0.9375, 0.9259), raw=(1800, 1000))
        # 距右边 120·⅔=80 → x=1840；距下边 80·⅔≈53 → y=1027
        assert drv.log[-1] == ("point", (1840, 1027), "left"), drv.log

        # 同 DPI（win_dpi=96）：跨 DPI 换算不启用，仍走 rel 原逻辑
        drv2 = FakeDriver()
        drv2.class_windows["TMasterForm"] = ("MAIN", (0, 0, 1920, 1080))
        _bot(drv2, timeout=0.1).click(win_class="TMasterForm",
                                      win_rect=(0, 0, 1920, 1080), win_dpi=96,
                                      rel=(0.3125, 0.2778), raw=(600, 300))
        assert drv2.log[-1] == ("point", (600, 300), "left"), drv2.log


def test_cross_dpi_raw_fallback_scaled_by_dpi() -> None:
    """参照窗口不存在时的 raw 兜底：同屏 150% 录 → 100% 放，分辨率没变
    （res_ratio=1 帮不上忙），内容缩到 2/3 → raw 按 DPI 比缩放（锚最近屏幕边缘）。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 144}}), encoding="utf-8")
        drv = FakeDriver()
        drv.dpi = 96
        _bot(drv, timeout=0.1, recording_dir=d).click(
            win_class="TfrmGone", win_dpi=144, rel=(0.21, 0.28), raw=(400, 300))
    assert drv.log[-1] == ("point", (267, 200), "left"), drv.log


def test_cross_dpi_expected_point_guides_ocr() -> None:
    """跨 DPI 回放时**期望位置**也按 DPI 换算：同名文本两处时，选换算后位置
    附近的那个——rel 期望仍指向 150% 时代的位置会消歧到错的一边。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 144}}), encoding="utf-8")
        drv = FakeDriver()
        drv.dpi = 96
        items = [_item("确定", 450, 300), _item("确定", 300, 200)]
        with fake_ocr(lambda p: items):
            b = _bot(drv, recording_dir=d)
            # 录制点击 (450,300)@144dpi → 当前应在 (300,200)；rel 期望=旧位置(450,300)
            b.click(ocr="确定", win_rect=(0, 0, 1000, 800), win_dpi=144,
                    rel=(0.45, 0.375), raw=(450, 300))
        assert drv.log[-1] == ("point", (300, 200), "left"), drv.log


def test_ocr_upscale_low_dpi_maps_back() -> None:
    """低 DPI 回放的小字增强：当前窗口 DPI(96) < 录制 DPI(144) → OCR 截图先放大
    1.5 倍再识别（小字漏识别是跨 DPI 下 OCR 锚点失效主因），坐标除回原图。"""
    import numpy as np

    drv = FakeDriver()
    drv.dpi = 96
    drv.window_img = np.full((200, 300, 3), 255, dtype=np.uint8)
    sizes = []

    def fake(path):
        from PIL import Image
        with Image.open(path) as im:
            sizes.append(im.size)
        return [_item("搜索", 150, 60)]           # 放大 1.5 倍坐标系里的位置

    with fake_ocr(fake):
        _bot(drv).click(ocr="搜索", win_dpi=144, rel=(0.1, 0.05))
    assert sizes and sizes[0] == (450, 300), sizes          # OCR 收到的是放大图
    assert drv.log[-1] == ("point", (100, 40), "left"), drv.log   # 坐标已除回


def test_ocr_merged_row_subspan() -> None:
    """OCR 行合并的中心参照修正：录制点的 '财务数据' 回放被并进
    '财务数据 123.45 6.7%' 一整行——整行中心右移半个尾巴宽，按行中心点击会
    点到行情数字上。目标子串按字符占位（CJK=2 单位）估算区间，点子串中心。"""
    drv = FakeDriver()
    merged = OcrTextItem(text="财务数据 123.45 6.7%", bbox=(200, 292, 520, 308))
    with fake_ocr(lambda p: [merged]):
        _bot(drv).click(ocr="财务数据", rel=(0.264, 0.375))
    # 子串区间 (200,328) → 中心 264；整行中心是 360（会点到 '123.45' 上）
    assert drv.log[-1] == ("point", (264, 300), "left"), drv.log

    # 合并按钮行：'确定(0)取消(C)' 的行中心落在两个按钮**之间**——必须点
    # '确定' 子串的中心
    drv2 = FakeDriver()
    row = OcrTextItem(text="确定(0)取消(C)", bbox=(300, 392, 440, 408))
    with fake_ocr(lambda p: [row]):
        _bot(drv2).click(ocr="确定", rel=(0.32, 0.5))
    (x, y) = drv2.log[-1][1]
    assert y == 400 and x < 370, drv2.log          # 370=整行中心（两按钮之间）
    assert drv2.log[-1] == ("point", (320, 400), "left"), drv2.log

    # 短尾缀（'确定(O)' 仅 +3 个有效字符）不启用子串插值：整行参照本就落在
    # 控件内，行为与旧版完全一致（test_popup_exact_text_beats_context_veto 同款）
    drv3 = FakeDriver()
    with fake_ocr(lambda p: [_item("确定(O)", 620, 355, w=52, h=18)]):
        _bot(drv3).click(ocr="确定", rel=(0.62, 0.44))
    assert drv3.log[-1] == ("point", (620, 355), "left"), drv3.log


def test_park_cursor_popup_at_screen_edge() -> None:
    """弹层贴屏幕右下角：越界的停靠角会被 SetCursorPos 夹回屏内——旧逻辑可能
    恰好夹回弹层里（悬停高亮跟着光标跑，锚点图/模板被破坏）。修正后先夹到
    屏内、再剔除仍在弹层内的角。"""
    drv = FakeDriver()
    drv.class_windows["ComboLBox"] = ("LB", (1770, 900, 1920, 1080))   # 贴右下角
    with fake_ocr(lambda p: [_item("2025", 37, 30, w=40, h=16)]):
        _bot(drv).click(ocr="2025", win_class="ComboLBox", rel=(0.05, 0.05))
    moves = [op for op in drv.log if op[0] == "move"]
    assert moves, drv.log
    mx, my = moves[0][1]
    assert 0 <= mx < 1920 and 0 <= my < 1080, f"停靠点越界（会被 OS 夹到未知位置）: {moves}"
    assert not (1770 <= mx <= 1920 and 900 <= my <= 1080), \
        f"停靠点在弹层内 ({mx},{my})：会悬停到选项行"
    assert moves[0] == ("move", (1730, 1077)), drv.log
    # OCR 命中：弹层图内 (37,30) + 原点 (1770,900) = 屏幕 (1807,930)
    assert drv.log[-1] == ("point", (1807, 930), "left"), drv.log


def test_scroll_coords_scaled() -> None:
    """滚动锚点也是录制坐标：跨 DPI 按屏幕边缘锚定缩放，换分辨率按比例缩放
    ——否则回放时悬在别的面板（甚至窗口外）上滚。"""
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 144}}), encoding="utf-8")
        drv = FakeDriver()
        drv.dpi = 96
        _bot(drv, timeout=0.1, recording_dir=d).scroll(3, 600, 300)
    assert drv.log[-1] == ("scroll", 3, 400, 200), drv.log     # ×2/3 DPI 缩放

    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "recording.json").write_text(json.dumps(
            {"env": {"screen": [1920, 1080], "primary_dpi": 96}}), encoding="utf-8")
        drv2 = FakeDriver()
        drv2.screen = (3840, 2160)                             # 换 4K，DPI 不变
        _bot(drv2, timeout=0.1, recording_dir=d).scroll(-2, 600, 300)
    assert drv2.log[-1] == ("scroll", -2, 1200, 600), drv2.log


def test_ocr_transient_retry() -> None:
    """OCR 服务瞬时抖动（连接被重置，快速失败）→ ocr_image_items 内部重试一次
    ——edit_row 等长流程中途一次网络抖动不该把整组参数带崩。"""
    import rpa.runtime.ocr_anchor as oa
    calls = {"n": 0}

    class FlakyProvider:
        def recognize(self, path):
            calls["n"] += 1
            if calls["n"] == 1:
                raise oa.OcrTransportError("connection reset")
            return []

    old = oa.get_ocr_provider
    oa.get_ocr_provider = lambda config, wind_url_override=None: FlakyProvider()
    try:
        items = oa.ocr_image_items("dummy.png")
    finally:
        oa.get_ocr_provider = old
    assert calls["n"] == 2 and items == [], (calls, items)


def test_ocr_business_failure_is_not_retried() -> None:
    """配额、鉴权等业务错误由调用方处理，不应被运行时当作网络抖动重试。"""
    import rpa.runtime.ocr_anchor as oa
    calls = {"n": 0}

    class FailedProvider:
        def recognize(self, path):
            calls["n"] += 1
            raise oa.OcrServiceError("quota exceeded", code=17)

    old = oa.get_ocr_provider
    oa.get_ocr_provider = lambda config, wind_url_override=None: FailedProvider()
    try:
        try:
            oa.ocr_image_items("dummy.png")
        except oa.OcrServiceError:
            pass
        else:
            raise AssertionError("OCR 业务错误应原样抛出")
    finally:
        oa.get_ocr_provider = old
    assert calls["n"] == 1, calls


def test_type_focus_guard() -> None:
    """键入前验焦点：焦点窗口类链不含录制窗口类 → 拒绝键入(明确报错)；正确则放行。"""
    drv = FakeDriver()
    b = _bot(drv, timeout=0.1)
    kw = dict(win_class="TfrmSearchGuide2020", rel=(0.5, 0.5))
    drv.focus_chain = ["TEdit", "TfrmSearchResult", "TMasterForm"]      # 焦点被键盘精灵抢走
    try:
        b.type("十大股东明细", **kw)
        raise AssertionError("焦点不符应拒绝键入")
    except RuntimeError as e:
        assert "焦点校验失败" in str(e), e
    assert not any(op[0] in ("type_focused", "paste_text") for op in drv.log), drv.log  # 确实没打字

    drv.focus_chain = ["TEdit", "TfrmSearchGuide2020", "TMasterForm"]   # 焦点落对了
    b.type("十大股东明细", **kw)
    assert drv.log[-1] == ("paste_text", "十大股东明细"), drv.log


def test_type_no_anchor_verifies_then_types() -> None:
    """输入步无定位锚点（新录制的常态）：不点击移焦，win_class 校验后直接键入。"""
    drv = FakeDriver()
    b = _bot(drv, timeout=0.1)
    drv.focus_chain = ["TEdit", "TfrmSearchGuide2020"]
    b.type("688697", win_class="TfrmSearchGuide2020")
    assert drv.log[-1] == ("paste_text", "688697"), drv.log
    assert not any(op[0] == "point" for op in drv.log), "无锚点键入不应点击"

    drv.focus_chain = ["TEdit", "TMasterForm"]          # 焦点不在录制窗口
    try:
        b.type("688697", win_class="TfrmSearchGuide2020")
        raise AssertionError("焦点不符应拒绝键入")
    except RuntimeError as e:
        assert "焦点校验失败" in str(e), e


def test_type_no_control_uses_focus() -> None:
    drv = FakeDriver()
    b = Bot(driver=drv, timeout=5.0, interval=0.02)
    b.activate(title_re="D")
    t0 = time.monotonic()
    b.type("688691")                    # 无任何 kwargs
    assert time.monotonic() - t0 < 1.0, "不应轮询死等"
    assert drv.log[-1] == ("paste_text", "688691"), drv.log


def test_type_can_use_keyboard_mode() -> None:
    drv = FakeDriver()
    b = Bot(driver=drv, timeout=5.0, interval=0.02)
    b.activate(title_re="D")
    b.type("688691", mode="keys")
    assert drv.log[-1] == ("type_focused", "688691"), drv.log


def test_hotkey_runtime_action() -> None:
    drv = FakeDriver()
    b = Bot(driver=drv, timeout=5.0, interval=0.02)
    b.activate(title_re="D")
    b.hotkey("ctrl+v")
    assert drv.log[-1] == ("hotkey", "ctrl+v"), drv.log


def test_stop_interrupts_playback() -> None:
    """回放期间请求停止后，后续动作抛 KeyboardInterrupt 且不再执行点击。"""
    drv = FakeDriver()
    b = _bot(drv, timeout=0.1)
    b.stop()
    try:
        b.click(rel=(0.5, 0.5))
        raise AssertionError("stop 后应中断回放")
    except KeyboardInterrupt as e:
        assert "停止" in str(e), e
    assert not drv.log, drv.log


def test_double_click() -> None:
    """double_click 走同一套定位链，落到 clicks=2 的点击。"""
    drv = FakeDriver()
    b = _bot(drv, timeout=0.1)
    b.double_click(rel=(0.5, 0.25))
    assert drv.log[-1] == ("dbl", (500, 200), "left"), drv.log
    with fake_ocr(lambda p: [_item("十大股东明细", 300, 200)]):
        b.double_click(ocr="十大股东明细", rel=(0.3, 0.25))
    assert drv.log[-1] == ("dbl", (300, 200), "left"), drv.log


def test_select_by_text_in_dropdown() -> None:
    """select：用参数值文本在下拉弹窗(ComboLBox)里 OCR 定位并点击；
    弹窗不存在/文字找不到 → 明确报错，绝不坐标兜底误选旧值。"""
    drv = FakeDriver()
    drv.class_windows["ComboLBox"] = ("POPUP", (900, 580, 1000, 700))
    with fake_ocr(lambda p: [_item("中报", 50, 40)]):    # 弹窗内坐标 (50,40)
        b = _bot(drv)
        b.select("中报", win_class="ComboLBox", rel=(0.5, 0.5), raw=(939, 603))
    assert drv.log[-1] == ("point", (950, 620), "left"), drv.log   # 弹窗原点(900,580)+文本中心

    # 弹窗不存在（组合框没点开）→ 轮询超时 → 拒绝坐标兜底，明确报错
    drv2 = FakeDriver()
    with fake_ocr(lambda p: [_item("中报", 50, 40)]):
        b2 = _bot(drv2, timeout=0.1)
        try:
            b2.select("中报", win_class="ComboLBox", rel=(0.5, 0.5), raw=(939, 603))
            raise AssertionError("弹窗不存在应报错")
        except RuntimeError as e:
            assert "中报" in str(e), e
    assert not any(op[0] == "point" for op in drv2.log), drv2.log  # 确实没乱点


def test_ocr_context_disambiguation() -> None:
    """同名文本两处、"就近"会选错 → 用录制锚点图比对候选周边环境，选环境相符的。
    （典型场景：组合框显示值与下拉里的同名选项挨得很近）"""
    import cv2
    import numpy as np

    # 合成窗口截图：两处一模一样的"文字块"，A 周边空白，B 周边有列表边框
    screen = np.full((360, 500, 3), 235, dtype=np.uint8)
    for y in (100, 260):
        screen[y - 6:y + 6, 90:150] = 40                    # 文字块（A@(120,100) B@(120,260)）
    cv2.rectangle(screen, (40, 220), (220, 320), (90, 90, 90), 2)   # B 的列表边框

    with tempfile.TemporaryDirectory() as rec:
        # 录制锚点图 = 录制时 B 的周边（含边框环境）；点击点在图内 (90, 60)
        anchor = screen[200:320, 30:210].copy()             # B 文字中心 (120,260) → 图内 (90,60)
        cv2.imwrite(str(Path(rec) / "ocr_05.png"), anchor)

        drv = FakeDriver()
        drv.window_img = screen
        items = [_item("确定", 120, 100), _item("确定", 120, 260)]
        with fake_ocr(lambda p: items):
            b = _bot(drv, recording_dir=rec)
            # rel 期望位置故意靠近 A（就近消歧必选错）→ 锚点环境比对应选 B
            b.click(ocr="确定", rel=(0.12, 0.125), anchor="ocr_05.png", anchor_at=(90, 60))
        assert drv.log[-1] == ("point", (120, 260), "left"), drv.log


def test_click_ocr_rec_override() -> None:
    """点击可选参数：没改=原行为（兜底可用）；改了=严格按新文字定位，
    图像模板弃用、找不到报错，绝不点回旧目标。"""
    drv = FakeDriver()
    b = _bot(drv, timeout=0.1)
    # ① 参数没改：OCR 失败也允许坐标兜底（与普通点击一致）
    with fake_ocr(lambda p: []):
        b.click(ocr="不合格", ocr_rec="不合格", rel=(0.5, 0.25), raw=(500, 200))
    assert drv.log[-1] == ("point", (500, 200), "left"), drv.log

    # ② 参数改成"合格"：屏幕上有 → 按新文字命中（旧值文本在别处也不受干扰）
    items = [_item("合格", 480, 300), _item("不合格", 480, 260)]
    with fake_ocr(lambda p: items):
        b.click(ocr="合格", ocr_rec="不合格", ocr_off=(0, 0),
                image="tpl_02.png", rel=(0.48, 0.33), raw=(475, 265))
    assert drv.log[-1] == ("point", (480, 300), "left"), drv.log

    # ③ 参数改了但屏幕上没有该文字 → 报错，不坐标兜底
    with fake_ocr(lambda p: []):
        try:
            b.click(ocr="不存在的选项", ocr_rec="不合格", rel=(0.5, 0.25), raw=(500, 200))
            raise AssertionError("覆盖后找不到文字应报错")
        except RuntimeError as e:
            assert "不存在的选项" in str(e), e
    clicks = [op for op in drv.log if op[0] == "point"]
    assert clicks[-1] == ("point", (480, 300), "left"), "不应产生新的点击"


def test_strict_scroll_search_finds_hidden_option() -> None:
    """参数覆盖后选项不在下拉可视区 → 在期望位置滚动翻找后命中；期间绝不坐标兜底。"""
    drv = FakeDriver()
    seen = {"scrolls": 0}

    def scroll(n, x=None, y=None):
        drv.log.append(("scroll", n, x, y))
        seen["scrolls"] += 1

    drv.scroll = scroll

    def items(path):        # 滚了两轮之后 "2015" 才滚进可视区
        return [_item("2015", 500, 400)] if seen["scrolls"] >= 2 else []

    with fake_ocr(items):
        _bot(drv, timeout=0.1).click(ocr="2015", ocr_rec="2025", image="tpl_x.png",
                                     rel=(0.5, 0.5), raw=(500, 400))
    assert seen["scrolls"] >= 2, drv.log
    assert drv.log[-1] == ("point", (500, 400), "left"), drv.log
    # 滚动发生在期望位置（下拉列表处）
    assert any(op[0] == "scroll" and op[2:] == (500, 400) for op in drv.log), drv.log


def test_select_post_verify_retry_then_fail() -> None:
    """select 带 verify_rel（组合框位置）：点完回读该位置附近——所选值出现→通过；
    不出现→重新定位再点一次→仍不出现→报错（宁可失败不带错跑完）。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("中报", 500, 400)]):
        b = _bot(drv)
        b.select("中报", rel=(0.5, 0.5), verify_rel=(0.5, 0.5))   # 显示值就在附近 → 通过
        pts0 = [op for op in drv.log if op[0] == "point"]
        assert pts0 == [("point", (500, 400), "left")], drv.log

        try:                       # verify 点(50,40) 距 '中报'(500,400) 遥远 → 后验不通过
            b.select("中报", rel=(0.5, 0.5), verify_rel=(0.05, 0.05))
            raise AssertionError("后验应失败")
        except RuntimeError as e:
            assert "后验失败" in str(e), e
    pts = [op for op in drv.log if op[0] == "point"]
    assert len(pts) == 3, drv.log      # 通过 1 次 + 失败路径点了 2 次（初点+重试）


def test_short_anchor_exact_only() -> None:
    """单字符锚点（日期清空钮⊗被 OCR 读成 '+'）：包含匹配一律不可信——
    状态栏 '+74.72' 满屏都是；只认精确命中。"""
    from rpa.runtime.ocr_anchor import pick_items
    items = [_item("+74.72", 300, 900), _item("+0.23%", 500, 900), _item("+", 500, 400)]
    got = pick_items(items, "+")
    assert [i.text for i in got] == ["+"], got


def test_ocr_context_floor_rejects_spurious() -> None:
    """有锚点环境图、候选（哪怕仅 1 个）的周边环境都不像录制现场（相似度<下限）→
    整体拒用 OCR 降级坐标——真实事故：'+' 伪命中状态栏 '+74.72'(相似度 0.04)、
    距离 731px 恰好没超距离闸(764px)，点开了分时K线窗。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(7)
    screen = np.full((360, 500, 3), 235, dtype=np.uint8)      # 界面平坦
    screen[300:312, 60:120] = 40                              # 底部"伪 +74.72"文本块
    with tempfile.TemporaryDirectory() as rec:
        anchor = rng.integers(0, 255, size=(120, 180, 3), dtype=np.uint8)  # 录制环境=强纹理
        cv2.imwrite(str(Path(rec) / "ocr_03.png"), anchor)
        drv = FakeDriver()
        drv.window_img = screen
        items = [_item("+74.72", 90, 306)]                    # 距期望点 310px < 距离闸 448px
        with fake_ocr(lambda p: items):
            b = _bot(drv, timeout=0.1, recording_dir=rec)
            b.click(ocr="+74.72", rel=(0.4, 0.375), anchor="ocr_03.png", anchor_at=(90, 60))
    # 距离闸拦不住它，环境相似度下限拦住 → rel 兜底 (400,300)，没点 (90,306)
    assert drv.log[-1] == ("point", (400, 300), "left"), drv.log


def test_image_ambiguous_falls_to_rel() -> None:
    """模板过阈值命中爆量（悬停才出现的⊗清空钮回放时不存在，梯度跟满屏图标都像）
    → 弃用图像降级 rel（录制原位）。真实事故回归：三组相同日期字段点串组、日期填反。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(11)
    tile = rng.integers(0, 255, size=(16, 16, 3), dtype=np.uint8)
    with tempfile.TemporaryDirectory() as d:
        cv2.imwrite(str(Path(d) / "tpl_02.png"), tile)
        drv = FakeDriver()
        drv.screen_img = np.tile(tile, (40, 70, 1))     # 640×1120 满屏同款纹理
        with fake_ocr(lambda p: []):
            _bot(drv, timeout=0.1, recording_dir=d).click(
                image="tpl_02.png", rel=(0.6161, 0.451))
    assert drv.log[-1] == ("point", (616, 360), "left"), drv.log   # rel 兜底=录制原位


def test_image_far_hit_rejected() -> None:
    """图像唯一命中点离期望位置离谱（相似纹理误匹配）→ 与 OCR 同款距离闸拒用，
    降级 rel。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(5)
    patch = rng.integers(0, 255, size=(24, 30, 3), dtype=np.uint8)
    screen = np.full((800, 1000, 3), 100, dtype=np.uint8)
    screen[688:712, 885:915] = patch                    # 唯一命中 @(900,700)
    with tempfile.TemporaryDirectory() as d:
        cv2.imwrite(str(Path(d) / "tpl_x.png"), patch)
        drv = FakeDriver()
        drv.screen_img = screen
        with fake_ocr(lambda p: []):
            _bot(drv, timeout=0.1, recording_dir=d).click(
                image="tpl_x.png", rel=(0.1, 0.1))      # 期望 (100,80)，距命中约 1030px
    assert drv.log[-1] == ("point", (100, 80), "left"), drv.log


def test_park_cursor_before_locator_shot() -> None:
    """OCR/图像定位截屏前光标停靠到离期望点最远的窗口角落（内缩 40px）：
    上一步点击残留的悬浮提示/hover 高亮不再遮挡本步目标。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("确定", 900, 720)]):
        _bot(drv).click(ocr="确定", rel=(0.9, 0.9))       # 期望点(900,720)，窗口(0,0,1000,800)
    moves = [op for op in drv.log if op[0] == "move"]
    assert moves and moves[0] == ("move", (40, 40)), drv.log   # 最远角 = 左上
    assert drv.log.index(moves[0]) < drv.log.index(("point", (900, 720), "left")), \
        "停靠必须发生在点击前"

    drv2 = FakeDriver()                                    # 纯坐标步：无截图定位，不停靠
    _bot(drv2, timeout=0.1).click(rel=(0.5, 0.5))
    assert not any(op[0] == "move" for op in drv2.log), drv2.log


def test_park_cursor_outside_hover_popup() -> None:
    """列表类弹层（ComboLBox）内没有死区：光标停在里面=悬停某一行 → 选中高亮
    跟着光标跑，破坏锚点图/模板里的高亮位置（真实事故：停靠点恰在年份下拉的
    2019 行，蓝色高亮挪过去，蓝底'2025'模板把点击吸到 2019）→ 必须停到弹层外。"""
    drv = FakeDriver()
    drv.class_windows["ComboLBox"] = ("LB", (899, 571, 1099, 763))
    with fake_ocr(lambda p: [_item("2025", 37, 30, w=40, h=16)]):
        _bot(drv).click(ocr="2025", win_class="ComboLBox", rel=(0.3, 0.9))
    moves = [op for op in drv.log if op[0] == "move"]
    assert moves, drv.log
    mx, my = moves[0][1]
    assert not (899 <= mx <= 1099 and 571 <= my <= 763), \
        f"光标停进了弹层内部 ({mx},{my})：会悬停到某个选项行"
    assert moves[0] == ("move", (1139, 531)), drv.log      # 弹层外、离期望点最远的角
    # OCR 命中：图内 (37,30) + 弹层原点 (899,571) = 屏幕 (936,601)
    assert drv.log[-1] == ("point", (936, 601), "left"), drv.log


def test_popup_exact_text_beats_context_veto() -> None:
    """小弹层内唯一精确文字命中不被锚点环境比对否决：锚点图录自鼠标悬停目标行时
    （带选中高亮），回放高亮位置不同 → 环境相似度掉到下限之下是预期内的；此时必须
    信 OCR 文字，不得降级图像/坐标（真实事故：正确的 '2025' 命中被否决后，
    蓝底模板把点击吸到高亮恰好所在的 2019 行）。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(3)
    with tempfile.TemporaryDirectory() as rec:
        # 录制锚点图=强纹理（模拟带高亮的现场），回放弹层=平坦 → 相似度必然 < 下限
        anchor = rng.integers(0, 255, size=(120, 180, 3), dtype=np.uint8)
        cv2.imwrite(str(Path(rec) / "ocr_04.png"), anchor)
        drv = FakeDriver()
        drv.class_windows["ComboLBox"] = ("LB", (899, 571, 1099, 763))
        drv.window_img = np.full((192, 200, 3), 235, dtype=np.uint8)
        with fake_ocr(lambda p: [_item("2025", 37, 30, w=40, h=16)]):
            b = _bot(drv, timeout=0.1, recording_dir=rec)
            b.click(ocr="2025", win_class="ComboLBox", rel=(0.5, 0.9),
                    anchor="ocr_04.png", anchor_at=(90, 60))
        # 信 OCR：点 (936,601)；被否决则会 rel 兜底点到 (999,743)
        assert drv.log[-1] == ("point", (936, 601), "left"), drv.log

        # 同条件但参照窗口是**大窗口**（win_class 找不到 → 退回 1000×800 主窗）：
        # 例外不适用，环境否决照旧生效 → rel 兜底（防行情数字伪命中的老防线不动）
        drv2 = FakeDriver()
        drv2.window_img = np.full((800, 1000, 3), 235, dtype=np.uint8)
        with fake_ocr(lambda p: [_item("2025", 90, 306)]):
            b2 = _bot(drv2, timeout=0.1, recording_dir=rec)
            b2.click(ocr="2025", rel=(0.4, 0.375), anchor="ocr_04.png",
                     anchor_at=(90, 60))
        assert drv2.log[-1] == ("point", (400, 300), "left"), drv2.log

        # **对话框按钮**例外：大窗口里唯一精确的 确定(O)——换指标后编辑器变体
        # 不同，按钮周边环境必掉分；唯一精确命中必须仍走文字（真实事故：
        # 确定 被否决 → rel 按旧变体高度兜底点空，编辑器没关掉）
        drv3 = FakeDriver()
        drv3.window_img = np.full((800, 1000, 3), 235, dtype=np.uint8)
        with fake_ocr(lambda p: [_item("确定(O)", 620, 355, w=52, h=18)]):
            b3 = _bot(drv3, timeout=0.1, recording_dir=rec)
            b3.click(ocr="确定", rel=(0.6, 0.38), anchor="ocr_04.png",
                     anchor_at=(90, 60))
        assert drv3.log[-1] == ("point", (620, 355), "left"), drv3.log

        # **稳定长文本**例外：跨机器回放布局不同，真命中环境相似度掉到 0.16——
        # 唯一精确命中 UI 标签（'按拼音查找指标'）必须仍走文字（真实事故：
        # 被否决后 rel 兜底继承对话框位移 +96，点到下方的私募基金面板）
        drv4 = FakeDriver()
        drv4.window_img = np.full((800, 1000, 3), 235, dtype=np.uint8)
        with fake_ocr(lambda p: [_item("按拼音查找指标", 130, 620, w=100, h=16)]):
            b4 = _bot(drv4, timeout=0.1, recording_dir=rec)
            b4.click(ocr="按拼音查找指标", rel=(0.16, 0.77), anchor="ocr_04.png",
                     anchor_at=(90, 60))
        assert drv4.log[-1] == ("point", (130, 620), "left"), drv4.log


def test_edit_row_paths() -> None:
    """edit_row 通用行执行器：①组合框（点显示值→开下拉→严格选→回读校验）；
    ②值已是显示值→跳过；③单选选项可见→直接点；④日期值→点自定义钮→输入框→
    Ctrl+A 替换键入。全程实时 OCR，不依赖录制锚点——编辑器变体（选项集/行高
    不同）也能操作。"""
    drv = FakeDriver()
    state = {"open": False, "value": "前端"}

    def items(path):
        base = [_item("参数编辑器-测试", 830, 470, w=180, h=18),
                _item("收费类型", 750, 540, w=64, h=18),
                _item(state["value"], 900, 540, w=40, h=18),
                _item("交易日期", 750, 640, w=64, h=18),   # 标签垂直居中于组（布局不变量）
                _item("截止日1月前", 940, 600, w=90, h=16),
                _item("本年初", 930, 646, w=48, h=16),
                _item("请选择日期", 940, 676, w=80, h=16),
                _item("确定", 1100, 720, w=40, h=18)]
        if state["open"]:
            base += [_item("前端", 900, 580, w=40, h=16),
                     _item("后端", 900, 610, w=40, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (900, 540):
            state["open"] = True                       # 点显示值 → 下拉展开
        elif state["open"] and (x, y) in ((900, 580), (900, 610)):
            state["value"] = "后端" if y == 610 else "前端"
            state["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        b = _bot(drv)
        b.edit_row("收费类型", "后端")                 # ① 组合框
        assert state["value"] == "后端" and not state["open"], state
        b.edit_row("收费类型", "后端")                 # ② 值==显示值：点开→点回同值收回
        assert state["value"] == "后端" and not state["open"], state
        b.edit_row("交易日期", "本年初")               # ③ 单选选项直接点
        assert drv.log[-1] == ("point", (930, 646), "left"), drv.log
        b.edit_row("交易日期", "2024-05-05")           # ④ 日期输入
    pts = [op for op in drv.log if op[0] == "point"]
    assert pts[-3] == ("point", (874, 676), "left"), drv.log   # 自定义钮（x1-26）
    assert pts[-2] == ("point", (940, 676), "left"), drv.log   # 输入框
    # 提交=再点一次自定义钮（夺焦即提交）：不用回车（部分变体=默认按钮直接
    # 关框），也不用 Tab（焦点落到确定按钮 → 聚焦高亮让按钮文字 OCR 读不出）
    assert pts[-1] == ("point", (874, 676), "left"), drv.log
    keys = [op for op in drv.log if op[0] in ("key", "type_focused")]
    assert keys[-2:] == [("key", "ctrl+a"), ("type_focused", "2024-05-05")], keys


def test_edit_row_dialog_gating() -> None:
    """真实事故回归：背景表格列头/对话框右侧露出的数据也会被 OCR 出来
    （'收费类型' 同名列头、行内混入表格数字）→ edit_row 用「参数编辑器…确定」
    圈出对话框盒子，只在盒内找标签/行内元素。"""
    drv = FakeDriver()
    state = {"open": False, "value": "前端"}

    def items(path):
        base = [
            _item("收费类型", 400, 100, w=64, h=18),        # 背景表格列头（同名！）
            _item("前端", 470, 100, w=36, h=18),            # 列头残片
            _item("参数编辑器-最高认购费率", 800, 385, w=180, h=18),
            _item("收费类型", 750, 440, w=64, h=18),        # 对话框里的真标签
            _item(state["value"], 890, 440, w=40, h=18),
            _item("<", 1000, 440, w=12, h=14),              # 下拉箭头读成 '<'（事故一）
            _item("L", 1020, 440, w=10, h=14),              # 下拉箭头读成 'L'（事故二）
            _item("1.5000", 1400, 440, w=50, h=16),         # 对话框右侧露出的表格数字
            _item("确定", 1160, 690, w=40, h=18),
        ]
        if state["open"]:
            base += [_item("前端", 890, 480, w=40, h=16),
                     _item("后端", 890, 510, w=40, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (890, 440):
            state["open"] = True
        elif state["open"] and (x, y) in ((890, 480), (890, 510)):
            state["value"] = "后端" if y == 510 else "前端"
            state["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("收费类型", "后端")
    assert state["value"] == "后端", state
    pts = [op for op in drv.log if op[0] == "point"]
    assert pts[0] == ("point", (890, 440), "left"), drv.log   # 点的是对话框里的显示值
    assert all(p[1][1] != 100 for p in pts), drv.log          # 绝没碰背景列头


def test_edit_row_composite_group() -> None:
    """复合组回归（真实事故：报告期=单选网格+年份下拉+类型下拉）：值列表按形态
    匹配各自组合框——'2025'→显示'2026'的年份框（等长数字），'中报'→与年份框
    同行的'年报'类型框（同类文本+像组合框），单选选项文字绝不被误当显示值。"""
    drv = FakeDriver()
    st = {"year": "2026", "period": "年报", "open": None}

    def items(path):
        base = [_item("参数编辑器-每股转增股本", 830, 400, w=200, h=18),
                _item("报告期", 740, 560, w=48, h=18),
                _item("去年年报", 900, 500, w=64, h=16),
                _item("今年一季", 1030, 500, w=64, h=16),
                _item("去年中报", 900, 530, w=64, h=16),
                _item("今年三季", 1030, 530, w=64, h=16),
                _item(st["year"], 880, 620, w=36, h=16),      # 年份下拉显示值
                _item(st["period"], 1000, 620, w=36, h=16),   # 类型下拉显示值
                _item("确定", 1150, 720, w=40, h=18)]
        if st["open"] == "year":
            base += [_item("2026", 880, 655, w=36, h=14),
                     _item("2025", 880, 685, w=36, h=14)]
        if st["open"] == "period":
            base += [_item("年报", 1000, 655, w=36, h=14),
                     _item("中报", 1000, 685, w=36, h=14)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (880, 620):
            st["open"] = "year"
        elif (x, y) == (1000, 620):
            st["open"] = "period"
        elif st["open"] == "year" and x == 880 and y in (655, 685):
            st["year"] = "2025" if y == 685 else "2026"
            st["open"] = None
        elif st["open"] == "period" and x == 1000 and y in (655, 685):
            st["period"] = "中报" if y == 685 else "年报"
            st["open"] = None

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("报告期", ["2025", "中报"])
    assert st == {"year": "2025", "period": "中报", "open": None}, st
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert (900, 500) not in pts and (1030, 500) not in pts, pts   # 没碰单选文字


def test_drift_reset_after_confirm_click() -> None:
    """确定/取消点击后清空位移继承：命中确定时量出的位移是**对话框相对录制
    位置**的位移，对话框关掉即失效——真实事故：确定 的 +96 位移被主窗口的
    搜索框 rel 兜底继承，点到下方的私募基金面板。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("确定(O)", 620, 455, w=52, h=18)]):
        b = _bot(drv)
        b.click(ocr="确定", rel=(0.6, 0.5), raw=(600, 400))  # 期望 (600,400)，命中 (620,455)
        # 位移 (+20,+55) 已量出（近邻步骤本可继承）；确定点击后应被清空
        with fake_ocr(lambda p: []):
            b.click(rel=(0.5, 0.5), raw=(500, 400))
    assert drv.log[-1] == ("point", (500, 400), "left"), drv.log


def test_edit_row_band_from_group_bounds() -> None:
    """组带=对称递推边界回归（真实事故：币种的组带从报告期**标签下缘**起算，
    把报告期组下半段的年份/类型下拉吞进来 → 找'人民币'点开了类型下拉，
    在 一季/中报/三季/年报 里翻找人民币）。"""
    drv = FakeDriver()
    st = {"open": False, "value": "原始币种"}

    def items(path):
        base = [_item("参数编辑器-现金分红总额", 200, 30, w=200, h=18),
                _item("报告期", 90, 200, w=48, h=18),
                _item("去年年报◎最新一期(MRQ)", 400, 120, w=220, h=16),
                _item("今年中报○去年中报", 400, 180, w=200, h=16),
                _item("2024", 350, 280, w=40, h=16),        # 年份下拉显示值
                _item("一季", 500, 280, w=36, h=16),        # 类型下拉显示值
                _item("币种", 90, 360, w=32, h=18),
                _item(st["value"], 380, 360, w=64, h=18),
                _item("单位设置", 90, 420, w=60, h=18),
                _item("元", 370, 420, w=20, h=18),
                _item("确定", 600, 500, w=40, h=18)]
        if st["open"]:
            base += [_item("原始币种", 380, 400, w=64, h=16),
                     _item("人民币", 380, 430, w=48, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (380, 360):
            st["open"] = True
        elif st["open"] and (x, y) in ((380, 400), (380, 430)):
            st["value"] = "人民币" if y == 430 else "原始币种"
            st["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("币种", "人民币")
    assert st["value"] == "人民币" and not st["open"], st
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert (500, 280) not in pts and (350, 280) not in pts, \
        f"点到了报告期组的下拉（组带越界）: {pts}"


def test_edit_row_merged_custom_row() -> None:
    """OCR 行切分非确定性回归（真实事故：自定义行被读成一行 '2024 ˅一季'，
    类型显示值消失 → 单选合并行 '○今年中报○去年中报' 以"与组标签同行"胜出，
    '中报' 点到单选区）。修法：单选行（含○）绝不是显示值；数字+中文混排的
    合并行=自定义行本身，按字符占位取同形态段落当显示值。"""
    drv = FakeDriver()
    st = {"open": False, "period": "一季"}

    def items(path):
        base = [_item("参数编辑器-现金分红总额", 200, 30, w=200, h=18),
                _item("报告期", 90, 200, w=48, h=18),
                _item("去年年报◎最新一期(MRQ)", 400, 120, w=220, h=16),
                _item("今年中报○去年中报", 400, 200, w=200, h=16),  # 恰与标签同行！
                _item("2024 ˅" + st["period"], 430, 280, w=200, h=16),  # 合并的自定义行
                _item("币种", 90, 360, w=32, h=18),
                _item("原始币种", 380, 360, w=64, h=18),
                _item("确定", 600, 500, w=40, h=18)]
        if st["open"]:
            base += [_item("一季", 500, 320, w=36, h=16),
                     _item("中报", 500, 350, w=36, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if 470 <= x <= 540 and 272 <= y <= 288:
            st["open"] = True                       # 点中合并行的'一季'段=开类型下拉
        elif st["open"] and x == 500 and y in (320, 350):
            st["period"] = "中报" if y == 350 else "一季"
            st["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("报告期", "中报")
    assert st["period"] == "中报" and not st["open"], st
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert all(y != 200 for _x, y in pts), f"点到了单选合并行: {pts}"


def test_edit_row_slow_dropdown_polled() -> None:
    """下拉渲染慢（冷启动）回归（真实事故 20260722：同一 150% 环境上午冷启动，
    单次 0.4s 快照抢在下拉渲染完成前 → 误判成可编辑组合框，对**年份真下拉**
    键入 '2025' 无效、只警告一句就静默留 '2026'；下午应用热了下拉秒开就正常）。
    修：轮询等下拉弹出后走严格选，年份型绝不键入。"""
    drv = FakeDriver()
    st = {"open": False, "year": "2026", "snaps": 0}

    def items(path):
        if st["open"]:
            st["snaps"] += 1
        base = [_item("参数编辑器-每股转增股本", 200, 30, w=200, h=18),
                _item("报告期", 90, 280, w=48, h=18),
                _item(st["year"], 350, 280, w=40, h=16),
                _item("确定(O)", 600, 500, w=52, h=18)]
        if st["open"] and st["snaps"] >= 2:            # 第 2 次快照才渲染出选项
            base += [_item("2026", 350, 320, w=40, h=16),
                     _item("2025", 350, 350, w=40, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (350, 280):
            st["open"], st["snaps"] = True, 0
        elif st["open"] and x == 350 and y in (320, 350):
            st["year"] = "2025" if y == 350 else "2026"
            st["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("报告期", "2025")
    assert st["year"] == "2025", st
    keys = [op for op in drv.log if op[0] in ("key", "type_focused")]
    assert not keys, f"误对真下拉键入了年份（应轮询到下拉后严格选）: {keys}"
    assert (350, 350) in [p[1] for p in drv.log if p[0] == "point"], drv.log


def test_edit_row_display_with_icon_glyph() -> None:
    """OCR 把下拉箭头图标并进显示值（' 一季'，真实事故：纯净判定误杀它，
    候选全灭直接报错"找不到'三季'"）→ 剥离噪声字符后仍认作显示值，
    点击点按实义段落（'一季'）估算。"""
    drv = FakeDriver()
    st = {"open": False, "period": "一季"}

    def items(path):
        base = [_item("参数编辑器-每股转增股本", 200, 30, w=200, h=18),
                _item("报告期", 90, 200, w=48, h=18),
                _item("○去年年报○最新一期(MRQ)", 400, 120, w=230, h=16),
                _item("○今年三季○去年三季", 400, 180, w=200, h=16),
                _item("2025", 350, 280, w=40, h=16),
                _item(" " + st["period"], 500, 280, w=60, h=16),  # 箭头混进显示值
                _item("确定(O)", 600, 500, w=52, h=18)]
        if st["open"]:
            base += [_item("一季", 500, 320, w=36, h=16),
                     _item("三季", 500, 350, w=36, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if 470 <= x <= 530 and 272 <= y <= 288:
            st["open"] = True
        elif st["open"] and x == 500 and y in (320, 350):
            st["period"] = "三季" if y == 350 else "一季"
            st["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("报告期", "三季")
    assert st["period"] == "三季" and not st["open"], st
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert all(y not in (120, 180) for _x, y in pts), f"点到了单选行: {pts}"


def test_edit_row_radio_by_name_in_merged_row() -> None:
    """报告期="去年中报" 直选单选：EDEOLD 的单选网格被 OCR 合并成一行
    （'○今年中报○去年中报'），精确匹配落空 → 按圆钮字符切段、段落精确等于
    目标值时按字符占位点它。'中报' 这类组合框值不受影响（段落须整段相等）。"""
    drv = FakeDriver()

    def items(path):
        return [_item("参数编辑器-现金分红总额", 200, 30, w=200, h=18),
                _item("报告期", 90, 200, w=48, h=18),
                _item("○去年年报○最新一期(MRQ)", 400, 120, w=230, h=16),
                _item("○今年中报○去年中报", 400, 200, w=200, h=16),
                _item("2025", 350, 280, w=40, h=16),
                _item("一季", 500, 280, w=36, h=16),
                _item("确定(O)", 600, 500, w=52, h=18)]

    with fake_ocr(items):
        _bot(drv).edit_row("报告期", "去年中报")
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert len(pts) == 1, drv.log
    x, y = pts[0]
    # 合并行 bbox [300,500]，'去年中报' 是后半段 → 点击点应落在右半段、该行上
    assert y == 200 and 400 < x < 500, pts


def test_edit_row_radio_merged_without_circles() -> None:
    """真实事故（截止日期='昨天' 三路全空）：OCR 把两列单选合并成一行且**丢了
    圆钮字符**（'昨天上年末'/'○今天上月末'）→ 圆钮切段失效。①' 增加前缀匹配：
    段落以目标值开头且后面还跟别的选项 → 按字符占位点前缀段。只认前缀：
    '中报' 是 '去年中报' 的后缀，后缀匹配会点错单选。"""
    def items(path):
        return [_item("参数编辑器-区间每股股利(税前)", 200, 30, w=220, h=18),
                _item("截止日期", 90, 200, w=64, h=18),
                _item("○今天上月末", 400, 140, w=160, h=16),
                _item("昨天上年末", 390, 180, w=140, h=16),
                _item("○上周末○上半年末", 410, 220, w=180, h=16),
                _item("2026-07-16", 390, 260, w=90, h=16),
                _item("确定(O)", 600, 400, w=52, h=18)]

    # '昨天' → '昨天上年末' 行的前缀段（左列选项）
    drv = FakeDriver()
    with fake_ocr(items):
        _bot(drv).edit_row("截止日期", "昨天")
    pts = [p[1] for p in drv.log if p[0] == "point"]
    assert len(pts) == 1 and pts[0][1] == 180, pts
    assert pts[0][0] < 390, f"应点在行的左半段（昨天）: {pts}"   # bbox 320..460

    # '今天' → '○今天上月末' 行（有圆钮但中间的丢了）的前缀段
    drv2 = FakeDriver()
    with fake_ocr(items):
        _bot(drv2).edit_row("截止日期", "今天")
    pts2 = [p[1] for p in drv2.log if p[0] == "point"]
    assert len(pts2) == 1 and pts2[0][1] == 140, pts2
    assert pts2[0][0] < 400, f"应点在行的左半段（今天）: {pts2}"

    # 反例：'中报' 绝不能后缀命中 '去年中报'（应走 ③，无组合框则明确报错）
    def items3(path):
        return [_item("参数编辑器-每股转增股本", 200, 30, w=200, h=18),
                _item("报告期", 90, 200, w=48, h=18),
                _item("去年中报", 400, 180, w=64, h=16),
                _item("确定(O)", 600, 400, w=52, h=18)]

    drv3 = FakeDriver()
    with fake_ocr(items3):
        try:
            _bot(drv3, timeout=0.1).edit_row("报告期", "中报")
            raise AssertionError("后缀不应命中单选，应明确报错")
        except RuntimeError as e:
            assert "报告期" in str(e), e
    assert not [p for p in drv3.log if p[0] == "point"], drv3.log


def test_edit_row_same_text_next_group_not_reclicked() -> None:
    """真实事故（市现率分位数：交易日期/起始交易日期 两组都有'3月前'）：
    ① 点选后的"下拉收回"复查曾把**下一组的同名单选**当成弹开的下拉项点下去
    （顺手把起始交易日期改成了3月前）。复查只认**点击后新出现**的同值条目。"""
    drv = FakeDriver()

    def items(path):
        return [_item("参数编辑器-市现率分位数", 200, 30, w=200, h=18),
                _item("交易日期", 90, 160, w=64, h=18),
                _item("最新", 300, 120, w=32, h=16),
                _item("3月前", 300, 160, w=44, h=16),
                _item("1年前", 300, 200, w=44, h=16),
                _item("起始交易日期", 90, 300, w=96, h=18),
                _item("3月前", 300, 300, w=44, h=16),   # 下一组同名选项！
                _item("2年前", 420, 300, w=44, h=16),
                _item("确定(O)", 600, 480, w=52, h=18)]

    with fake_ocr(items):
        b = _bot(drv)
        b.edit_row("交易日期", "3月前")
        pts = [p[1] for p in drv.log if p[0] == "point"]
        assert pts == [(300, 160)], f"不该碰下一组的3月前: {pts}"
        b.edit_row("起始交易日期", "2年前")
        pts = [p[1] for p in drv.log if p[0] == "point"]
        assert pts == [(300, 160), (420, 300)], pts


def test_edit_row_dropdown_overlay_detected() -> None:
    """真实事故（收费类型='后端' 回放失败）：下拉弹开会**盖住**下方原有的行
    （盖三行露两项，条目总量反而变少）——按数量增减判"弹没弹"必误判成
    可编辑组合框去键入。判定改为「出现点击前不存在的条目」。"""
    drv = FakeDriver()
    st = {"open": False, "value": "前端"}

    def items(path):
        base = [_item("参数编辑器-申购费率", 830, 470, w=180, h=18),
                _item("收费类型", 750, 540, w=64, h=18),
                _item(st["value"], 900, 540, w=40, h=18),
                _item("交易日期", 750, 640, w=64, h=18),
                _item("确定", 1100, 720, w=40, h=18)]
        if st["open"]:
            # 下拉盖住了交易日期组的三行，只露出两个选项：总量 3 → 2
            base += [_item("前端", 900, 580, w=40, h=16),
                     _item("后端", 900, 610, w=40, h=16)]
        else:
            base += [_item("截止日1月前", 940, 600, w=90, h=16),
                     _item("本年初", 930, 646, w=48, h=16),
                     _item("请选择日期", 940, 676, w=80, h=16)]
        return base

    def click_point(window, x, y, button="left", clicks=1):
        drv.log.append(("point", (x, y), button))
        if (x, y) == (900, 540):
            st["open"] = True
        elif st["open"] and (x, y) in ((900, 580), (900, 610)):
            st["value"] = "后端" if y == 610 else "前端"
            st["open"] = False

    drv.click_point = click_point
    with fake_ocr(items):
        _bot(drv).edit_row("收费类型", "后端")
    assert st["value"] == "后端" and not st["open"], st
    keys = [op for op in drv.log if op[0] in ("key", "type_focused")]
    assert not keys, f"误判成可编辑组合框去键入了: {keys}"


def test_edit_row_editable_combo_types_value() -> None:
    """可编辑组合框（真实事故：币种控件点显示文字**不弹下拉**只进编辑态，
    换值靠键入拼音）：③ 点开后下方没出现新选项行 → 全选替换键入 + 回车，
    不再死等下拉里出现目标文字。"""
    drv = FakeDriver()
    st = {"cur": "原始币种"}

    def items(path):
        return [_item("参数编辑器-现金分红总额", 200, 30, w=200, h=18),
                _item("币种", 90, 200, w=32, h=18),
                _item(st["cur"], 380, 200, w=64, h=18),
                _item("单位设置", 90, 260, w=60, h=18),
                _item("元", 370, 260, w=20, h=18),
                _item("确定(O)", 600, 400, w=52, h=18)]

    def type_focused(text):
        drv.log.append(("type_focused", text))
        if text.strip() == "renmbi":
            st["cur"] = "人民币"              # 拼音联想上屏

    drv.type_focused = type_focused
    with fake_ocr(items):
        _bot(drv).edit_row("币种", "renmbi ")
    assert st["cur"] == "人民币", st
    pts = [p for p in drv.log if p[0] == "point"]
    assert pts[0][1] == (380, 200), drv.log         # 点了显示值（进入编辑态）
    keys = [op for op in drv.log if op[0] in ("key", "type_focused")]
    assert keys == [("key", "ctrl+a"), ("type_focused", "renmbi "),
                    ("key", "enter")], keys


def test_key_unless_skips_when_seen() -> None:
    """key_unless：画面已出现指定文字（参数编辑器已弹出）→ 跳过按键——
    有的指标第一个回车就添加+弹编辑器，第二个回车会误触默认按钮把它关掉。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("参数编辑器-申购费率", 800, 400, w=180, h=18)]):
        _bot(drv).key_unless("enter", seen="参数编辑器")
    assert not any(op[0] == "key" for op in drv.log), drv.log

    drv2 = FakeDriver()
    with fake_ocr(lambda p: []):
        _bot(drv2).key_unless("enter", seen="参数编辑器")
    assert drv2.log[-1] == ("key", "enter"), drv2.log


def test_edit_row_requires_dialog() -> None:
    """edit_row 必须见到「参数编辑器」弹窗才动手：弹窗没开时整屏找标签必然误中
    背景表格列头（真实事故）。超时报出可行动的诊断，且一次都不点。"""
    drv = FakeDriver()
    items = [_item("收费类型", 400, 100, w=64, h=18)]      # 只有背景列头，无弹窗
    with fake_ocr(lambda p: items):
        try:
            _bot(drv, timeout=0.1).edit_row("收费类型", "后端")
            raise AssertionError("应报错")
        except RuntimeError as e:
            assert "参数编辑器" in str(e), e
    assert not any(op[0] == "point" for op in drv.log), drv.log


def test_drift_inherited_by_anchorless_step() -> None:
    """对话框高度变化：有锚点步骤 OCR 命中在新位置（相对录制期望偏差 +60y）→
    紧随的无锚点步骤（⊗清空钮类，坐标兜底）继承该偏差。真实事故：
    申购费率(支持历史) 编辑框更高，日期行下移，清空钮没点到。"""
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("2026-07-14", 300, 460)]):   # 录制期望 y400，实况 y460
        b = _bot(drv)
        b.click(ocr="2026-07-14", rel=(0.3, 0.5), raw=(300, 400))
        b.click(rel=(0.5, 0.5), raw=(500, 400))                  # 无锚点 → 继承 (+0,+60)
    pts = [op for op in drv.log if op[0] == "point"]
    assert pts[0] == ("point", (300, 460), "left"), drv.log
    assert pts[1] == ("point", (500, 460), "left"), drv.log

    drv2 = FakeDriver()                                          # 新会话：无偏差可继承
    _bot(drv2, timeout=0.1).click(rel=(0.5, 0.5))
    assert drv2.log[-1] == ("point", (500, 400), "left"), drv2.log


def test_drift_scoped_measure_and_apply() -> None:
    """位移继承收紧：① 只从带录制坐标(raw)的步骤测量——edit_row/select 内部
    实时合成的 kw（无 raw）量出的是"猜测偏差"不是界面位移（真实假位移：
    下拉项命中记下 +43）；② 只在测量点 ~400px 邻域内生效——对话框位移只在
    对话框附近有效（真实事故：确定的 +96 被 900px 外的搜索框继承，
    点到私募基金面板）。"""
    # ① 无 raw 的命中不记位移
    drv = FakeDriver()
    with fake_ocr(lambda p: [_item("年报", 300, 460, w=36, h=16)]):
        b = _bot(drv)
        b.click(ocr="年报", rel=(0.3, 0.5))              # 无 raw：偏差 +60 不记
        with fake_ocr(lambda p: []):
            b.click(rel=(0.5, 0.5), raw=(500, 400))
    assert drv.log[-1] == ("point", (500, 400), "left"), drv.log

    # ② 带 raw 的命中记位移 (+20,+55)@(620,455)：近邻步骤继承、远处步骤不继承
    drv2 = FakeDriver()
    with fake_ocr(lambda p: [_item("交易日期", 620, 455, w=64, h=16)]):
        b2 = _bot(drv2)
        b2.click(ocr="交易日期", rel=(0.6, 0.5), raw=(600, 400))
        with fake_ocr(lambda p: []):
            b2.click(rel=(0.55, 0.5), raw=(550, 400))    # 距测量点 89px → 继承
            b2.click(rel=(0.1, 0.05), raw=(100, 40))     # 距测量点 665px → 不继承
    pts = [op[1] for op in drv2.log if op[0] == "point"]
    assert pts == [(620, 455), (570, 455), (100, 40)], drv2.log


def test_paste_text_no_retype_after_paste() -> None:
    """真实事故（概率复现：搜索框被输入 '申购费率(支持历史)申购费率(支持历史)'）：
    paste_text 的键击兜底曾包住**粘贴之后**的剪贴板恢复——恢复时 OpenClipboard
    偶发被占（剪贴板是全局竞争资源）→ 异常落入兜底 → 同一段文字键击再打一遍。
    修：粘贴已发出后任何失败只放弃恢复绝不重打；OpenClipboard 加短重试。"""
    import sys
    import types

    from rpa.runtime.driver import Win32Driver

    sent = []
    fake_kb = types.SimpleNamespace(send_keys=lambda s, **k: sent.append(s))

    opens = {"n": 0}

    class FakeClip:
        @staticmethod
        def OpenClipboard():
            opens["n"] += 1
            if opens["n"] > 1:                  # 恢复阶段起：剪贴板一直被占
                raise RuntimeError("clipboard busy")

        @staticmethod
        def CloseClipboard():
            pass

        @staticmethod
        def GetClipboardData(fmt):
            return "旧剪贴板内容"

        @staticmethod
        def EmptyClipboard():
            pass

        @staticmethod
        def SetClipboardText(t, fmt):
            pass

    saved = {m: sys.modules.get(m)
             for m in ("pywinauto.keyboard", "win32clipboard", "win32con")}
    sys.modules["pywinauto.keyboard"] = fake_kb
    sys.modules["win32clipboard"] = FakeClip
    sys.modules["win32con"] = types.SimpleNamespace(CF_UNICODETEXT=13)
    try:
        Win32Driver.paste_text(object.__new__(Win32Driver), "申购费率(支持历史)")
    finally:
        for m, v in saved.items():
            if v is None:
                sys.modules.pop(m, None)
            else:
                sys.modules[m] = v
    assert sent == ["^v"], f"粘贴后恢复失败不得键击重打: {sent}"


def test_click_marker_flash() -> None:
    """默认在每次点击**前**闪烁点击点标记（人工核对回放点位）。flash 只画标记、
    不移光标；避免悬浮遮挡靠 park_cursor（截图前移光标到远角），与 flash 无关。
    Bot(show_clicks=False) 或 RPA_SHOW_CLICKS=0 关闭。"""
    drv = FakeDriver()
    _bot(drv, timeout=0.1, show_clicks=True).click(rel=(0.5, 0.25))
    i_flash = drv.log.index(("flash", (500, 200)))
    i_point = drv.log.index(("point", (500, 200), "left"))
    assert i_flash < i_point, drv.log

    drv2 = FakeDriver()
    b2 = Bot(driver=drv2, timeout=0.1, interval=0.02, show_clicks=False)
    b2.activate(title_re="D")
    b2.click(rel=(0.5, 0.25))
    assert not any(op[0] == "flash" for op in drv2.log), drv2.log
    assert drv2.log[-1] == ("point", (500, 200), "left"), drv2.log


def test_legacy_uia_kwargs_ignored() -> None:
    """旧生成脚本传 name/auto_id 等 UIA 参数：忽略之，仍按 rel 兜底成功。"""
    drv = FakeDriver()
    _bot(drv, timeout=0.1).click(name="确定", auto_id="123", control_type="Button",
                                 class_name="TBtn", rel=(0.5, 0.25))
    assert drv.log[-1] == ("point", (500, 200), "left"), drv.log


def main() -> int:
    test_match_windows()
    test_same_win_class()
    test_ocr_hit_with_offset()
    test_ocr_position_disambiguation()
    test_ocr_edge_reference_left()
    test_ocr_window_origin_offset()
    test_ocr_polls_until_ready()
    test_ocr_far_hit_rejected()
    test_ocr_down_falls_to_coord()
    test_image_template_with_offset()
    test_rel_uses_recorded_window_frame()
    test_raw_when_frame_missing()
    test_raw_scaled_by_resolution()
    test_dpi_source_monitor_uses_monitor_dpi()
    test_cross_dpi_edge_anchored_coord()
    test_cross_dpi_raw_fallback_scaled_by_dpi()
    test_cross_dpi_expected_point_guides_ocr()
    test_ocr_upscale_low_dpi_maps_back()
    test_ocr_merged_row_subspan()
    test_park_cursor_popup_at_screen_edge()
    test_scroll_coords_scaled()
    test_ocr_transient_retry()
    test_ocr_business_failure_is_not_retried()
    test_type_focus_guard()
    test_type_no_anchor_verifies_then_types()
    test_type_no_control_uses_focus()
    test_type_can_use_keyboard_mode()
    test_hotkey_runtime_action()
    test_stop_interrupts_playback()
    test_double_click()
    test_select_by_text_in_dropdown()
    test_ocr_context_disambiguation()
    test_click_ocr_rec_override()
    test_strict_scroll_search_finds_hidden_option()
    test_select_post_verify_retry_then_fail()
    test_short_anchor_exact_only()
    test_ocr_context_floor_rejects_spurious()
    test_image_ambiguous_falls_to_rel()
    test_image_far_hit_rejected()
    test_park_cursor_before_locator_shot()
    test_park_cursor_outside_hover_popup()
    test_popup_exact_text_beats_context_veto()
    test_drift_reset_after_confirm_click()
    test_edit_row_band_from_group_bounds()
    test_edit_row_merged_custom_row()
    test_edit_row_slow_dropdown_polled()
    test_edit_row_display_with_icon_glyph()
    test_edit_row_radio_by_name_in_merged_row()
    test_edit_row_radio_merged_without_circles()
    test_edit_row_same_text_next_group_not_reclicked()
    test_edit_row_dropdown_overlay_detected()
    test_edit_row_editable_combo_types_value()
    test_edit_row_paths()
    test_edit_row_dialog_gating()
    test_edit_row_composite_group()
    test_key_unless_skips_when_seen()
    test_edit_row_requires_dialog()
    test_drift_inherited_by_anchorless_step()
    test_drift_scoped_measure_and_apply()
    test_paste_text_no_retype_after_paste()
    test_click_marker_flash()
    test_legacy_uia_kwargs_ignored()
    print("OK  runtime: OCR锚点(偏移/消歧/轮询/降级) / 图像模板 / rel参照窗口 / "
          "raw分辨率缩放 / 焦点校验 / 窗口匹配 全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
