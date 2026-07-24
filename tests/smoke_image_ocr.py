"""图像匹配 + OCR 解析/锚点冒烟测试（纯解析，不联网）。

跑法：python -m tests.smoke_image_ocr
- OCR ：ocrutil 解析 OCR/V2 原始返回 与 旧 9999 代理裁剪返回；pick 消歧；nearest_item。
- 图像：合成一张带已知小图的屏幕，断言能定位到中心；同款模板两处按 near 消歧。
"""
from __future__ import annotations

from pathlib import Path

from rpa.runtime import image_match, ocr_anchor
from rpa.util.ocrutil import OcrTextItem, extract_text_items

# OCR/V2 原始返回样例（Data.Prediction.TextBlocks）
RAW_V2 = {
    "Result": True,
    "Data": {"Prediction": {"TextBlocks": [{
        "TextLines": [
            {"TextRegion": {"P0": [7, 9], "P1": [25, 9], "P2": [25, 22], "P3": [7, 22]},
             "Confidence": 0.91, "Text": "W"},
            {"TextRegion": {"P0": [986, 10], "P1": [1022, 10], "P2": [1022, 23], "P3": [986, 23]},
             "Confidence": 0.99, "Text": "Alice"},
        ],
        "Text": "",
    }]}},
}

# 旧 9999 代理的裁剪返回（顶层 TextBlocks）——旧录制数据兼容
PROXY_STYLE = {
    "TextBlocks": [{
        "TextLines": [
            {"TextRegion": {"P0": [10, 40], "P1": [150, 40], "P2": [150, 60], "P3": [10, 60]},
             "Confidence": 0.95, "Text": "栏目及内容搜索"},
        ],
        "Text": "",
    }]
}

BAIDU_GENERAL = {
    "words_result": [
        {
            "words": "_Alice",
            "location": {
                "top": 7,
                "left": 977,
                "width": 47,
                "height": 15,
            },
        },
        {
            "words": "栏目及内容搜索",
            "location": {
                "top": 92,
                "left": 3,
                "width": 128,
                "height": 21,
            },
        },
    ],
    "words_result_num": 2,
    "log_id": "offline-fixture",
}


def test_parse_raw_v2() -> None:
    items = extract_text_items(RAW_V2)
    assert [i.text for i in items] == ["W", "Alice"], items
    alice = items[1]
    assert alice.center == (1004, 16), alice.center     # 四点 bbox 中心
    assert alice.confidence == 0.99


def test_parse_proxy_style() -> None:
    items = extract_text_items(PROXY_STYLE)
    assert len(items) == 1 and items[0].text == "栏目及内容搜索"
    assert items[0].center == (80, 50), items[0].center


def test_parse_baidu_general() -> None:
    items = extract_text_items(BAIDU_GENERAL)
    assert [item.text for item in items] == [
        "_Alice",
        "栏目及内容搜索",
    ], items
    assert items[0].bbox == (977.0, 7.0, 1024.0, 22.0)
    assert items[0].center == (1000, 14)
    assert items[0].confidence is None


def test_pick_and_disambiguation() -> None:
    items = extract_text_items(RAW_V2)
    assert ocr_anchor.pick(items, "Alice") == (1004, 16)
    assert ocr_anchor.pick(items, "alice") == (1004, 16)    # 归一化大小写
    assert ocr_anchor.pick(items, "不存在") is None

    # 同名文本两处：near 消歧
    two = [
        OcrTextItem(text="确定", bbox=(170, 590, 230, 610)),
        OcrTextItem(text="确定", bbox=(770, 590, 830, 610)),
    ]
    assert ocr_anchor.pick(two, "确定", near=(790, 600)) == (800, 600)
    assert ocr_anchor.pick(two, "确定", near=(150, 600)) == (200, 600)
    assert ocr_anchor.pick(two, "确定") == (200, 600)       # 无 near：取最靠上/靠左


def test_stable_anchor_text() -> None:
    """动态数字（涨跌幅/时钟/成交额/代码）不能当锚点；真实标签可以。"""
    from rpa.runtime.ocr_anchor import is_stable_anchor_text
    assert is_stable_anchor_text("十大股东明细")
    assert is_stable_anchor_text("栏目及内容搜索")
    assert is_stable_anchor_text("Alice")
    assert not is_stable_anchor_text("-1.84%")          # 涨跌幅
    assert not is_stable_anchor_text("16:42:25")        # 时钟
    assert not is_stable_anchor_text("11924亿")         # 成交额
    assert not is_stable_anchor_text("600589")          # 代码
    assert not is_stable_anchor_text("-1.84% 三 三 16:42:25")   # 含时间样式


