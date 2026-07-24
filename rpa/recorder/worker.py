"""录制 Worker：消费 RawEvent → 取窗口信息/截图 → 组装 Step → 汇总成 Session。

线程模型：pynput 回调把 RawEvent 入队，本 Worker 在自己的线程里消费（mss 有线程
亲和性，集中在此线程使用）。

去 UIA 版：点击处理只做 Win32 窗口解析 + 截图裁剪（毫秒级、不卡录制）。
定位锚点在**录制结束后**由 enrich 阶段统一做 OCR 补齐（见 rpa/recorder/enrich.py），
录制过程零网络调用。

- 点击：存全图 shot_XX.png + 点击点周边锚点图 ocr_XX.png（给录后 OCR 用）
  + 模板小图 tpl_XX.png（OpenCV 模板匹配用；平坦无纹理区域自动跳过）。
- 按键聚合：连续可见字符合并成一个 input 步骤；遇到边界（点击/滚动/Enter/Tab/
  方向键…）就 flush。终值优先 WM_GETTEXT 读焦点控件（IME 上屏中文靠它；Wind 的
  VCL 控件是真窗口读得到；CEF/自绘读不到则退回按键流重建）。
- 窗口变化时自动插入 window_activate；任务栏/任务切换器点击直接跳过。

可测试性：resolver/grabber 可注入，process() 不依赖线程，可直接调用。
"""
from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import Optional

from rpa.config import ANCHOR_REGION_H, ANCHOR_REGION_W, TEMPLATE_H, TEMPLATE_W
from rpa.model import Env, Scroll, Session, Step, Target, TargetApp
from rpa.recorder import winutil
from rpa.recorder.events import RawEvent

_MODIFIER_PREFIXES = ("ctrl", "alt", "shift", "cmd")
_MODIFIER_ORDER = ("ctrl", "alt", "shift", "cmd")
_SHELL_PROCESSES = {"explorer.exe"}                       # 任务栏所属进程
_SHELL_WINDOW_CLASSES = {                                 # 任务栏/任务切换器：仅作切窗手段
    "Shell_TrayWnd", "Shell_SecondaryTrayWnd",
    "TaskListThumbnailWnd", "MultitaskingViewFrame",
}
_LOCK_KEYS = {"caps_lock", "num_lock", "scroll_lock"}
_VK_CHAR = {  # 按键流重建兜底：小键盘等无 char 的键
    96: "0", 97: "1", 98: "2", 99: "3", 100: "4", 101: "5", 102: "6", 103: "7",
    104: "8", 105: "9", 110: ".", 106: "*", 107: "+", 109: "-", 111: "/",
}
_VK_HOTKEY = {
    **{i: chr(i).lower() for i in range(65, 91)},
    **{i: str(i - 48) for i in range(48, 58)},
    **_VK_CHAR,
}


def _is_modifier(name: str) -> bool:
    return bool(name) and name.startswith(_MODIFIER_PREFIXES)


def _modifier_name(name: str) -> Optional[str]:
    for prefix in _MODIFIER_PREFIXES:
        if name == prefix or name.startswith(prefix + "_"):
            return prefix
    return None


def _hotkey_key(name: str) -> str:
    if name == "space":
        return "space"
    if len(name) == 1:
        return name.lower()
    if name.startswith("vk"):
        try:
            return _VK_HOTKEY.get(int(name[2:]), name).lower()
        except ValueError:
            return name.lower()
    return name.lower()


def _should_record_hotkey(modifiers: set[str], key_name: str) -> bool:
    if not modifiers:
        return False
    if modifiers & {"ctrl", "alt", "cmd"}:
        return True
    return modifiers == {"shift"} and _classify_key(key_name) != "content"


def _looks_like_placeholder(s: str) -> bool:
    """水印/占位符文本，如 <按拼音查找指标>、〈请输入〉。这类不是用户真实输入。"""
    s = (s or "").strip()
    return len(s) >= 2 and (s[0], s[-1]) in (("<", ">"), ("〈", "〉"), ("【", "】"), ("[", "]"))


