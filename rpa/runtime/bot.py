"""Bot 门面：被生成的 runtime 版 run.py 调用。

定位链（每步锚点由生成器全部传入，运行时逐级尝试）：
  OCR 文本锚点 → 图像模板 → 相对坐标 → 绝对坐标（按分辨率比例缩放）
- OCR/图像在超时内轮询等待（等控件/文字真的渲染出来，而非固定 sleep 后撞墙）；
- 键入前按 win_class 校验键盘焦点，防止文字被键盘精灵等全局输入框截走；
- 分辨率适配：Bot 从 recording_dir/recording.json 读取录制时的屏幕/DPI，
  交给 LocatorEngine 做 raw 坐标缩放与模板尺度提示。
兼容：旧脚本传的 name/auto_id/control_type/class_name 等 UIA 参数一律忽略。
"""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from rpa.config import STOP_HOTKEY
from rpa.runtime.locator_engine import Hit, LocatorEngine

# 严格文字定位失败后的滚动翻找计划（wheel 档数，正=向上）：先向下翻 3 档、回到
# 原位、再向上翻 3 档、回到原位——净位移 0，翻错了界面也不会停在滚乱的位置
_SCROLL_PLAN = (-3, -3, -3, 9, 3, 3, 3, -9)

# 位移继承的生效半径：量出的位移是**局部**的（对话框相对录制位置的平移），
# 只对测量点邻域内的步骤有效——真实事故：确定量出的对话框位移 +96 被 900px
# 外的主窗搜索框 rel 兜底继承，点到下方的私募基金面板
_DRIFT_RADIUS = 400


def _load_rec_env(recording_dir) -> tuple:
    """recording.json → (screen [w,h], primary_dpi, dpi_source)。读不到返回全 None。"""
    if not recording_dir:
        return None, None, None
    try:
        import json
        from pathlib import Path
        data = json.loads((Path(recording_dir) / "recording.json").read_text(encoding="utf-8"))
        env = data.get("env") or {}
        return env.get("screen"), env.get("primary_dpi"), env.get("dpi_source")
    except Exception:
        return None, None, None