def test_pick_fragment_rejected() -> None:
    """碎片命中不可信：屏幕上的 '-1.84%' 不应命中锚点 '-1.84% 三 三 16:42:25'。"""
    frag = OcrTextItem(text="-1.84%", bbox=(1700, 1018, 1760, 1034))
    assert ocr_anchor.pick([frag], "-1.84% 三 三 16:42:25") is None
    # 候选覆盖目标大半（≥60%）才算：OCR 分行差异仍能命中
    most = OcrTextItem(text="三 三 16:42:25", bbox=(1700, 1018, 1800, 1034))
    assert ocr_anchor.pick([most], "-1.84% 三 三 16:42:25") is not None


def test_nearest_item() -> None:
    items = [
        OcrTextItem(text="近处", bbox=(90, 90, 150, 110)),
        OcrTextItem(text="远处", bbox=(400, 400, 460, 420)),
    ]
    it = ocr_anchor.nearest_item(items, (100, 100))
    assert it is not None and it.text == "近处"
    # 全都超出 max_dist → None（点击处无文字，如图标按钮）
    assert ocr_anchor.nearest_item(items, (1000, 100), max_dist=60) is None


def test_image_match() -> None:
    import numpy as np

    rng = np.random.default_rng(42)
    screen = np.full((200, 300, 3), 100, dtype=np.uint8)
    patch = rng.integers(0, 255, size=(24, 30, 3), dtype=np.uint8)
    screen[100:124, 150:180] = patch                    # 埋在 (150,100) 处，中心应为 (165, 112)

    center, score = image_match.match(screen, patch, scales=(1.0,), threshold=0.8)
    assert center is not None and score > 0.9, (center, score)
    assert abs(center[0] - 165) <= 2 and abs(center[1] - 112) <= 2, center

    # 不相关模板应匹配不到
    other = rng.integers(0, 255, size=(24, 30, 3), dtype=np.uint8)
    center2, _ = image_match.match(screen, other, scales=(1.0,), threshold=0.9)
    assert center2 is None


def test_pick_item_and_ref_point() -> None:
    """pick_item 返回整行（含 bbox）；ref_point 按边取参照点。"""
    it = OcrTextItem(text="财务数据", bbox=(200, 292, 280, 308))
    assert ocr_anchor.pick_item([it], "财务数据") is it
    assert ocr_anchor.ref_point(it, "left") == (200, 300)
    assert ocr_anchor.ref_point(it, "right") == (280, 300)
    assert ocr_anchor.ref_point(it, None) == it.center
    assert ocr_anchor.ref_point(it, "center") == it.center


def test_image_match_gradient_fallback() -> None:
    """底色/对比度变化（hover 高亮、选中反色）→ 彩色匹配掉分，梯度匹配兜底命中。"""
    import numpy as np

    # 模板：亮底(230)暗笔画(20)；屏幕里同样的笔画但**反色**（选中行的典型表现）
    tpl = np.full((24, 40, 3), 230, dtype=np.uint8)
    tpl[10:14, 4:36] = 20
    tpl[4:20, 18:22] = 20
    screen = np.full((120, 200, 3), 20, dtype=np.uint8)
    region = np.full((24, 40, 3), 20, dtype=np.uint8)
    region[10:14, 4:36] = 230
    region[4:20, 18:22] = 230
    screen[50:74, 80:120] = region                      # 中心 (100, 62)

    center, score, mode, _sc = image_match.match_full(screen, tpl, scales=(1.0,), threshold=0.9)
    assert center is not None and mode == "grad", (center, score, mode)
    assert abs(center[0] - 100) <= 2 and abs(center[1] - 62) <= 2, center

    # 无关模板梯度也不应命中
    rng = np.random.default_rng(3)
    other = rng.integers(0, 255, size=(24, 40, 3), dtype=np.uint8)
    c2, _s2, _m2, _c2sc = image_match.match_full(screen, other, scales=(1.0,), threshold=0.9)
    assert c2 is None, c2


def test_image_match_near_disambiguation() -> None:
    """同款模板出现两处（同款按钮/图标）→ near 选离期望位置近的那个。"""
    import numpy as np

    rng = np.random.default_rng(7)
    screen = np.full((200, 400, 3), 100, dtype=np.uint8)
    patch = rng.integers(0, 255, size=(20, 24, 3), dtype=np.uint8)
    screen[50:70, 40:64] = patch                        # 中心 (52, 60)
    screen[50:70, 300:324] = patch                      # 中心 (312, 60)

    c1, _ = image_match.match(screen, patch, scales=(1.0,), threshold=0.9, near=(60, 60))
    assert c1 is not None and abs(c1[0] - 52) <= 2, c1
    c2, _ = image_match.match(screen, patch, scales=(1.0,), threshold=0.9, near=(300, 60))
    assert c2 is not None and abs(c2[0] - 312) <= 2, c2


