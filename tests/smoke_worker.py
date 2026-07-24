"""Worker 组装逻辑冒烟测试（注入假 resolver/grabber，无需 mss/Win32 真环境）。

跑法：python -m tests.smoke_worker
覆盖：步骤组装/滚动合并/修饰键跳过/截图与锚点图/模板偏移/window_activate 插入/
输入聚合（vk 重建 + WM_GETTEXT 快照判别）/target_app 推断/OCR 富化/round-trip。
"""
from __future__ import annotations

import tempfile
from pathlib import Path

from rpa.model import Locator, Session, Target, WindowRef
from rpa.recorder.events import RawEvent
from rpa.recorder.resolver import ClickTarget
from rpa.recorder.worker import RecordWorker


def test_default_session_id_uses_seconds_only() -> None:
    import rpa.recorder.session as session_mod

    old = session_mod.time.strftime
    try:
        session_mod.time.strftime = lambda fmt: "20260713_123456"
        assert session_mod.default_session_id() == "20260713_123456"
    finally:
        session_mod.time.strftime = old


def _make_target(x, y, title="无标题 - 记事本", process="notepad.exe",
                 class_name="Notepad", rect=(0, 0, 800, 600)):
    l, t, r, b = rect
    ww, wh = max(1, r - l), max(1, b - t)
    return Target(
        window=WindowRef(title=title, class_name=class_name, process=process,
                         rect=list(rect), dpi=96),
        locators=[
            Locator(kind="image", scales=[0.9, 1.0, 1.1], threshold=0.87),
            Locator(kind="relative_coord", rx=round((x - l) / ww, 4),
                    ry=round((y - t) / wh, 4), dpi=96),
        ],
        raw_coord=[x, y], confidence="medium",
    )


class FakeResolver:
    """模拟 PointResolver：只给窗口 + 坐标锚点（无 UIA）。"""
    def __init__(self, title="无标题 - 记事本", process="notepad.exe", class_name="Notepad"):
        self._title, self._process, self._class = title, process, class_name

    def resolve_click(self, x, y, hwnd=None) -> ClickTarget:
        self.last_hwnd = hwnd            # 断言 worker 把点击瞬间的 hwnd 透传下来
        t = _make_target(x, y, title=self._title, process=self._process,
                         class_name=self._class)
        return ClickTarget(target=t, bbox=None,
                           label=f"({x},{y}) @ '{self._title}'", hint="no_uia")

    def resolve_foreground(self) -> WindowRef:
        return WindowRef(title=self._title, class_name=self._class,
                         process=self._process, rect=[0, 0, 800, 600], dpi=96)


class FakeGrabber:
    def __init__(self):
        self.saved: list[str] = []

    def grab(self):
        return object()

    def save_full(self, frame, path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"PNGSTUB")
        self.saved.append(Path(path).name)

    def save_crop(self, frame, bbox, path, require_texture=False):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_bytes(b"PNGSTUB")
        self.saved.append(Path(path).name)
        return tuple(bbox)                 # 假定不越界：实际矩形=请求矩形

    def close(self):
        pass


def _t(ms):
    return ms / 1000.0


def _worker(dirpath, resolver=None, grabber=None, **kw) -> RecordWorker:
    w = RecordWorker(events=None, stop=None, out_dir=dirpath, session_id="t",
                     resolver=resolver or FakeResolver(), grabber=grabber or FakeGrabber())
    # 测试默认不读真实焦点控件文本（避免受跑测试的终端影响）；需要时用 _patch_focus_text
    w._read_focused_text = lambda: None
    return w


def _patch_focus_text(w: RecordWorker, values):
    """让 _read_focused_text 按调用次序返回 values（超出则重复最后一个）。"""
    seq = list(values)

    def fake():
        return seq.pop(0) if len(seq) > 1 else seq[0]
    w._read_focused_text = fake


def test_threaded() -> None:
    """真正启动 Worker 线程并 join()，复现/防回归 Thread._stop 名字冲突。"""
    import queue
    import threading

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        q: "queue.Queue[RawEvent]" = queue.Queue()
        stop = threading.Event()
        w = RecordWorker(events=q, stop=stop, out_dir=out, session_id="thr",
                         resolver=FakeResolver(), grabber=FakeGrabber())
        w._read_focused_text = lambda: None
        w.start()
        q.put(RawEvent("mouse_press", _t(0), x=10, y=20, button="left"))
        q.put(RawEvent("key_press", _t(100), key="a"))
        for _ in range(50):
            if q.empty():
                break
            import time
            time.sleep(0.02)
        stop.set()
        w.join(timeout=5)          # 冲突时这里会抛 TypeError
        assert not w.is_alive(), "Worker 线程未正常结束"
        sess = w.finalize()
        # window_activate + click + （收尾 flush 的）input("a")
        assert [s.action for s in sess.steps] == ["window_activate", "click", "input"], \
            [s.action for s in sess.steps]