class Bot:
    def __init__(self, process: Optional[str] = None, recording_dir: Optional[str] = None,
                 driver=None, timeout: float = 8.0, interval: float = 0.4,
                 stop_hotkey: Optional[str] = "__default__",
                 show_clicks: Optional[bool] = None):
        own_driver = driver is None
        if driver is None:
            from rpa.runtime.driver import Win32Driver
            driver = Win32Driver()
        self._driver = driver
        self._stop_event = threading.Event()
        if stop_hotkey == "__default__":
            stop_hotkey = STOP_HOTKEY if own_driver else None
        self._hotkey_handle = self._install_stop_hotkey(stop_hotkey)
        if recording_dir:
            from pathlib import Path
            if not Path(recording_dir).is_dir():
                print(f"  ! 录制目录不存在：{recording_dir} —— 图像模板/分辨率适配不可用"
                      f"（请重新 generate，或从仓库根目录运行）")
        rec_screen, rec_dpi, dpi_source = _load_rec_env(recording_dir)
        self._engine = LocatorEngine(driver, recording_dir,
                                     rec_screen=rec_screen, rec_dpi=rec_dpi,
                                     dpi_source=dpi_source)
        self._process = process
        self._recording_dir = recording_dir
        self._timeout = timeout
        self._interval = interval
        self._win = None
        self._step_no = 0                        # 动作步计数（不含 wait/activate），日志用
        self._last_drift = None                  # 最近一次 OCR/图像命中相对录制期望的偏差
        # 点击可视化：默认按 config.SHOW_CLICKS（env RPA_SHOW_CLICKS 可关），参数可覆盖
        if show_clicks is None:
            from rpa.config import SHOW_CLICKS
            show_clicks = SHOW_CLICKS
        self._show_clicks = bool(show_clicks)
        self._control_file = _control_file_from_env()

    def _install_stop_hotkey(self, hotkey: Optional[str]):
        if not hotkey:
            return None
        try:
            import keyboard
            return keyboard.add_hotkey(hotkey, self.stop)
        except Exception as e:
            print(f"  ! 回放停止热键 {hotkey!r} 注册失败：{e!r}；可用 Ctrl+C 停止")
            return None

    def stop(self) -> None:
        """请求停止回放。由 Ctrl+Alt+K 热键或外部代码调用。"""
        self._stop_event.set()

    def _check_stop(self) -> None:
        self._check_control()
        if self._stop_event.is_set():
            raise KeyboardInterrupt(f"回放已由 {STOP_HOTKEY} 停止")

    def _check_control(self) -> None:
        ctl = self._read_control()
        if ctl.get("stop"):
            self._stop_event.set()
            return
        if not ctl.get("paused"):
            return
        print("  · 回放已暂停，等待恢复…")
        while True:
            if self._stop_event.is_set():
                return
            ctl = self._read_control()
            if ctl.get("stop"):
                self._stop_event.set()
                return
            if not ctl.get("paused"):
                print("  · 回放继续")
                return
            time.sleep(0.2)

    def _read_control(self) -> dict:
        if not self._control_file:
            return {}
        try:
            import json
            return json.loads(self._control_file.read_text(encoding="utf-8"))
        except Exception:
            return {}

    # —— 轮询等待 ——
    def _wait(self, fn: Callable, desc: str, timeout: Optional[float] = None):
        deadline = time.monotonic() + (timeout if timeout is not None else self._timeout)
        while time.monotonic() < deadline:
            self._check_stop()
            r = fn()
            if r is not None:
                return r
            time.sleep(self._interval)
        self._check_stop()
        return None

    # —— 窗口 ——
    def activate(self, title_re: Optional[str] = None, class_name: Optional[str] = None):
        self._check_stop()
        win = self._wait(lambda: self._driver.try_window(title_re, class_name, self._process),
                         f"窗口 title_re={title_re!r} class_name={class_name!r}")
        if win is None:
            # 非致命：找不到就警告并沿用当前窗口（多为瞬态浮层或上游未就绪），不整段崩
            print(f"  ! 未找到窗口(title_re={title_re!r} class_name={class_name!r})，沿用当前窗口继续")
            return self
        print(f"■ 激活窗口 title_re={title_re!r} class_name={class_name!r}")
        self._driver.set_focus(win)
        self._win = win
        self._last_drift = None                  # 换窗口场景，旧偏差不再适用
        return self

    def _note_drift(self, kw: dict, hit: Hit) -> None:
        """记录「实际命中 − 录制期望」的偏差：对话框高度变化/整体位移时，
        有锚点的步骤量出位移量，紧随的无锚点步骤（⊗清空钮等坐标兜底）继承它。

        只从**带录制坐标(raw)的步骤**测量——edit_row/select 内部合成的 kw 用的
        是实时算出的 rel（"显示值下方 40px"这类猜测），拿它量出的是"猜得准不准"，
        不是界面位移（真实假位移：下拉项命中记下 +43 泄漏给后续步骤）。"""
        if hit.strategy not in ("ocr", "image"):
            return
        if not kw.get("raw"):
            return
        d = kw.pop("_drift", None)               # 期望位置要按**无偏差**口径算
        try:
            exp = self._engine.expected_point(self._win, kw)
        finally:
            if d is not None:
                kw["_drift"] = d
        if not exp:
            return
        dx, dy = int(hit.point[0] - exp[0]), int(hit.point[1] - exp[1])
        if abs(dx) > 300 or abs(dy) > 300:
            return                               # 离谱偏差不继承（另有蹊跷）
        self._last_drift = (dx, dy, int(hit.point[0]), int(hit.point[1]))
        if abs(dx) > 10 or abs(dy) > 10:
            print(f"  · 界面相对录制位移 ({dx:+d},{dy:+d})，测量点邻域内的"
                  f"无锚点步骤将继承此偏差")

    def _drift_for(self, kw: dict):
        """本步可继承的位移 (dx, dy)，不适用返回 None：
        - 只给带录制坐标(raw)的步骤——内部合成的 kw（edit_row 的严格找字等）
          rel 本就是实时准确的，叠位移反而推偏消歧/滚动中心；
        - 裸期望点须在测量点 _DRIFT_RADIUS 邻域内——对话框位移只在对话框附近有效。"""
        if not self._last_drift or not kw.get("raw"):
            return None
        dx, dy, ax, ay = self._last_drift
        try:
            base = self._engine.expected_point(self._win, kw)
        except Exception:
            return None
        if base is None:
            return None
        import math
        if math.hypot(base[0] - ax, base[1] - ay) > _DRIFT_RADIUS:
            return None
        return (dx, dy)

    def _begin_step(self, action: str, detail: str = "", kw: Optional[dict] = None) -> None:
        """每个动作步的日志头：步号 + 动作 + 目标锚点摘要。"""
        self._step_no += 1
        tgt = _brief(kw) if kw else ""
        line = f"▶ 第{self._step_no}步 {action}"
        if detail:
            line += f" {detail}"
        if tgt:
            line += f"  ({tgt})"
        print(line)

    # —— 定位：OCR/图像 轮询就绪 → 相对坐标 → 绝对坐标（缩放）——
    def _resolve(self, kw: dict) -> Hit:
        self._check_stop()
        if self._win is None:
            raise RuntimeError("尚未 activate 任何窗口")
        has_ocr, has_img = bool(kw.get("ocr")), bool(kw.get("image"))
        if "_drift" not in kw:
            d = self._drift_for(kw)              # 期望位置/坐标兜底继承已量出的位移
            if d:                                # （仅带录制坐标且在测量点邻域的步骤）
                kw["_drift"] = d
        if has_ocr or has_img:
            # 截图定位前光标停靠：上一步点击残留的悬浮提示/hover 高亮可能遮住
            # 本步目标文字（OCR 漏找/tooltip 复读目标文字导致错找）
            if self._engine.park_cursor(self._win, kw):
                time.sleep(0.15)                 # 等 tooltip 消失/高亮重绘
            deadline = time.monotonic() + self._timeout
            attempt = 0
            while True:
                self._check_stop()
                attempt += 1
                # 未命中原因只在首轮和最后一轮打印：中间轮询静默，日志不刷屏
                explain = attempt == 1 or (time.monotonic() + self._interval >= deadline)
                hit = self._engine.resolve_ocr(self._win, kw, explain=explain)
                if hit is None:
                    hit = self._engine.resolve_image(self._win, kw, explain=explain)
                if hit is not None:
                    self._note_drift(kw, hit)
                    return hit
                if time.monotonic() >= deadline:
                    break
                if attempt == 1:
                    print(f"  · 首轮未命中，轮询等待目标渲染…（超时 {self._timeout:g}s，"
                          f"中间轮次静默）")
                time.sleep(self._interval)
        self._check_stop()
        hit = self._engine.resolve_coord(self._win, kw)
        if hit is not None:
            tried = [n for n, ok in (("OCR", has_ocr), ("图像", has_img)) if ok]
            absent = [n for n, ok in (("OCR", has_ocr), ("图像", has_img)) if not ok]
            note = f"（无{'/'.join(absent)}锚点未尝试）" if absent else ""
            how = "绝对坐标(按分辨率缩放)" if hit.strategy == "raw" else "相对坐标"
            head = f"{'/'.join(tried)} 未命中 → " if tried else ""
            print(f"  ✓ {head}{how}兜底{note} → 点击点 {hit.point}")
            return hit
        raise RuntimeError(f"无法定位：{_brief(kw) or kw}")

    def _resolve_choice(self, kw: dict) -> Hit:
        """点击类动作的定位。ocr_rec=录制时的目标文字（可选参数机制）：

        - 参数没改（ocr == ocr_rec）→ 与普通点击完全一致，全部兜底可用；
        - 参数改成了别的文字 → 用户要点**另一个**目标（换下拉选项/勾别的行）：
          录制值的模板图会把点击劫持回旧值 → 弃用图像锚点，走严格文字定位
          （含滚动翻找），找不到报错——绝不坐标兜底点回旧位置。ocr_off/ocr_from
          （点击点相对文字的几何关系，如"文字左边的勾选框"）对新文字同样适用，保留。
        """
        rec = kw.pop("ocr_rec", None)
        if rec is None or not kw.get("ocr") or str(kw.get("ocr")) == rec:
            return self._resolve(kw)
        print(f"  · 参数覆盖：录制值 {rec!r} → {kw.get('ocr')!r}，弃用录制模板图，"
              f"严格按新文字定位（找不到即报错，不坐标兜底）")
        kw.pop("image", None)
        kw.pop("img_off", None)
        return self._resolve_text_strict(kw)

    def _resolve_text_strict(self, kw: dict) -> Hit:
        """严格按文字定位（select / 参数覆盖后的点击）：短轮询等文字渲染出来 →
        没有则在期望位置**滚动翻找**（选项不在下拉可视区时）→ 仍没有报错。
        绝不图像/坐标兜底——误选录制时的旧值比失败更糟。"""
        text = kw.get("ocr")
        if "_drift" not in kw:
            d = self._drift_for(kw)
            if d:
                kw["_drift"] = d
        if self._engine.park_cursor(self._win, kw):
            time.sleep(0.15)
        deadline = time.monotonic() + min(self._timeout, 3.0)
        attempt = 0
        while True:
            self._check_stop()
            attempt += 1
            hit = self._engine.resolve_ocr(self._win, kw, explain=(attempt == 1))
            if hit is not None:
                self._note_drift(kw, hit)
                return hit
            if time.monotonic() >= deadline:
                break
            time.sleep(self._interval)
        expected = self._engine.expected_point(self._win, kw)
        if expected is not None:
            print(f"  · 可视区未见 {text!r} → 在 {expected} 滚动翻找"
                  f"（先下后上共 {len(_SCROLL_PLAN)} 轮，净位移 0）")
            for i, ticks in enumerate(_SCROLL_PLAN, 1):
                self._check_stop()
                self._driver.scroll(ticks, *expected)
                time.sleep(min(0.35, 3 * self._interval))
                hit = self._engine.resolve_ocr(self._win, kw,
                                               explain=(i == len(_SCROLL_PLAN)))
                if hit is not None:
                    print(f"  ✓ 滚动第 {i} 轮后命中 {text!r}")
                    self._note_drift(kw, hit)
                    return hit
        raise RuntimeError(
            f"目标文字 {text!r} 未能按文字定位（含滚动翻找）；"
            f"拒绝坐标兜底，避免点回录制时的旧目标")

    def _verify_selection(self, text: str, verify_rel, kw: dict) -> None:
        """选择后验：点完选项后，所选值应出现在「打开下拉那一步」的位置附近
        （组合框显示值已刷新）。第一次不符 → 重新按文字定位再点一次；仍不符 →
        报错（没点中/被悬浮层挡住/选项未生效，带错跑完比失败更糟）。
        截图/OCR 拿不到时跳过——无法验证 ≠ 验证失败。"""
        for round_no in (1, 2):
            time.sleep(0.6)                       # 等下拉收起、显示值刷新
            if self._engine.park_cursor(self._win, kw):
                time.sleep(0.15)
            shown = self._engine.text_shown_near(self._win, kw, text, verify_rel)
            if shown is None:
                print(f"  · 后验跳过：截图/OCR 不可用，无法验证 {text!r}（无法验证≠失败）")
                return
            if shown:
                print(f"  ✓ 后验通过：{text!r} 已出现在选择框位置")
                return
            if round_no == 1:
                print(f"  ! 后验未通过：{text!r} 未出现在选择框位置附近 → 重新定位再点一次")
                hit = self._resolve_text_strict(kw)
                self._do_click(hit.point)
        raise RuntimeError(
            f"选择后验失败：点击后 {text!r} 未出现在选择框位置（verify_rel={verify_rel}）"
            f"——可能没点中、被悬浮层遮挡或选项未生效")

    def _do_click(self, point, button: str = "left", clicks: int = 1) -> None:
        """统一点击出口：先闪烁点击点标记（可视化核对点位，可关），再执行点击。

        flash 只画标记、**不移动光标**——避免悬浮遮挡目标靠的是 park_cursor
        （截图前把光标移到远角），与本方法无关。闪烁这 ~0.35s 里光标仍停在
        park 到的远角，目标上无悬浮，随后点击是干净的。"""
        if self._show_clicks:
            flash = getattr(self._driver, "flash_point", None)  # 假驱动无此方法则跳过
            if flash is not None:
                try:
                    flash(*point)
                except Exception:
                    pass
        self._driver.click_point(self._win, *point, button=button, clicks=clicks)

    # —— 动作 ——
    def click(self, **kw):
        self._check_stop()
        self._begin_step("click", kw=kw)
        verify_rel = kw.pop("verify_rel", None)
        text, rec = kw.get("ocr"), kw.get("ocr_rec")
        hit = self._resolve_choice(kw)
        self._do_click(hit.point)
        # 选项点击且参数被改：回读「打开下拉那一步」位置附近是否出现新值
        if verify_rel and rec is not None and text and str(text) != rec:
            self._verify_selection(str(text), verify_rel, kw)
        from rpa.util.ocrutil import dialog_button_text
        if text and dialog_button_text(str(text)):
            # 确定/取消把对话框关掉了：命中该按钮时量出的位移是**对话框相对
            # 录制位置**的位移，对话框没了它就失效——继续继承会污染主窗口的
            # 后续步骤（真实事故：+96 位移让搜索框兜底点到下方的私募基金）
            self._last_drift = None
        return self

    def double_click(self, **kw):
        self._check_stop()
        self._begin_step("double_click", kw=kw)
        kw.pop("verify_rel", None)
        hit = self._resolve_choice(kw)
        self._do_click(hit.point, clicks=2)
        return self

    def right_click(self, **kw):
        self._check_stop()
        self._begin_step("right_click", kw=kw)
        kw.pop("verify_rel", None)
        hit = self._resolve_choice(kw)
        self._do_click(hit.point, button="right")
        return self

    def type(self, text, mode: str = "paste", **kw):
        self._check_stop()
        self._begin_step("type", detail=repr(text), kw=kw)
        has_anchor = any(kw.get(k) for k in ("ocr", "image", "rel", "raw"))
        if not has_anchor:
            # 无定位锚点：上一步点击已把焦点放进输入框 → 校验焦点后直接键入（不再点击移焦）
            self._verify_focus_for_type(kw)
            self._type_focused_text(text, mode)
            return self
        hit = self._resolve(kw)
        self._do_click(hit.point)
        self._verify_focus_for_type(kw)          # 盲点后必须验焦点，防止文字被键盘精灵截走
        self._type_focused_text(text, mode)
        return self

    def _type_focused_text(self, text, mode: str) -> None:
        mode = (mode or "paste").lower()
        if mode in ("paste", "clipboard"):
            paste = getattr(self._driver, "paste_text", None)
            if paste is not None:
                paste(text)
                return
            self._driver.type_focused(text)
            return
        if mode in ("keys", "keyboard", "send_keys"):
            self._driver.type_focused(text)
            return
        raise ValueError(f"unsupported input mode: {mode!r}")

    def _verify_focus_for_type(self, kw: dict) -> None:
        """键入前的焦点校验：焦点窗口类链里必须含录制窗口类，否则拒绝键入。
        （拿不到焦点信息时不阻拦——无法验证 ≠ 验证失败。）"""
        wcls = kw.get("win_class")
        if not wcls:
            return
        time.sleep(0.2)                           # 等点击后的焦点稳定
        try:
            chain = self._driver.focused_window_classes()
        except Exception:
            return
        if not chain:
            return
        from rpa.runtime.driver import _same_win_class
        if any(_same_win_class(c, wcls) for c in chain):
            return
        raise RuntimeError(
            f"焦点校验失败：键盘焦点在 {chain[:3]}，"
            f"不在录制窗口 {wcls!r} 里；拒绝键入，避免文字被别的输入框(如键盘精灵)截走")

    def select(self, item, **kw):
        """下拉选择：用**选项文字**（通常是参数值）在下拉弹窗里 OCR 定位并点击。

        上一步 click 已把下拉点开。严格模式：文字找不到 → 在期望位置滚动翻找
        （选项不在可视区）→ 仍找不到报错，绝不坐标兜底——误选录制时的旧值
        （如报告期选错）比失败更糟。rel/raw 仍传入，用于同名选项消歧与距离校验。
        verify_rel（组合框位置）给了就做后验：点完回读该位置附近是否出现所选值。
        """
        self._check_stop()
        self._begin_step("select", detail=repr(item), kw=kw)
        kw = dict(kw)
        verify_rel = kw.pop("verify_rel", None)
        kw["ocr"] = str(item)                # 参数值文本驱动定位（换值也能选对）
        for k in ("ocr_off", "ocr_from", "image", "img_off"):
            kw.pop(k, None)                  # 录制值的偏移/截图对新值无意义且会劫持
        hit = self._resolve_text_strict(kw)
        self._do_click(hit.point)
        if verify_rel:
            self._verify_selection(str(item), verify_rel, kw)
        return self

    # —— 参数编辑器（形态适配在 rpa.adapters.param_editor，Bot 只留调用契约）——
    def edit_row(self, label, value, **kw):
        """按「行标签」实时定位参数编辑器的一行，把它设置成 value。

        「参数编辑器」弹窗的全部布局知识（对话框圈定/组标签几何/单选切段/
        组合框形态匹配）在 rpa.adapters.param_editor —— 这是特定界面形态的
        适配层，与 Bot 的通用动作原语分离；生成脚本仍调 bot.edit_row（契约不变）。
        """
        self._check_stop()
        self._begin_step("edit_row", detail=f"{label}={value!r}")
        from rpa.adapters import param_editor
        param_editor.edit_row(self, label, value, **kw)
        return self

    def _snapshot_items(self):
        """整窗 OCR 快照 →  (items, origin)。edit_row 的复查用。"""
        return self._engine.ocr_window_items(self._win)

    def key(self, name):
        self._check_stop()
        self._begin_step("key", detail=repr(name))
        self._driver.send_key(name)
        return self

    def key_unless(self, name, seen):
        """按键，除非画面上已出现指定文字。

        场景：搜索结果的确认回车——有的指标**第一个回车就已添加并弹出参数编辑器**，
        再回车会把编辑器直接关掉（回车=默认按钮 确定）。按之前先看一眼。"""
        self._check_stop()
        self._begin_step("key_unless", detail=f"{name!r}（若未见 {seen!r}）")
        from rpa.util.ocrutil import normalize_text
        try:
            items, _org = self._engine.ocr_window_items(self._win)
            if any(seen in normalize_text(i.text) for i in items):
                print(f"  · 已见 {seen!r} → 跳过按键 {name!r}（避免误触弹窗默认按钮）")
                return self
        except Exception:
            pass                                  # 看不了就按（保持旧行为）
        self._driver.send_key(name)
        return self

    def hotkey(self, combo):
        self._check_stop()
        self._begin_step("hotkey", detail=repr(combo))
        self._driver.send_hotkey(combo)
        return self

    def scroll(self, n, x=None, y=None):
        self._check_stop()
        self._begin_step("scroll", detail=str(n))
        if x is not None and y is not None:
            # 滚动锚点也是录制坐标：不换算的话，换分辨率/跨 DPI 回放时可能
            # 悬在别的面板（甚至窗口外）上滚——跨 DPI 按屏幕边缘锚定缩放，
            # 否则按分辨率比例（与 raw 点击兜底同一口径）
            p = (self._engine._xdpi_raw(self._win, {"raw": (x, y)})
                 if self._win is not None else None)
            if p is None:
                rx, ry = self._engine.res_ratio()
                p = (int(x * rx), int(y * ry))
            if p != (x, y):
                print(f"  · 滚动锚点 ({x},{y}) → {p}（分辨率/DPI 换算）")
            x, y = p
        self._driver.scroll(n, x, y)
        return self

    def wait(self, ms):
        print(f"  · 等待 {ms}ms")
        deadline = time.monotonic() + ms / 1000.0
        while time.monotonic() < deadline:
            self._check_stop()
            time.sleep(min(self._interval, max(0.01, deadline - time.monotonic())))
        self._check_stop()
        return self


def _brief(kw: dict) -> str:
    keys = ("ocr", "image", "win_class", "rel", "raw")
    return ", ".join(f"{k}={kw[k]!r}" for k in keys if kw.get(k))


def _control_file_from_env():
    import os
    from pathlib import Path
    path = os.environ.get("RPA_CONTROL_FILE")
    return Path(path) if path else None