def test_image_match_ambiguous_rejected() -> None:
    """模板在屏幕上过阈值命中爆量（重复纹理/悬停态控件回放时不存在）→
    给了 near 时不退回全局最高分（=噪声里随机点），而是弃用（mode=ambiguous）。
    真实事故：三组相同日期字段的⊗清空钮模板点串组，日期填反。"""
    import numpy as np

    rng = np.random.default_rng(11)
    tile = rng.integers(0, 255, size=(16, 16, 3), dtype=np.uint8)
    screen = np.tile(tile, (30, 30, 1))                 # 480×480 全是同款纹理
    c, _s, mode, _sc = image_match.match_full(screen, tile, scales=(1.0,),
                                              threshold=0.9, near=(240, 240))
    assert c is None and mode == "ambiguous", (c, mode)

    # 不给 near（无期望位置可消歧）→ 保留旧行为：全局最高分仍可用
    c2, _s2, m2, _c2sc = image_match.match_full(screen, tile, scales=(1.0,), threshold=0.9)
    assert c2 is not None and m2 == "color", (c2, m2)


def test_image_match_reports_scale() -> None:
    """match_full 回报**实际匹配尺度**：模板在放大 1.2 倍的控件上命中 → 返回 1.2，
    上层据此按实际尺度（而非仅 DPI 比）缩放点击偏移，否则模板在非 1.0 尺度命中时
    偏移错位（点偏）。"""
    import cv2
    import numpy as np

    rng = np.random.default_rng(21)
    patch = rng.integers(0, 255, size=(20, 24, 3), dtype=np.uint8)
    big = cv2.resize(patch, None, fx=1.2, fy=1.2, interpolation=cv2.INTER_LINEAR)
    bh, bw = big.shape[:2]
    screen = np.full((220, 320, 3), 100, dtype=np.uint8)
    screen[60:60 + bh, 80:80 + bw] = big
    center, score, mode, sc = image_match.match_full(
        screen, patch, scales=(1.0, 1.1, 1.2, 1.3), threshold=0.8)
    assert center is not None and abs(sc - 1.2) < 0.001, (center, score, mode, sc)
    assert abs(center[0] - (80 + bw / 2)) <= 2 and abs(center[1] - (60 + bh / 2)) <= 2, center


def test_image_match_twin_not_stealing() -> None:
    """同款孪生控件抢镜回归（真实事故 20260713_160111：三组相同日期字段的⊗清空钮，
    日期填反）：期望位置的控件处于静止态（分数略低于阈值），孪生在远处满分——
    要么就地命中（期望位置打折候选），要么弃用（ambiguous），绝不点去孪生位置。

    夹具 = 真实录制的整屏裁剪：g1 输入框(期望处,无⊗态) @(383,119)，
    g2 输入框(悬停⊗态,与模板一致) @(383,325)。"""
    import cv2

    scr = cv2.imread(str(Path(__file__).resolve().parent / "fixtures"
                         / "dlg_clear_button_screen.png"))
    tpl = cv2.imread(str(Path(__file__).resolve().parent / "fixtures"
                         / "dlg_clear_button_tpl.png"))
    assert scr is not None and tpl is not None
    c, s, mode, _sc = image_match.match_full(scr, tpl, scales=(0.9, 1.0, 1.1),
                                             threshold=0.87, near=(383, 119))
    # 就地命中（打折候选）或弃用都可接受；点到 (383,325) 的孪生 = 回归
    if c is not None:
        assert abs(c[0] - 383) <= 30 and abs(c[1] - 119) <= 30, (c, s, mode)
    else:
        assert mode == "ambiguous", (c, s, mode)

    # 反向核对：把期望位置放在孪生处（模拟"g2 才是目标"）→ 应命中 g2 自己
    c2, _s2, _m2, _c2sc = image_match.match_full(scr, tpl, scales=(0.9, 1.0, 1.1),
                                               threshold=0.87, near=(383, 325))
    assert c2 is not None and abs(c2[1] - 325) <= 30, (c2, _m2)


def main() -> int:
    test_parse_raw_v2()
    test_parse_proxy_style()
    test_parse_baidu_general()
    test_pick_and_disambiguation()
    test_stable_anchor_text()
    test_pick_fragment_rejected()
    test_nearest_item()
    test_pick_item_and_ref_point()
    test_image_match()
    test_image_match_ambiguous_rejected()
    test_image_match_twin_not_stealing()
    test_image_match_reports_scale()
    test_image_match_gradient_fallback()
    test_image_match_near_disambiguation()
    print("OK  image/ocr: ocrutil 解析(V2原始/旧代理) + pick消歧 + nearest_item + "
          "模板匹配(near消歧) 全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