def test_assembly_and_artifacts() -> None:
    """基础组装 + 截图/锚点图/模板图 + 图像 locator 偏移回填 + round-trip。"""
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        grab = FakeGrabber()
        w = _worker(out, grabber=grab)

        seq = [
            RawEvent("mouse_press", _t(0), x=100, y=120, button="left"),
            RawEvent("mouse_release", _t(50), x=100, y=120, button="left"),   # 忽略
            RawEvent("mouse_scroll", _t(300), x=100, y=120, dx=0, dy=-1),
            RawEvent("mouse_scroll", _t(420), x=100, y=120, dx=0, dy=-1),     # 合并
            RawEvent("key_press", _t(700), key="a"),
            RawEvent("key_press", _t(800), key="ctrl_l"),                     # 修饰键，跳过
            RawEvent("key_release", _t(850), key="ctrl_l"),
            RawEvent("key_press", _t(900), key="enter"),
            RawEvent("mouse_press", _t(1200), x=200, y=240, button="right"),
        ]
        for ev in seq:
            w.process(ev)

        kinds = [(s.index, s.action) for s in w.steps]
        assert kinds == [
            (0, "window_activate"), (1, "click"), (2, "scroll"),
            (3, "input"), (4, "key"), (5, "right_click"),
        ], kinds

        c = w.steps[1]
        assert c.screenshot == "shot_01.png" and (out / "shot_01.png").exists()
        assert c.control_shot == "tpl_01.png" and (out / "tpl_01.png").exists()
        assert c.anchor_shot == "ocr_01.png" and (out / "ocr_01.png").exists()
        # 锚点图以点击点为中心 → 点击点在图内坐标 = 区域一半
        from rpa.config import ANCHOR_REGION_H, ANCHOR_REGION_W
        assert c.anchor_click == [ANCHOR_REGION_W // 2, ANCHOR_REGION_H // 2], c.anchor_click
        # 模板居中于点击点 → 偏移为 (0, 0)（保存时不写非零 offset）
        img = [l for l in c.target.locators if l.kind == "image"][0]
        assert img.template == "tpl_01.png" and img.offset == [0, 0], (img.template, img.offset)

        sc = w.steps[2]
        assert sc.scroll.clicks == 2 and sc.scroll.dy == -2
        assert sc.target and sc.target.raw_coord == [100, 120]
        rel = [l for l in sc.target.locators if l.kind == "relative_coord"][0]
        assert rel.rx == 0.125 and rel.ry == 0.2

        assert w.steps[3].action == "input" and w.steps[3].value == "a"
        assert w.steps[3].input_method == "keystrokes"
        assert w.steps[3].target and w.steps[3].target.window.class_name == "Notepad"
        assert w.steps[4].value == "enter"

        sess = w.finalize()
        assert sess.target_app and sess.target_app.process == "notepad.exe"
        path = out / "recording.json"
        sess.save(path)
        again = Session.load(path)
        assert len(again.steps) == 6
        assert again.steps[1].anchor_shot == "ocr_01.png"
        assert again.steps[1].target.locators[0].kind == "image"


def test_scroll_different_points_not_merged() -> None:
    """滚轮作用于鼠标悬停区域；同方向但换了位置也不能合并。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        w.process(RawEvent("mouse_scroll", _t(0), x=100, y=120, dx=0, dy=-1))
        w.process(RawEvent("mouse_scroll", _t(80), x=260, y=120, dx=0, dy=-1))
        scrolls = [s for s in w.steps if s.action == "scroll"]
        assert len(scrolls) == 2, [(s.scroll.dy, s.target.raw_coord) for s in scrolls]
        assert scrolls[0].target.raw_coord == [100, 120]
        assert scrolls[1].target.raw_coord == [260, 120]


def test_input_vk_reconstruct() -> None:
    """点输入框 → 敲小键盘 688697 → Enter：聚合成 input，vk 兜底重建。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        seq = [RawEvent("mouse_press", _t(0), x=1700, y=1000, button="left")]
        for i, vk in enumerate(("vk102", "vk104", "vk104", "vk102", "vk105", "vk103")):
            seq.append(RawEvent("key_press", _t(200 + i * 80), key=vk))
        seq.append(RawEvent("key_press", _t(900), key="enter"))
        for ev in seq:
            w.process(ev)

        kinds = [s.action for s in w.steps]
        assert kinds == ["window_activate", "click", "input", "key"], kinds
        inp = w.steps[2]
        assert inp.value == "688697", inp.value           # 小键盘 vk → 数字
        assert inp.input_method == "keystrokes"
        assert w.steps[3].value == "enter"


def test_ctrl_shortcut_recorded_as_hotkey() -> None:
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        w.process(RawEvent("mouse_press", _t(0), x=1700, y=1000, button="left"))
        w.process(RawEvent("key_press", _t(200), key="ctrl_l"))
        w.process(RawEvent("key_press", _t(240), key="vk86"))
        w.process(RawEvent("key_release", _t(280), key="vk86"))
        w.process(RawEvent("key_release", _t(320), key="ctrl_l"))

        actions = [s.action for s in w.steps]
        assert actions == ["window_activate", "click", "hotkey"], actions
        assert w.steps[-1].value == "ctrl+v"


def test_ctrl_shortcut_flushes_pending_input() -> None:
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        w.process(RawEvent("mouse_press", _t(0), x=1700, y=1000, button="left"))
        w.process(RawEvent("key_press", _t(200), key="a"))
        w.process(RawEvent("key_press", _t(260), key="ctrl_l"))
        w.process(RawEvent("key_press", _t(300), key="vk67"))
        w.process(RawEvent("key_release", _t(340), key="vk67"))
        w.process(RawEvent("key_release", _t(380), key="ctrl_l"))

        actions = [s.action for s in w.steps]
        assert actions == ["window_activate", "click", "input", "hotkey"], actions
        assert w.steps[2].value == "a"
        assert w.steps[3].value == "ctrl+c"


def _type_seq(w, text):
    w.process(RawEvent("mouse_press", _t(0), x=10, y=10, button="left"))
    for i, ch in enumerate(text):
        w.process(RawEvent("key_press", _t(100 + i * 40), key=ch))
    w.process(RawEvent("key_press", _t(900), key="enter"))


def test_wm_gettext_preferred() -> None:
    """焦点控件文本随打字变化 → 优先用最终快照（IME 上屏中文靠它）。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        # 基线 "" → 打字后 "每股转增股本"（按键流只有拼音字母）
        _patch_focus_text(w, ["", "mei", "每股", "每股转增股本"])
        _type_seq(w, "mgz")
        inp = [s for s in w.steps if s.action == "input"][0]
        assert inp.value == "每股转增股本" and inp.input_method == "wm_gettext", \
            (inp.value, inp.input_method)


def test_snapshot_unchanged_falls_back() -> None:
    """焦点文本纹丝不动（如按钮标题）→ 不可信，退回按键流。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        _patch_focus_text(w, ["确定"])       # 基线=快照="确定"
        _type_seq(w, "abc")
        inp = [s for s in w.steps if s.action == "input"][0]
        assert inp.value == "abc" and inp.input_method == "keystrokes", \
            (inp.value, inp.input_method)


def test_placeholder_guard() -> None:
    """焦点文本是占位符 → 不可信，退回按键流。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        _patch_focus_text(w, ["", "<按拼音查找指标>"])
        _type_seq(w, "abc")
        inp = [s for s in w.steps if s.action == "input"][0]
        assert inp.value == "abc" and inp.input_method == "keystrokes", \
            (inp.value, inp.input_method)


def test_untitled_window_no_activate() -> None:
    """无标题浮层不发 window_activate（但 click 照常）。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s", resolver=FakeResolver(title=None, class_name="TfrmPopup"))
        w.process(RawEvent("mouse_press", _t(0), x=10, y=10, button="left"))
        actions = [s.action for s in w.steps]
        assert actions == ["click"], actions


def test_shell_click_skipped() -> None:
    """任务栏点击不生成步骤（切窗靠 window_activate 体现）。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s",
                    resolver=FakeResolver(title="任务栏", process="explorer.exe",
                                          class_name="Shell_TrayWnd"))
        w.process(RawEvent("mouse_press", _t(0), x=10, y=1060, button="left"))
        assert w.steps == [], [s.action for s in w.steps]


def test_target_app_inference() -> None:
    """target_app 应取最常出现的非 shell 进程（不被任务栏 explorer.exe 带偏）。"""
    from rpa.model import Step

    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")

        def add(proc, title):
            i = len(w.steps)
            w.steps.append(Step(index=i, action="click",
                                target=Target(window=WindowRef(title=title, process=proc, dpi=96))))

        add("explorer.exe", "任务栏")
        add("wmain.exe", "Wind金融终端..Alice")
        add("wmain.exe", "Wind金融终端..Alice")
        add("explorer.exe", "任务切换程序")

        sess = w.finalize()
        assert sess.target_app and sess.target_app.process == "wmain.exe", sess.target_app
        assert sess.target_app.main_title_re == "Wind金融终端..Alice"


def test_click_time_hwnd_passed_to_resolver() -> None:
    """点击瞬间锁定的窗口句柄（listener 在钩子回调抓，弹层未盖）透传给 resolver——
    比 worker 消费时 WindowFromPoint 准（消费时点击已被处理、菜单/浮层可能已盖上
    光标位置）。无 hwnd 的旧事件仍走消费时解析。"""
    r = FakeResolver()
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s", resolver=r)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left", hwnd=0xABCD))
    assert r.last_hwnd == 0xABCD, r.last_hwnd


def test_listener_captures_hwnd_at_click() -> None:
    """listener 在 on_click(pressed=True) 时抓光标下顶层窗口句柄放进事件；
    释放事件不抓（省调用）。抓取失败不影响事件入队。"""
    import rpa.recorder.listener as lm
    from rpa.recorder.listener import InputRecorder

    events = []
    rec = InputRecorder(on_event=events.append, on_stop=lambda: None)

    class _Btn:
        name = "left"

    old = lm.winutil.window_from_point
    lm.winutil.window_from_point = lambda x, y: 0x1234
    try:
        rec._on_click(400, 300, _Btn(), True)     # 按下：抓 hwnd
        rec._on_click(400, 300, _Btn(), False)    # 释放：不抓
        # 抓取抛异常也要照常入队（hwnd=None）
        lm.winutil.window_from_point = lambda x, y: (_ for _ in ()).throw(OSError("x"))
        rec._on_click(10, 20, _Btn(), True)
    finally:
        lm.winutil.window_from_point = old

    assert events[0].kind == "mouse_press" and events[0].hwnd == 0x1234, events[0]
    assert events[1].kind == "mouse_release" and events[1].hwnd is None, events[1]
    assert events[2].kind == "mouse_press" and events[2].hwnd is None, events[2]


def test_template_offset_uses_actual_crop_rect() -> None:
    """屏幕边缘点击：save_crop 会把裁剪区夹到屏幕内（实际矩形小于请求值），
    模板偏移必须按**实际矩形中心**算——旧代码按请求尺寸推中心，落盘偏移
    错位，回放命中模板后点偏（隐藏 bug 回归）。"""
    class EdgeGrabber(FakeGrabber):
        def save_crop(self, frame, bbox, path, require_texture=False):
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            Path(path).write_bytes(b"PNGSTUB")
            l, t, r, b = bbox
            return (max(0, l), max(0, t), r, b)    # 模拟屏幕左上边界夹取

    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s", grabber=EdgeGrabber())
        w.process(RawEvent("mouse_press", _t(0), x=10, y=10, button="left"))
        click = [s for s in w.steps if s.action == "click"][0]
        img = [lo for lo in click.target.locators if lo.kind == "image"][0]
        # 请求区 (-50,-18,70,38) 被夹成 (0,0,70,38)，实际中心 (35,19)
        # → 偏移 = 点击点 − 中心 = (-25,-9)；旧算法会得出 (0,0)
        assert img.offset == [-25, -9], img.offset
        # 锚点图内点击坐标同理按实际原点算
        assert click.anchor_click == [10, 10], click.anchor_click


def test_enrich_adds_ocr_anchor() -> None:
    """录后富化：锚点图 OCR → 离点击最近的文本行成为 ocr locator（带偏移），插到最前。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess = w.finalize()

        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        items = [
            OcrTextItem(text="栏目及内容搜索", bbox=(px - 60, py - 10, px + 60, py + 10)),
            OcrTextItem(text="别处的字", bbox=(px - 150, py - 70, px - 90, py - 55)),
        ]
        calls: list = []

        def fake_ocr(path):
            calls.append(str(path))
            return items

        n = enrich_session(sess, out, ocr_items_fn=fake_ocr)
        assert n == 1 and calls, (n, calls)
        loc = click.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "栏目及内容搜索", loc
        assert loc.offset == [0, 0], loc.offset           # 点击点就在文本行中心

        # 服务失败：不抛、已有锚点不受影响
        w2 = _worker(out)
        w2.process(RawEvent("mouse_press", _t(0), x=1, y=1, button="left"))
        sess2 = w2.finalize()

        def broken(path):
            raise ConnectionError("down")

        assert enrich_session(sess2, out, ocr_items_fn=broken) == 0
        click2 = [s for s in sess2.steps if s.action == "click"][0]
        assert all(lo.kind != "ocr" for lo in click2.target.locators)


def test_double_click_merge() -> None:
    """两次快速同位左击 → 合并为一个 double_click；慢了/离远了 → 两个 click。"""
    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s")
        w._dbl_ms, w._dbl_px = 500, 6            # 固定阈值，不依赖系统设置
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        w.process(RawEvent("mouse_press", _t(200), x=402, y=301, button="left"))
        actions = [s.action for s in w.steps]
        assert actions == ["window_activate", "double_click"], actions
        dbl = w.steps[1]
        assert dbl.screenshot == "shot_01.png" and dbl.anchor_shot == "ocr_01.png"   # 不重复截图

        w2 = _worker(Path(d) / "s2")             # 慢速两击：不合并
        w2._dbl_ms, w2._dbl_px = 500, 6
        w2.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        w2.process(RawEvent("mouse_press", _t(900), x=400, y=300, button="left"))
        assert [s.action for s in w2.steps] == ["window_activate", "click", "click"]

        w3 = _worker(Path(d) / "s3")             # 快速但离得远：不合并
        w3._dbl_ms, w3._dbl_px = 500, 6
        w3.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        w3.process(RawEvent("mouse_press", _t(200), x=480, y=300, button="left"))
        assert [s.action for s in w3.steps] == ["window_activate", "click", "click"]

        w4 = _worker(Path(d) / "s4")             # 三连击：前两击合并，第三击单独成 click
        w4._dbl_ms, w4._dbl_px = 500, 6
        for i in range(3):
            w4.process(RawEvent("mouse_press", _t(i * 150), x=400, y=300, button="left"))
        assert [s.action for s in w4.steps] == ["window_activate", "double_click", "click"], \
            [s.action for s in w4.steps]


def test_input_target_uses_click_window() -> None:
    """输入窗口 = 上次点击的窗口：打字瞬间联想浮层(TfrmSearchResult)抢占前台也不受影响。"""
    class PopupForegroundResolver(FakeResolver):
        def resolve_foreground(self):
            return WindowRef(class_name="TfrmSearchResult", process="wmain.exe")

    with tempfile.TemporaryDirectory() as d:
        w = _worker(Path(d) / "s",
                    resolver=PopupForegroundResolver(title="Wind金融终端..Alice",
                                                     process="wmain.exe",
                                                     class_name="TMasterForm"))
        w.process(RawEvent("mouse_press", _t(0), x=829, y=18, button="left"))
        for i, ch in enumerate("600589"):
            w.process(RawEvent("key_press", _t(100 + i * 40), key=ch))
        w.process(RawEvent("key_press", _t(900), key="enter"))
        inp = [s for s in w.steps if s.action == "input"][0]
        assert inp.target and inp.target.window.class_name == "TMasterForm", \
            inp.target.window.class_name        # 点击窗口，而非前台浮层


def test_enrich_edge_reference() -> None:
    """点击在文字左/右侧（树形展开器/复选框）→ 偏移参照最近**边缘**，offset_from 落盘。
    回放 OCR 行合并导致"中心"漂移时，边缘参照不受影响。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        w.process(RawEvent("mouse_press", _t(100), x=500, y=400, button="left"))
        sess = w.finalize()
        clicks = [s for s in sess.steps if s.action == "click"]
        px, py = clicks[0].anchor_click                  # 锚点图内点击点（两步相同）

        def fake_ocr(path):
            if str(path).endswith(f"ocr_{clicks[0].index:02d}.png"):
                # 文字在点击点右边 18px 起 → 点击在 bbox 左侧（左边展开器）
                return [OcrTextItem(text="财务数据", bbox=(px + 18, py - 8, px + 110, py + 8))]
            # 文字在点击点左边 → 点击在 bbox 右侧（右边展开器）
            return [OcrTextItem(text="财务数据", bbox=(px - 110, py - 8, px - 18, py + 8))]

        assert enrich_session(sess, out, ocr_items_fn=fake_ocr) == 2
        l1 = clicks[0].target.locators[0]
        assert l1.kind == "ocr" and l1.offset_from == "left", l1
        assert l1.offset == [-18, 0], l1.offset          # 相对左边缘中点
        l2 = clicks[1].target.locators[0]
        assert l2.kind == "ocr" and l2.offset_from == "right", l2
        assert l2.offset == [18, 0], l2.offset           # 相对右边缘中点


def test_enrich_skips_dynamic_text() -> None:
    """点击点**旁边**的动态数字（点不在其框内）不当锚点：选附近的稳定文本；
    附近只有动态数字则不加锚点。（点在框内的另见 test_enrich_clicked_on_digits_kept）"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click

        items = [
            OcrTextItem(text="-1.84% 三 三 16:42:25", bbox=(px + 8, py - 8, px + 96, py + 8)),
            OcrTextItem(text="十大股东明细", bbox=(px - 40, py + 20, px + 40, py + 36)),
        ]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 1
        loc = click.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "十大股东明细", loc

        # 附近只有动态数字（点不在框内）→ 不加锚点
        w2 = _worker(out)
        w2.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess2 = w2.finalize()
        only_dyn = [OcrTextItem(text="11924亿", bbox=(px + 12, py - 6, px + 72, py + 8))]
        assert enrich_session(sess2, out, ocr_items_fn=lambda p: only_dyn) == 0
        click2 = [s for s in sess2.steps if s.action == "click"][0]
        assert all(lo.kind != "ocr" for lo in click2.target.locators)


def test_enrich_clicked_on_digits_kept() -> None:
    """点击点落在纯数字文字框**内**（网页下拉的 "2024" 选项、数字页签）→
    用户刻意点了它，保留为锚点（普通窗口，无需 ComboLBox）。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out, resolver=FakeResolver(title="啄木鸟", process="chrome.exe",
                                               class_name="Chrome_WidgetWin_1"))
        w.process(RawEvent("mouse_press", _t(0), x=1175, y=260, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        # 点击点在 "2024" 的 bbox 内 → 保留；旁边的动态数字（点不在框内）仍被过滤
        items = [OcrTextItem(text="2024", bbox=(px - 20, py - 8, px + 20, py + 8)),
                 OcrTextItem(text="-1.84%", bbox=(px + 30, py - 8, px + 80, py + 8))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 1
        loc = click.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "2024", loc


def test_enrich_clicked_on_dynamic_text_dropped() -> None:
    """点击点落在**动态行情/时间样文本**框内（点了涨跌幅单元格/时钟区域）→
    不记 OCR 锚点：回放时该值必已变化，锚不上还可能碎片伪命中点去状态栏同款
    数字。该步走图像/坐标回放。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        items = [OcrTextItem(text="-1.84%", bbox=(px - 24, py - 8, px + 24, py + 8))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 0
        assert all(lo.kind != "ocr" for lo in click.target.locators)


def test_enrich_dropdown_keeps_option_digits() -> None:
    """下拉弹窗(ComboLBox)里点的选项就算是纯数字（年份 2024）也要保留为锚点——
    它是 select 参数化的值来源，不是环境噪声。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out, resolver=FakeResolver(title=None, process="wmain.exe",
                                               class_name="ComboLBox"))
        w.process(RawEvent("mouse_press", _t(0), x=939, y=603, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        items = [OcrTextItem(text="2024", bbox=(px - 20, py - 8, px + 20, py + 8))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 1
        loc = click.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "2024", loc


def test_enrich_row_hit_next_to_option_digits() -> None:
    """点击落在选项文字 bbox **侧旁的行内空白**（点下拉 "2025" 行时偏右十几像素）→
    同行容差命中，仍取该行文字做锚点（参数化 year 的值来源）。
    几何来自真实案例 20260713_131756 第 2 步：'2025' bbox 右边缘距点击点 15px。
    同一行更近处若是行情样数字（%/时间/单位尾缀）则不捡。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=942, y=687, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        # 复刻真实 OCR 结果的相对几何：目标行文字在点击点左侧，右边缘距 15px
        items = [
            OcrTextItem(text="2026", bbox=(px - 46, py - 32, px - 14, py - 18)),
            OcrTextItem(text="2025", bbox=(px - 46, py - 3, px - 15, py + 9)),
            OcrTextItem(text="2024", bbox=(px - 46, py + 24, px - 15, py + 37)),
        ]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 1
        loc = click.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "2025", loc
        assert loc.offset_from == "right" and loc.offset == [15, -3], loc
        # 2026/2025/2024 左对齐纵向堆叠 = 下拉列表 → 选项点击，值得参数化
        assert click.option_click is True, click.option_click

        # 同行、距离更近(8px)的行情样数字：不因同行容差被捡走
        w2 = _worker(out)
        w2.process(RawEvent("mouse_press", _t(0), x=942, y=687, button="left"))
        sess2 = w2.finalize()
        items2 = [OcrTextItem(text="-1.84%", bbox=(px + 8, py - 6, px + 60, py + 8)),
                  OcrTextItem(text="2025", bbox=(px - 46, py - 3, px - 15, py + 9))]
        assert enrich_session(sess2, out, ocr_items_fn=lambda p: items2) == 1
        click2 = [s for s in sess2.steps if s.action == "click"][0]
        loc2 = click2.target.locators[0]
        assert loc2.kind == "ocr" and loc2.text == "2025", loc2
        # 孤立文字（无对齐列结构）→ 非选项，不参数化
        assert click2.option_click is False, click2.option_click


def test_enrich_option_click_flag() -> None:
    """选项判定：点中的文字是「纵向对齐列」一员(≥3行) → option_click=True；
    横向成对的按钮（确定/取消）→ False；稳定文本兜底锚点（没点中文字）→ False。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))   # 点"确定"
        w.process(RawEvent("mouse_press", _t(100), x=500, y=400, button="left"))  # 点树旁小控件
        sess = w.finalize()
        clicks = [s for s in sess.steps if s.action == "click"]
        px, py = clicks[0].anchor_click

        def fake_ocr(path):
            if str(path).endswith(f"ocr_{clicks[0].index:02d}.png"):
                # 确定/取消横向成对：无对齐列 → 非选项
                return [OcrTextItem(text="确定", bbox=(px - 20, py - 8, px + 20, py + 8)),
                        OcrTextItem(text="取消", bbox=(px + 50, py - 8, px + 90, py + 8))]
            # 稳定文本兜底（点击在文字下方 30px，没点中）：无论环境如何都非选项
            return [OcrTextItem(text="财务数据", bbox=(px - 40, py - 38, px + 40, py - 22))]

        assert enrich_session(sess, out, ocr_items_fn=fake_ocr) == 2
        assert clicks[0].option_click is False, clicks[0].option_click
        assert clicks[1].option_click is False, clicks[1].option_click


def test_enrich_option_click_real_cases() -> None:
    """真实误判三案例（录制 20260713_145401）回归，bbox 取自真机 OCR：
    ① 点"2023"行距文字右缘 27px（旧水平容差 24 差 3px）→ 同行命中 → 选项；
    ② 点"欧元"行比文字顶边高 3px（旧判定无垂直放宽）+ 货币名以"元"结尾
      （旧单位尾缀规则误伤）→ 选项；
    ③ "输入代码"标签下方的行情条/新闻条恰好左对齐成"列" → 列邻居须像
      选项/稳定文本 → 非选项，不再生成 pick 参数。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        for i in range(3):
            w.process(RawEvent("mouse_press", _t(i * 800), x=400 + i * 200, y=300, button="left"))
        sess = w.finalize()
        clicks = [s for s in sess.steps if s.action == "click"]
        px, py = clicks[0].anchor_click

        def _sh(bbox, dx, dy):          # 真实 bbox 平移到测试锚点坐标系
            x1, y1, x2, y2 = bbox
            return (x1 + dx, y1 + dy, x2 + dx, y2 + dy)

        year_col = [OcrTextItem(text=t, bbox=_sh(b, px - 170, py - 75)) for t, b in [
            ("2025", (111, 15, 142, 28)), ("2024", (111, 42, 143, 55)),
            ("2023", (110, 70, 143, 84)), ("2022", (110, 99, 143, 112)),
            ("2021", (110, 126, 141, 140))]]
        currency_col = [OcrTextItem(text=t, bbox=_sh(b, px - 170, py - 75)) for t, b in [
            ("美元", (125, 0, 156, 10)), ("港元", (125, 23, 156, 37)),
            ("英镑", (125, 51, 155, 66)), ("欧元", (125, 78, 155, 94)),
            ("日元", (127, 106, 156, 121)), ("新加坡元", (124, 134, 184, 149))]]
        label_panel = [OcrTextItem(text=t, bbox=_sh(b, px - 86, py - 75)) for t, b in [
            ("输入代码", (3, 67, 62, 84)),
            ("沪：3910.85-85.32-2.13%", (3, 98, 211, 113)),
            ("14:53 财联社7月13日电,越南VN指数跌幅", (4, 120, 256, 136))]]
        feeds = {clicks[0].index: year_col, clicks[1].index: currency_col,
                 clicks[2].index: label_panel}

        def fake_ocr(path):
            idx = int(str(path)[-6:-4])
            return feeds[idx]

        assert enrich_session(sess, out, ocr_items_fn=fake_ocr) == 3
        l0 = clicks[0].target.locators[0]
        assert l0.text == "2023" and clicks[0].option_click is True, (l0, clicks[0].option_click)
        l1 = clicks[1].target.locators[0]
        assert l1.text == "欧元" and clicks[1].option_click is True, (l1, clicks[1].option_click)
        l2 = clicks[2].target.locators[0]
        assert l2.text == "输入代码" and clicks[2].option_click is False, \
            (l2, clicks[2].option_click)


def test_enrich_skips_symbol_anchor() -> None:
    """点中的是单符号（日期清空钮⊗被 OCR 读成 '+'）→ 不记 OCR 锚点，
    且重富化会清掉旧录制里已存的符号锚点（回放走图像/坐标）。"""
    from rpa.model import Locator
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=1180, y=464, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        # 模拟旧录制已存的坏锚点：重富化应清掉
        click.target.locators.insert(0, Locator(kind="ocr", text="+", match="contains"))

        items = [OcrTextItem(text="+", bbox=(px - 6, py - 6, px + 6, py + 6))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: items) == 0
        assert all(lo.kind != "ocr" for lo in click.target.locators), click.target.locators


def test_row_label_extraction() -> None:
    """行标签提取（整窗坐标）：①弹窗外走条带法——同行最左稳定文本，同行没有
    再放宽垂直；'请选择日期' 占位符不算；②弹窗内走**分组标签**——组标签在
    最左列且垂直居中于组，组边界对称递推（复合组的点击归对组，真实事故回归：
    去年中报/使用多报告期不再被当成键）。"""
    from PIL import Image

    from rpa.recorder.enrich import _row_label_at
    from rpa.runtime.ocr_anchor import is_stable_anchor_text
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        shot = Path(d) / "shot.png"
        Image.new("RGB", (1400, 900), "white").save(shot)

        # ① 弹窗外：同行最左（点击 (700,400)，标签在 (300,392)）
        on_row = [
            OcrTextItem(text="收费类型", bbox=(300, 392, 364, 410)),
            OcrTextItem(text="前端", bbox=(600, 393, 636, 411)),      # 更靠右：不选
        ]
        assert _row_label_at(shot, (700, 400), lambda p: on_row,
                             is_stable_anchor_text) == "收费类型"

        # 同行只有占位符 + 组标签在上方不同行 → 放宽垂直取最左
        off_row = [
            OcrTextItem(text="交易日期", bbox=(300, 530, 364, 548)),
            OcrTextItem(text="请选择日期", bbox=(540, 592, 620, 610)),
        ]
        assert _row_label_at(shot, (700, 600), lambda p: off_row,
                             is_stable_anchor_text) == "交易日期"

        # ② 弹窗内：分组标签（现金分红总额布局：报告期组含自定义行，
        #    标签垂直居中 → 自定义行(y=620)在 报告期 组底(2*560-460=660)之内，
        #    不会被就近分给下方的 币种(y=700)）
        dialog = [
            OcrTextItem(text="参数编辑器-现金分红总额", bbox=(700, 430, 900, 450)),
            OcrTextItem(text="报告期", bbox=(710, 550, 758, 570)),
            OcrTextItem(text="去年年报", bbox=(880, 480, 944, 498)),
            OcrTextItem(text="去年三季", bbox=(880, 590, 944, 608)),
            OcrTextItem(text="2026", bbox=(880, 612, 916, 630)),      # 自定义行年份框
            OcrTextItem(text="币种", bbox=(710, 690, 742, 710)),
            OcrTextItem(text="原始币种", bbox=(880, 690, 944, 710)),
            OcrTextItem(text="确定", bbox=(1150, 800, 1190, 820)),
        ]
        fn = lambda p: dialog
        assert _row_label_at(shot, (950, 620), fn,
                             is_stable_anchor_text) == "报告期"   # 自定义行年份框 opener
        assert _row_label_at(shot, (1000, 700), fn,
                             is_stable_anchor_text) == "币种"
        assert _row_label_at(shot, (900, 485), fn,
                             is_stable_anchor_text) == "报告期"   # 组顶部的单选行


def test_enrich_far_text_ignored() -> None:
    """点击点附近没有文字（图标按钮）→ 不硬贴远处文本锚点。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        far = [OcrTextItem(text="很远的字", bbox=(px + 100, py + 65, px + 160, py + 74))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: far) == 0
        assert all(lo.kind != "ocr" for lo in click.target.locators)


def test_enrich_fallback_vertical_cap() -> None:
    """真实事故：占位符不在屏（输入框已聚焦）时，兜底把点击**下方 63px 的
    新闻滚动条**捞成锚点——动态内容回放必失效。兜底锚点限垂直 ±48px；
    同行的稳定标签（±5px）照常可用。"""
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "sess"
        w = _worker(out)
        w.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess = w.finalize()
        click = [s for s in sess.steps if s.action == "click"][0]
        px, py = click.anchor_click
        news = [OcrTextItem(text="国际融资租赁有限公司：拟发行债券用于",
                            bbox=(px - 170, py + 56, px + 130, py + 70))]
        assert enrich_session(sess, out, ocr_items_fn=lambda p: news) == 0
        assert all(lo.kind != "ocr" for lo in click.target.locators)

        w2 = _worker(out)
        w2.process(RawEvent("mouse_press", _t(0), x=400, y=300, button="left"))
        sess2 = w2.finalize()
        click2 = [s for s in sess2.steps if s.action == "click"][0]
        px, py = click2.anchor_click
        label = [OcrTextItem(text="国际融资租赁有限公司：拟发行债券用于",
                             bbox=(px - 170, py + 56, px + 130, py + 70)),
                 OcrTextItem(text="导出设置", bbox=(px - 120, py - 12, px - 56, py + 4))]
        assert enrich_session(sess2, out, ocr_items_fn=lambda p: label) == 1
        loc = click2.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "导出设置", loc


def test_enrich_popup_strict_row_and_value_backread() -> None:
    """弹层拾取双修（真实事故 20260715_132658：点'年报'被就近锚到上一行'三季'，
    参数值录反）：
    ① 弹层（无标题窗）里行命中须**严格 bbox 包含**——下拉行无缝平铺，越界=邻行；
      读不出时清掉旧锚点、不做"附近稳定文本"兜底；
    ② 选值回读：拾取后下一张编辑器截图里 opener 位置的显示值 = 所选值。"""
    from PIL import Image

    from rpa.model import Step
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    edt = WindowRef(title="参数编辑器 - X", process="w.exe", class_name="TfrmX",
                    rect=[300, 200, 800, 500])
    pop = WindowRef(title=None, process="w.exe", class_name="ComboLBox",
                    rect=[600, 320, 760, 420])

    def clk(i, w, raw, old_ocr=None):
        locs = []
        if old_ocr:
            locs.append(Locator(kind="ocr", text=old_ocr, match="contains",
                                offset=[0, 0]))
        locs.append(Locator(kind="relative_coord", rx=0.5, ry=0.5, dpi=96))
        return Step(index=i, action="click", target=Target(
            window=w, locators=locs, raw_coord=list(raw)),
            screenshot=f"shot_{i:02d}.png", anchor_shot=f"ocr_{i:02d}.png",
            anchor_click=[170, 75])

    with tempfile.TemporaryDirectory() as d:
        out = Path(d)
        for i in (1, 2, 3):
            Image.new("RGB", (340, 150), "white").save(out / f"ocr_{i:02d}.png")
            Image.new("RGB", (1000, 600), "white").save(out / f"shot_{i:02d}.png")
        opener = clk(1, edt, (700, 300))
        pick = clk(2, pop, (650, 395), old_ocr="三季")   # 旧锚点=邻行（应被清除）
        closer = clk(3, edt, (750, 480))
        sess = Session(session_id="pv", steps=[opener, pick, closer])

        def fake_ocr(path):
            name = str(path)
            if name.endswith("ocr_02.png"):
                # 弹层锚点图：被点行（悬停高亮）读不出，只有上一行 '三季'——
                # 其 bbox 不含点击点 (170,75) → 严格包含判定拒绝
                return [OcrTextItem(text="三季", bbox=(150, 58, 190, 72))]
            if "rpa_val_" in name:
                # 选值回读：closer 截图里 opener(700,300) 位置的显示值 '年报'
                # （裁剪原点 (510,284) → 裁剪坐标 (190,16) 附近）
                return [OcrTextItem(text="年报", bbox=(160, 8, 210, 24))]
            return []

        enrich_session(sess, out, ocr_items_fn=fake_ocr)
        assert all(lo.kind != "ocr" for lo in pick.target.locators), \
            pick.target.locators                       # 邻行旧锚点被清除
        assert pick.option_value == "年报", pick.option_value   # 回读出所选值

        # 对照：被点行可读（bbox 含点击点）→ 锚点照常保留
        pick2 = clk(2, pop, (650, 395), old_ocr=None)
        sess2 = Session(session_id="pv2", steps=[opener, pick2, closer])

        def fake_ocr2(path):
            if str(path).endswith("ocr_02.png"):
                return [OcrTextItem(text="年报", bbox=(150, 68, 190, 82))]
            return []

        enrich_session(sess2, out, ocr_items_fn=fake_ocr2)
        loc = pick2.target.locators[0]
        assert loc.kind == "ocr" and loc.text == "年报", pick2.target.locators


def test_enrich_inwindow_dropdown_backread() -> None:
    """同窗口内下拉的选值回读（新 EDE 模块：下拉在主窗内渲染、不弹 ComboLBox）：
    上一击=opener，本击在其正下方，且 opener 位置显示值前后**变了** → 拾取步，
    option_value=新显示值；显示值没变（点单选/无关点击）→ 不判为拾取。
    真实事故：点'人民币'被就近锚到'原始币种'且无弹层结构信号 → 币种整组丢失。"""
    from PIL import Image

    from rpa.model import Step
    from rpa.recorder.enrich import enrich_session
    from rpa.util.ocrutil import OcrTextItem

    win = WindowRef(title="Wind金融终端..X", process="w.exe",
                    class_name="TMasterForm", rect=[0, 0, 1920, 1040])

    def clk(i, raw):
        return Step(index=i, action="click", target=Target(
            window=win, raw_coord=list(raw),
            locators=[Locator(kind="relative_coord", rx=0.5, ry=0.5, dpi=96)]),
            screenshot=f"shot_{i:02d}.png", anchor_shot=f"ocr_{i:02d}.png",
            anchor_click=[170, 75])

    with tempfile.TemporaryDirectory() as d:
        out = Path(d)
        # opener 截图（旧显示值）红底；pick 之后的截图（新显示值）蓝底——
        # 假 OCR 按裁剪图底色区分该返回哪个显示值
        for i, color in ((1, "red"), (2, "red"), (3, "blue")):
            Image.new("RGB", (340, 150), "white").save(out / f"ocr_{i:02d}.png")
            Image.new("RGB", (1920, 1040), color).save(out / f"shot_{i:02d}.png")
        opener = clk(1, (1001, 577))
        pick = clk(2, (978, 632))                 # opener 正下方 55px（下拉项）
        closer = clk(3, (1137, 700))              # 与 pick 横向偏 159px…
        sess = Session(session_id="iw", steps=[opener, pick, closer])

        def fake_ocr(path):
            name = str(path)
            if "rpa_val_" in name:
                px = Image.open(path).convert("RGB").getpixel((5, 5))
                text = "人民币" if px[2] > px[0] else "原始币种"   # 蓝=新 红=旧
                return [OcrTextItem(text=text, bbox=(160, 8, 220, 24))]
            return []

        enrich_session(sess, out, ocr_items_fn=fake_ocr)
        assert pick.option_value == "人民币", pick.option_value
        # closer 相对 pick 横向偏 159px < 170 但 shot 之后没有编辑器截图 → 不误判
        assert closer.option_value is None, closer.option_value

        # 显示值没变（点的是单选/无关位置）→ 不判为拾取
        opener2, pick2 = clk(1, (900, 500)), clk(2, (905, 560))
        closer2 = clk(3, (1100, 640))
        sess2 = Session(session_id="iw2", steps=[opener2, pick2, closer2])

        def fake_ocr2(path):
            if "rpa_val_" in str(path):
                return [OcrTextItem(text="今年一季", bbox=(160, 8, 220, 24))]
            return []

        enrich_session(sess2, out, ocr_items_fn=fake_ocr2)
        assert pick2.option_value is None, pick2.option_value

        # 两击之间夹了输入/按键 → 显示值变化归因于键入，不判为拾取
        # （真实事故：币种聚焦+键入'riyuan ' 后，单位设置 opener 被记上
        # option_value='日元'，千元/日元 全挤进币种组）
        focus3, pick3 = clk(1, (1085, 559)), clk(2, (1039, 587))
        typed = Step(index=9, action="input", value="riyuan ",
                     target=Target(window=win))
        entered = Step(index=10, action="key", value="enter")
        closer3 = clk(3, (1137, 700))
        sess3 = Session(session_id="iw3",
                        steps=[focus3, typed, entered, pick3, closer3])
        enrich_session(sess3, out, ocr_items_fn=fake_ocr)   # 红→蓝=显示值变了
        assert pick3.option_value is None, pick3.option_value


def main() -> int:
    test_default_session_id_uses_seconds_only()
    test_threaded()
    test_assembly_and_artifacts()
    test_scroll_different_points_not_merged()
    test_input_vk_reconstruct()
    test_ctrl_shortcut_recorded_as_hotkey()
    test_ctrl_shortcut_flushes_pending_input()
    test_wm_gettext_preferred()
    test_snapshot_unchanged_falls_back()
    test_placeholder_guard()
    test_untitled_window_no_activate()
    test_shell_click_skipped()
    test_target_app_inference()
    test_double_click_merge()
    test_input_target_uses_click_window()
    test_click_time_hwnd_passed_to_resolver()
    test_listener_captures_hwnd_at_click()
    test_template_offset_uses_actual_crop_rect()
    test_enrich_adds_ocr_anchor()
    test_enrich_edge_reference()
    test_enrich_skips_dynamic_text()
    test_enrich_clicked_on_digits_kept()
    test_enrich_clicked_on_dynamic_text_dropped()
    test_enrich_dropdown_keeps_option_digits()
    test_enrich_row_hit_next_to_option_digits()
    test_enrich_option_click_flag()
    test_enrich_option_click_real_cases()
    test_enrich_skips_symbol_anchor()
    test_row_label_extraction()
    test_enrich_far_text_ignored()
    test_enrich_fallback_vertical_cap()
    test_enrich_popup_strict_row_and_value_backread()
    test_enrich_inwindow_dropdown_backread()
    print("OK  worker: 组装/滚动合并/截图+锚点图+模板偏移/线程join/window_activate/"
          "输入聚合(vk重建+WM_GETTEXT判别)/target_app推断/OCR富化 全过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