def _classify_key(name: str) -> str:
    """content（计入文本）/ edit（退格）/ boundary（切分并单独成步）/ ignore。"""
    if not name or name in _LOCK_KEYS or name.startswith(_MODIFIER_PREFIXES):
        return "ignore"
    if name == "space" or len(name) == 1 or name.startswith("vk"):
        return "content"
    if name == "backspace":
        return "edit"
    return "boundary"   # enter / tab / esc / 方向键 / 功能键…


def _centered_region(x: int, y: int, w: int, h: int) -> tuple:
    return (x - w // 2, y - h // 2, x + (w + 1) // 2, y + (h + 1) // 2)


def _same_scroll_point(a: Optional[Target], b: Optional[Target]) -> bool:
    """连续滚动只在同一悬停区域合并；不同表格/面板滚轮语义可能完全不同。"""
    if not a or not b or not a.raw_coord or not b.raw_coord:
        return False
    aw, bw = a.window, b.window
    if aw and bw and (aw.process, aw.title, aw.class_name) != (bw.process, bw.title, bw.class_name):
        return False
    return abs(a.raw_coord[0] - b.raw_coord[0]) <= 8 and abs(a.raw_coord[1] - b.raw_coord[1]) <= 8


class RecordWorker(threading.Thread):
    def __init__(self, events: "queue.Queue[RawEvent]", stop: threading.Event,
                 out_dir, session_id: str, resolver=None, grabber=None):
        super().__init__(daemon=True)
        self._events = events
        # 注意：不能叫 self._stop —— 会覆盖 threading.Thread 内部的 _stop() 方法，
        # 导致 join() 抛 "'Event' object is not callable"。
        self._stop_event = stop
        self._out = Path(out_dir)
        self._session_id = session_id
        self._resolver = resolver
        self._grabber = grabber

        self.steps: list[Step] = []
        self._last_t: Optional[float] = None
        # 输入聚合状态
        self._input_keys: list[str] = []
        self._input_target: Optional[Target] = None
        self._input_t: Optional[float] = None
        self._input_baseline: Optional[str] = None   # 输入开始时焦点控件文本（判别快照是否可信）
        self._input_snapshot: Optional[str] = None   # 最近一次按键后的焦点控件文本
        self._pressed_modifiers: set[str] = set()
        # 窗口跟踪
        self._last_window_key: Optional[tuple] = None
        self._last_click_window = None      # 上一次点击所在窗口（输入步焦点校验的参照）
        # 双击识别：与 OS 判定一致（间隔/位移阈值取系统设置）
        self._dbl_ms, self._dbl_px = winutil.double_click_metrics()
        self._last_click: Optional[dict] = None   # {"t","x","y","step"}，合并第二次快速左击

    # —— 线程主循环 ——
    def run(self) -> None:
        if self._resolver is None:
            from rpa.recorder.resolver import PointResolver
            self._resolver = PointResolver()
        if self._grabber is None:
            from rpa.recorder.capture import ScreenGrabber
            self._grabber = ScreenGrabber()
        try:
            while not self._stop_event.is_set() or not self._events.empty():
                try:
                    ev = self._events.get(timeout=0.1)
                except queue.Empty:
                    continue
                try:
                    self.process(ev)
                except Exception as e:  # 单事件出错不致中断整段录制
                    print(f"  ! 处理事件出错（已跳过）：{e!r}")
            self._flush_input()           # 收尾：把最后一段输入落下来
        finally:
            if hasattr(self._grabber, "close"):
                self._grabber.close()

    def _dt(self, t: float) -> int:
        dt = 0 if self._last_t is None else int((t - self._last_t) * 1000)
        self._last_t = t
        return dt

    # —— 单事件分发（核心，可直接单测）——
    def process(self, ev: RawEvent) -> None:
        if ev.kind == "mouse_press":
            if ev.button == "left":
                self._click_step(ev, "click")
            elif ev.button == "right":
                self._click_step(ev, "right_click")
        elif ev.kind == "mouse_scroll":
            self._scroll_step(ev)
        elif ev.kind == "key_press":
            self._key_press(ev)
        elif ev.kind == "key_release":
            self._key_release(ev)
        # mouse_release 忽略

    # —— 点击 ——
    def _click_step(self, ev: RawEvent, action: str) -> None:
        if action == "click" and self._merge_double_click(ev):
            return
        frame = self._grabber.grab()
        # 优先用点击瞬间锁定的窗口句柄（listener 抓，弹层未盖）；旧事件无 hwnd 退回
        ct = self._resolver.resolve_click(ev.x, ev.y, hwnd=getattr(ev, "hwnd", None))
        win = ct.target.window

        self._flush_input()   # 上一段输入属于上一个窗口，先结清
        if win and win.class_name in _SHELL_WINDOW_CLASSES:
            print("  ·· 跳过任务栏/任务切换器点击（→ 用 window_activate 体现切窗）")
            return
        self._maybe_window_activate(win, ev.t)
        self._last_click_window = win

        idx = len(self.steps)
        shot = f"shot_{idx:02d}.png"
        self._grabber.save_full(frame, self._out / shot)

        # 锚点图：点击点周边横条，录制结束后 enrich 阶段对它做 OCR 生成文本锚点
        anchor_shot, anchor_click = self._save_anchor(frame, idx, ev.x, ev.y)

        # 模板小图：点击点为中心的小块，回放用 OpenCV 模板匹配；平坦区域不存（会到处误匹配）
        control_shot = self._save_template(frame, idx, ev.x, ev.y, ct.target)

        step = Step(
            index=idx, action=action, t_offset_ms=self._dt(ev.t),
            target=ct.target, screenshot=shot, control_shot=control_shot,
            anchor_shot=anchor_shot, anchor_click=anchor_click,
            locator_hint=ct.hint,
        )
        self.steps.append(step)
        # 记录本次左击：下一次快速同位左击将把本步升级成 double_click
        self._last_click = ({"t": ev.t, "x": ev.x, "y": ev.y, "step": step}
                            if action == "click" else None)
        print(f"  [{idx}] {action}: {ct.label}")

    def _merge_double_click(self, ev: RawEvent) -> bool:
        """第二次快速同位左击 → 把上一步 click 升级为 double_click（不重复截图/锚点）。
        阈值取系统双击设置：OS 认为是双击的，这里就合并。中间夹了任何步骤/输入则不合并。"""
        lc = self._last_click
        self._last_click = None                    # 三连击不再继续合并
        if (lc is None or not self.steps or self.steps[-1] is not lc["step"]
                or lc["step"].action != "click" or self._input_keys):
            return False
        if ((ev.t - lc["t"]) * 1000 > self._dbl_ms
                or abs((ev.x or 0) - lc["x"]) > self._dbl_px
                or abs((ev.y or 0) - lc["y"]) > self._dbl_px):
            return False
        lc["step"].action = "double_click"
        self._dt(ev.t)                             # 下一步的间隔从第二击算起
        print(f"  [{lc['step'].index}] click → double_click")
        return True

    def _save_anchor(self, frame, idx: int, x: int, y: int):
        region = _centered_region(x, y, ANCHOR_REGION_W, ANCHOR_REGION_H)
        name = f"ocr_{idx:02d}.png"
        rect = self._grabber.save_crop(frame, region, self._out / name)
        if not rect:
            return None, None
        return name, [int(x - rect[0]), int(y - rect[1])]

    def _save_template(self, frame, idx: int, x: int, y: int, target) -> Optional[str]:
        region = _centered_region(x, y, TEMPLATE_W, TEMPLATE_H)
        name = f"tpl_{idx:02d}.png"
        rect = self._grabber.save_crop(frame, region, self._out / name,
                                       require_texture=True)
        if not rect:
            return None
        # 模板中心相对点击点的偏移：回放命中模板后 点击点 = 模板中心 + offset。
        # 中心必须按**实际裁剪矩形**算——屏幕边缘点击的裁剪区被夹小，按请求
        # 尺寸推中心会让偏移错位（回放命中模板后点偏）
        cx = (rect[0] + rect[2]) // 2
        cy = (rect[1] + rect[3]) // 2
        for loc in target.locators:
            if loc.kind == "image":
                loc.template = name
                loc.offset = [int(x - cx), int(y - cy)]
        return name

    # —— 滚动 ——
    def _scroll_step(self, ev: RawEvent) -> None:
        self._flush_input()
        ct = self._resolver.resolve_click(ev.x, ev.y)
        win = ct.target.window
        if win and win.class_name in _SHELL_WINDOW_CLASSES:
            print("  ·· 跳过任务栏/任务切换器滚动")
            return
        self._maybe_window_activate(win, ev.t)

        last = self.steps[-1] if self.steps else None
        if (last and last.action == "scroll" and last.scroll
                and (last.scroll.dy >= 0) == ((ev.dy or 0) >= 0)
                and _same_scroll_point(last.target, ct.target)):
            last.scroll.clicks += 1
            last.scroll.dy += ev.dy or 0
            return
        idx = len(self.steps)
        self.steps.append(Step(
            index=idx, action="scroll", t_offset_ms=self._dt(ev.t),
            scroll=Scroll(dx=ev.dx or 0, dy=ev.dy or 0, clicks=1),
            target=ct.target,
        ))
        print(f"  [{idx}] scroll: dy={ev.dy} @ {ct.label}")

    # —— 按键 ——
    def _key_press(self, ev: RawEvent) -> None:
        name = ev.key or ""
        mod = _modifier_name(name)
        if mod:
            self._pressed_modifiers.add(mod)
            return
        if _should_record_hotkey(self._pressed_modifiers, name):
            self._hotkey_step(ev)
            return
        self._key(ev)

    def _key_release(self, ev: RawEvent) -> None:
        mod = _modifier_name(ev.key or "")
        if mod:
            self._pressed_modifiers.discard(mod)

    def _hotkey_step(self, ev: RawEvent) -> None:
        key = _hotkey_key(ev.key or "")
        if not key or key.startswith("vk"):
            return
        self._flush_input()
        parts = [m for m in _MODIFIER_ORDER if m in self._pressed_modifiers]
        combo = "+".join([*parts, key])
        idx = len(self.steps)
        self.steps.append(Step(index=idx, action="hotkey", t_offset_ms=self._dt(ev.t), value=combo))
        print(f"  [{idx}] hotkey: {combo}")

    def _key(self, ev: RawEvent) -> None:
        name = ev.key or ""
        cls = _classify_key(name)
        if cls == "ignore":
            return
        if cls == "content":
            if not self._input_keys:
                self._input_t = ev.t
                self._begin_input()
            self._input_keys.append(name)
            self._input_snapshot = self._read_focused_text()
        elif cls == "edit":               # 退格：从缓冲删一个
            if self._input_keys:
                self._input_keys.pop()
            self._input_snapshot = self._read_focused_text()
        else:                             # boundary：结清输入，自身单独成 key 步
            self._flush_input()
            idx = len(self.steps)
            self.steps.append(Step(index=idx, action="key", t_offset_ms=self._dt(ev.t), value=name))
            print(f"  [{idx}] key: {name}")

    # —— 窗口激活（变化时插入）——
    def _maybe_window_activate(self, win, t: float) -> None:
        if not win:
            return
        key = (win.process, win.title)
        if key == self._last_window_key:
            return
        self._last_window_key = key       # 始终跟踪，便于返回父窗时正确重激活
        if not win.title:                 # 无标题浮层（下拉/搜索结果）：跟随父窗，不发 activate
            return
        idx = len(self.steps)
        self.steps.append(Step(index=idx, action="window_activate",
                               t_offset_ms=self._dt(t), target=Target(window=win)))
        print(f"  [{idx}] window_activate: {win.title}")

    # —— 输入聚合 ——
    def _begin_input(self) -> None:
        """打字开始瞬间：记录输入所在窗口（回放焦点校验用）+ 焦点控件文本基线。

        窗口优先用**上一次点击的窗口**（用户点了哪个框就往哪打）而非当前前台窗口：
        打字瞬间搜索联想浮层(TfrmSearchResult)可能已抢占前台，而回放键入时它还没
        弹出来，按它校验会把正确聚焦也误拒。
        """
        self._input_baseline = self._read_focused_text()
        self._input_snapshot = None
        win = self._last_click_window
        if win is None:
            fn = getattr(self._resolver, "resolve_foreground", None)
            if fn is not None:
                try:
                    win = fn()
                except Exception:
                    win = None
        self._input_target = Target(window=win) if win else None

    def _read_focused_text(self) -> Optional[str]:
        """WM_GETTEXT 读焦点控件当前文本（读不到返回 None，不抛）。"""
        try:
            return winutil.focused_control_text()
        except Exception:
            return None

    def _flush_input(self) -> None:
        keys, target = self._input_keys, self._input_target
        baseline, snapshot = self._input_baseline, self._input_snapshot
        self._input_keys, self._input_target = [], None
        self._input_baseline = self._input_snapshot = None
        if not keys:
            return
        value, method = None, "keystrokes"
        # 快照可信条件：随打字发生过变化（纹丝不动多半是按钮标题/无关控件），且非占位符。
        # IME 场景（按键流只有拼音）靠它拿到上屏后的最终中文。
        if snapshot and snapshot.strip() and snapshot != baseline \
                and not _looks_like_placeholder(snapshot):
            value, method = snapshot.strip(), "wm_gettext"
        if value is None:
            value = self._reconstruct(keys)
        if not value:
            return
        idx = len(self.steps)
        self.steps.append(Step(index=idx, action="input", t_offset_ms=self._dt(self._input_t or 0.0),
                               value=value, input_method=method, target=target))
        print(f"  [{idx}] input: {value!r}  ({method})")

    @staticmethod
    def _reconstruct(keys: list[str]) -> str:
        out: list[str] = []
        for k in keys:
            if k == "space":
                out.append(" ")
            elif len(k) == 1:
                out.append(k)
            elif k.startswith("vk"):
                try:
                    ch = _VK_CHAR.get(int(k[2:]))
                except ValueError:
                    ch = None
                if ch:
                    out.append(ch)
        return "".join(out)

    # —— 汇总成 Session ——
    def finalize(self) -> Session:
        import getpass
        import platform
        from collections import Counter
        from datetime import datetime

        w, h = winutil.primary_screen_size()

        # DPI：取首个带窗口 DPI 的步骤
        dpi = 96
        for s in self.steps:
            if s.target and s.target.window and s.target.window.dpi:
                dpi = s.target.window.dpi
                break

        # target_app：取出现最多的「非 shell」进程，避免被任务栏 explorer.exe 误判
        proc_count: "Counter[str]" = Counter()
        proc_titles: dict[str, Counter] = {}
        for s in self.steps:
            win = s.target.window if s.target else None
            if win and win.process:
                proc_count[win.process] += 1
                proc_titles.setdefault(win.process, Counter())[win.title or ""] += 1
        ranked = [p for p, _ in proc_count.most_common() if p.lower() not in _SHELL_PROCESSES]
        chosen = ranked[0] if ranked else (proc_count.most_common(1)[0][0] if proc_count else None)
        app: Optional[TargetApp] = None
        if chosen:
            title = proc_titles[chosen].most_common(1)[0][0] or None
            app = TargetApp(process=chosen, main_title_re=title)

        # dpi 现在来自各步窗口的**显示器有效 DPI**（monitor_dpi_for_window）——
        # 标记 dpi_source="monitor"，回放端据此用同口径取当前 DPI（老录制无此标记，
        # 回放退回窗口 DPI 口径，行为不变、不破坏）
        env = Env(os=platform.platform(), screen=[w, h], primary_dpi=dpi,
                  scale=round(dpi / 96, 2), user=getpass.getuser(),
                  dpi_source="monitor")
        return Session(
            session_id=self._session_id,
            created_at=datetime.now().astimezone().isoformat(timespec="seconds"),
            env=env, target_app=app, steps=self.steps,
        )
