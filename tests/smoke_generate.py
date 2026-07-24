"""生成器冒烟测试：emit_raw / emit_runtime 语法可编译 + 关键内容正确 + normalize 过滤。

跑法：python -m tests.smoke_generate
"""
from __future__ import annotations

from pathlib import Path

from rpa.generator.emit_raw import emit_raw
from rpa.generator.emit_runtime import emit_runtime
from rpa.generator.normalize import normalize
from rpa.model import (
    ControlInfo, Locator, Session, Step, Target, TargetApp, WindowRef,
)

# 夹具随测试入库（recordings/ 在 .gitignore 里，放那儿会被清理误删）
EXAMPLE = Path(__file__).resolve().parent / "fixtures" / "recording.json"


def _compile(src: str, tag: str) -> None:
    compile(src, f"<{tag}>", "exec")     # 语法不合法会抛 SyntaxError


def test_example_emit() -> None:
    sess = Session.load(EXAMPLE)

    raw = emit_raw(sess)
    _compile(raw, "raw")
    assert 'title_re' in raw and "行情交易.*" in raw
    assert "child_window(" in raw
    assert "def run_once(stock_code='688697.SH'" in raw, "688697.SH 应提成 stock_code 参数"
    assert "paste_text(stock_code)" in raw, "input 应走剪贴板粘贴式输入"
    assert "send_keys('{ENTER}')" in raw, "enter 应映射成 {ENTER}"
    assert ".select(choice_1)" in raw, "select 值应提成参数"
    assert "run_once(**row)" in raw, "应按参数列表逐组执行"
    assert "DESKTOP.windows(" in raw, "find_window 应处理多窗口歧义"
    assert "set_edit_text('')" in raw, "input 应静默清空（无 {END} 导航副作用）"
    assert "time.sleep(" in raw, "应按录制间隔插入等待"

    rt = emit_runtime(sess)
    _compile(rt, "runtime")
    assert "from rpa.runtime import Bot" in rt
    assert "bot.click(" in rt and "bot.type(" in rt and "bot.key(" in rt
    assert "def run_once(stock_code='688697.SH'" in rt
    assert "for _v in _vals(stock_code):" in rt, "参数化输入应支持列表批量键入"
    assert "bot.type(_v" in rt and "bot.select(choice_1" in rt
    assert "run_once(**row)" in rt
    assert "bot.wait(" in rt, "runtime 也应按录制间隔等待"
    assert "raw=(" in rt, "录制绝对坐标应作为最后锚点传给 runtime"


def test_normalize_filters_other_apps() -> None:
    """只保留目标应用步骤；PyCharm/任务栏噪声被去掉。"""
    def click(proc, title):
        return Step(index=0, action="click",
                    target=Target(window=WindowRef(title=title, process=proc, class_name="X"),
                                  control=ControlInfo(name="x", control_type="Button")))

    sess = Session(
        session_id="t", target_app=TargetApp(process="wmain.exe", main_title_re="Wind.*"),
        steps=[
            Step(index=0, action="window_activate",
                 target=Target(window=WindowRef(title="rpa-py", process="pycharm64.exe", class_name="SunAwtFrame"))),
            click("pycharm64.exe", "rpa-py"),
            Step(index=0, action="window_activate",
                 target=Target(window=WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm"))),
            click("wmain.exe", "Wind金融终端..Alice"),
            Step(index=0, action="key", value="enter"),     # 无窗口，保留
        ],
    )
    kept = normalize(sess)
    procs = [s.target.window.process for s in kept if s.target and s.target.window]
    assert "pycharm64.exe" not in procs, procs
    assert procs.count("wmain.exe") == 2
    assert any(s.action == "key" for s in kept)

    # 生成不报错，且不含 PyCharm 噪声
    raw = emit_raw(sess)
    _compile(raw, "raw2")
    assert "SunAwtFrame" not in raw and "pycharm" not in raw.lower()
    assert "Wind金融终端.*" in raw


def test_criteria_prefers_class_over_autoid() -> None:
    from rpa.generator.util import pywin_criteria

    # 有 name：title 优先
    c1 = pywin_criteria(ControlInfo(name="搜索", control_type="Button", class_name="TBtn"))
    assert "title='搜索'" in c1, c1
    # 无 name：class_name 优先，且不带不稳定的 auto_id
    c2 = pywin_criteria(ControlInfo(control_type="Edit", auto_id="924490", class_name="TRzButtonEdit"))
    assert "class_name='TRzButtonEdit'" in c2 and "auto_id" not in c2, c2


def test_merge_combobox_listitem() -> None:
    """点 ComboBox + 点下拉 ListItem → 合并成一个 select。"""
    combo = Target(window=WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX"),
                   control=ControlInfo(control_type="ComboBox", auto_id="111", class_name="TRzComboBox"))
    item = Target(window=WindowRef(process="wmain.exe", class_name="ComboLBox"),
                  control=ControlInfo(control_type="ListItem", name="2025"))
    sess = Session(
        session_id="c", target_app=TargetApp(process="wmain.exe", main_title_re="参数.*"),
        steps=[
            Step(index=0, action="window_activate",
                 target=Target(window=WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX"))),
            Step(index=1, action="click", target=combo),
            Step(index=2, action="click", target=item),          # 下拉项（ComboLBox 弹窗）
        ],
    )
    steps = normalize(sess)
    actions = [(s.action, s.value) for s in steps]
    assert ("select", "2025") in actions, actions
    assert not any(s.action == "click" and s.target and s.target.control
                   and s.target.control.control_type == "ListItem" for s in steps), "ListItem 点击应被合并掉"

    rt = emit_runtime(sess)
    _compile(rt, "rt_combo")
    assert "bot.select(year" in rt and "year='2025'" in rt   # 2025 → year 参数


def test_merge_combobox_typed() -> None:
    """点 ComboBox + 向它输入值 → 也合并成 select（去掉多余点击）。"""
    combo = Target(window=WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX"),
                   control=ControlInfo(control_type="ComboBox", auto_id="200288", class_name="TRzComboBox"))
    sess = Session(
        session_id="c2", target_app=TargetApp(process="wmain.exe", main_title_re="参数.*"),
        steps=[
            Step(index=0, action="window_activate",
                 target=Target(window=WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX"))),
            Step(index=1, action="click", target=combo),
            Step(index=2, action="input", value="2025", target=combo),
            Step(index=3, action="key", value="enter"),      # 用户确认键入的多余回车
        ],
    )
    steps = normalize(sess)
    assert [s.action for s in steps].count("select") == 1, [s.action for s in steps]
    assert not any(s.action == "input" for s in steps), "combobox input 应被并成 select"
    assert not any(s.action == "key" for s in steps), "select 后多余的 enter 应被吃掉"
    assert not any(s.action == "click" and s.target and s.target.control
                   and s.target.control.control_type == "ComboBox" for s in steps), "多余点击应去掉"
    assert "bot.select(year" in emit_runtime(sess)


def test_transient_window_no_activate() -> None:
    """瞬态无标题浮层(TfrmShader 等)不生成 activate；开头先激活主窗口。"""
    main = WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm")
    popup = WindowRef(process="wmain.exe", class_name="TfrmShader")     # 无标题
    sess = Session(
        session_id="t", target_app=TargetApp(process="wmain.exe", main_title_re="Wind金融终端..Alice"),
        steps=[
            Step(index=0, action="click",
                 target=Target(window=popup, control=ControlInfo(control_type="Pane"))),
            Step(index=1, action="click",
                 target=Target(window=main, control=ControlInfo(name="十大股东", control_type="Document"))),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_transient")
    assert "TfrmShader" not in rt, "瞬态窗口不应生成 activate"
    first_activate = next(l for l in rt.splitlines() if "bot.activate(" in l)
    assert "Wind金融终端" in first_activate, first_activate

    raw = emit_raw(sess)
    _compile(raw, "raw_transient")
    assert "TfrmShader" not in raw


def test_win_class_verification_emitted() -> None:
    """输入落在无标题弹窗(搜索引导)里：runtime 带 win_class=；raw 用 find_ctrl(win_class=)。"""
    main = WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm")
    popup = WindowRef(process="wmain.exe", class_name="TfrmSearchGuide2020")   # 无标题弹窗
    sess = Session(
        session_id="wc", target_app=TargetApp(process="wmain.exe", main_title_re="Wind金融终端.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=main)),
            Step(index=1, action="click",           # 弹窗里的容器点击：带录制绝对坐标
                 target=Target(window=popup,
                               control=ControlInfo(control_type="Pane", class_name="TWnF9TreeGrid"),
                               locators=[Locator(kind="relative_coord", rx=0.43, ry=0.95),
                                         Locator(kind="ocr", text="栏目及内容搜索", match="contains")],
                               raw_coord=[825, 982])),
            Step(index=2, action="input", value="十大股东明细",
                 target=Target(window=popup,
                               control=ControlInfo(control_type="Edit", auto_id="200622",
                                                   class_name="TEdit"))),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_wc")
    assert "win_class='TfrmSearchGuide2020'" in rt, rt
    assert "raw=(825, 982)" in rt, "录制绝对坐标应传给 runtime（浮层不在时 rel 失真）"
    # 带文字锚点的点击 → 可选参数（ocr=参数名 + ocr_rec=录制值）
    assert "ocr=pick_1" in rt and "ocr_rec='栏目及内容搜索'" in rt, rt
    assert "pick_1='栏目及内容搜索'" in rt, "pick 参数应带录制默认值"
    raw = emit_raw(sess)
    _compile(raw, "raw_wc")
    assert "find_ctrl(win, " in raw and "win_class='TfrmSearchGuide2020'" in raw, raw
    assert "pyautogui.click(825, 982)" in raw, "弹窗步骤兜底应用录制绝对坐标"


def test_runtime_kwargs_emits_ocr_anchor() -> None:
    """ocr locator 原样输出（质量由富化端把关；点中的数字选项如 '2024' 也要能出）。"""
    from rpa.generator.util import runtime_kwargs
    t = Target(window=WindowRef(class_name="TfrmX"),
               locators=[Locator(kind="ocr", text="2024", match="contains"),
                         Locator(kind="relative_coord", rx=0.43, ry=0.95)],
               raw_coord=[829, 18])
    s = runtime_kwargs(t)
    assert "ocr='2024'" in s and "raw=(829, 18)" in s and "rel=(0.43, 0.95)" in s, s

    t2 = Target(window=WindowRef(class_name="TfrmX"),
                locators=[Locator(kind="ocr", text="十大股东明细", match="contains")])
    assert "ocr='十大股东明细'" in runtime_kwargs(t2)


def test_runtime_kwargs_emits_win_rect_dpi() -> None:
    """录制窗口矩形+DPI 随步发射：跨 DPI 回放（150% 录 → 100% 放）时运行时据此
    按「窗口内偏移 × DPI 比、锚最近边缘」换算坐标；缺 rect/dpi 的旧数据不输出。"""
    from rpa.generator.util import runtime_kwargs
    t = Target(window=WindowRef(class_name="TfrmX", rect=[0, 0, 1920, 1080], dpi=144),
               locators=[Locator(kind="relative_coord", rx=0.31, ry=0.28)],
               raw_coord=[600, 300])
    s = runtime_kwargs(t)
    assert "win_rect=(0, 0, 1920, 1080)" in s and "win_dpi=144" in s, s

    t2 = Target(window=WindowRef(class_name="TfrmX"),
                locators=[Locator(kind="relative_coord", rx=0.31, ry=0.28)])
    s2 = runtime_kwargs(t2)
    assert "win_rect" not in s2 and "win_dpi" not in s2, s2


def test_runtime_kwargs_ocr_edge_reference() -> None:
    """边缘参照锚点（树形展开器）：输出 ocr_from='left' 供运行时按边缘定位。"""
    from rpa.generator.util import runtime_kwargs
    t = Target(window=WindowRef(class_name="TfrmX"),
               locators=[Locator(kind="ocr", text="财务数据", match="contains",
                                 offset=[-18, 0], offset_from="left")])
    s = runtime_kwargs(t)
    assert "ocr='财务数据'" in s and "ocr_off=(-18, 0)" in s and "ocr_from='left'" in s, s
    # center（缺省）不输出 ocr_from
    t2 = Target(locators=[Locator(kind="ocr", text="确定", match="contains", offset=[5, 0])])
    assert "ocr_from" not in runtime_kwargs(t2)


def test_dropdown_option_param_and_batch_input() -> None:
    """下拉选项点击（任意控件形态，含 ComboLBox 弹窗）→ 走通用 pick 参数化
    （'2024' 语义命名为 year，可选参数不进模板）；参数化输入 + 紧跟回车 → _vals 批量循环。"""
    from rpa.generator.parameterize import params_rows

    main = WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX")
    popup = WindowRef(process="wmain.exe", class_name="ComboLBox")     # 下拉弹窗（无特判）
    sess = Session(
        session_id="dd", target_app=TargetApp(process="wmain.exe", main_title_re="参数.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=main)),
            Step(index=1, action="click",           # 点组合框（开下拉），无文字锚点
                 target=Target(window=main,
                               locators=[Locator(kind="relative_coord", rx=0.5, ry=0.5)],
                               raw_coord=[955, 563])),
            Step(index=2, action="click",           # 点下拉里的选项（富化存了选项文字）
                 target=Target(window=popup,
                               locators=[Locator(kind="ocr", text="2024", match="contains"),
                                         Locator(kind="image", template="tpl_02.png"),
                                         Locator(kind="relative_coord", rx=0.4, ry=0.2)],
                               raw_coord=[939, 603])),
            Step(index=3, action="input", value="688697",
                 target=Target(window=main)),
            Step(index=4, action="key", value="enter"),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_dd")
    line = next(l for l in rt.splitlines() if "ocr_rec='2024'" in l)
    assert "bot.click(ocr=year, ocr_rec='2024'" in line, line        # 2024 → year 可选参数
    assert "win_class='ComboLBox'" in line, line                     # 参照窗口=弹窗（通用机制）
    assert "def run_once(stock_code='688697', year='2024')" in rt, rt
    assert params_rows(sess) == [{"stock_code": "688697"}], "点击参数不进模板"
    # 批量输入：循环键入 + 折叠回车
    assert "for _v in _vals(stock_code):" in rt, rt
    assert "        bot.type(_v" in rt and "        bot.key('enter')" in rt, rt
    assert "def _vals(v):" in rt


def test_click_text_optional_param() -> None:
    """通用选择参数化（不依赖窗口类）：带文字锚点的点击 → 可选参数 pick_N。
    网页/自绘下拉的选项点击（同窗渲染，无 ComboLBox）靠它换值。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="啄木鸟【主站】- Python版权", process="chrome.exe",
                    class_name="Chrome_WidgetWin_1")

    def click_text(i, text, raw):
        return Step(index=i, action="click",
                    target=Target(window=win,
                                  locators=[Locator(kind="ocr", text=text, match="contains"),
                                            Locator(kind="image", template=f"tpl_{i:02d}.png"),
                                            Locator(kind="relative_coord", rx=0.6, ry=0.2)],
                                  raw_coord=list(raw)),
                    anchor_shot=f"ocr_{i:02d}.png", anchor_click=[170, 75])

    sess = Session(
        session_id="web", target_app=TargetApp(process="chrome.exe", main_title_re="啄木鸟.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            click_text(1, "请选择审核状态", (1195, 207)),   # 打开网页下拉
            click_text(2, "不合格", (1175, 260)),           # 点选项（同窗渲染）
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_web")
    assert "def run_once(pick_1='请选择审核状态', pick_2='不合格')" in rt, rt
    assert "bot.click(ocr=pick_2, ocr_rec='不合格'" in rt, rt
    assert "image='tpl_02.png'" in rt, "参数没改时图像兜底应保留"
    assert "anchor='ocr_02.png'" in rt and "anchor_at=(170, 75)" in rt, \
        "锚点图信息应传给运行时（同名文本环境消歧）"
    assert params_rows(sess) is None, "点击类可选参数不进 params 模板"


def test_double_click_emit() -> None:
    """double_click 步骤：runtime 生成 bot.double_click；raw 兜底带 clicks=2。"""
    win = WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm")
    sess = Session(
        session_id="dbl", target_app=TargetApp(process="wmain.exe", main_title_re="Wind.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            Step(index=1, action="double_click",
                 target=Target(window=win,
                               locators=[Locator(kind="ocr", text="十大股东明细", match="contains"),
                                         Locator(kind="relative_coord", rx=0.3, ry=0.4)],
                               raw_coord=[500, 400])),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_dbl")
    assert "bot.double_click(ocr=pick_1, ocr_rec='十大股东明细'" in rt, rt
    raw = emit_raw(sess)
    _compile(raw, "raw_dbl")
    assert "clicks=2" in raw, raw


def test_scroll_emit_coordinates() -> None:
    """scroll 步骤应带录制坐标：不同悬停区域滚轮语义不同。"""
    from rpa.model import Scroll
    win = WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm")
    sess = Session(
        session_id="scr", target_app=TargetApp(process="wmain.exe", main_title_re="Wind.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            Step(index=1, action="scroll", scroll=Scroll(dx=0, dy=-3, clicks=3),
                 target=Target(window=win, raw_coord=[314, 105],
                               locators=[Locator(kind="relative_coord", rx=0.1635, ry=0.1017)])),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_scroll")
    assert "bot.scroll(-3, 314, 105)" in rt, rt
    raw = emit_raw(sess)
    _compile(raw, "raw_scroll")
    assert "pyautogui.moveTo(314, 105)" in raw and "pyautogui.scroll(-300)" in raw, raw


def test_drop_overlay_clicks() -> None:
    """遮罩层(TfrmShader)点击被当噪声丢弃。"""
    from rpa.generator.normalize import normalize
    sess = Session(
        session_id="ov", target_app=TargetApp(process="wmain.exe", main_title_re="Wind.*"),
        steps=[
            Step(index=0, action="click",
                 target=Target(window=WindowRef(class_name="TfrmShader", process="wmain.exe"),
                               control=ControlInfo(control_type="Pane"))),
            Step(index=1, action="click",
                 target=Target(window=WindowRef(title="Wind", class_name="TMasterForm", process="wmain.exe"),
                               control=ControlInfo(name="确定", control_type="Button"))),
        ],
    )
    steps = normalize(sess)
    assert not any(s.target and s.target.window and s.target.window.class_name == "TfrmShader"
                   for s in steps), "遮罩点击应被丢弃"
    assert len(steps) == 1


def test_parameterize() -> None:
    """P7：input/select 值自动识别成参数（JSON 列表），脚本变 run_once + 逐组执行。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX")

    def inp(i, val):
        return Step(index=i, action="input", value=val,
                    target=Target(window=win,
                                  control=ControlInfo(control_type="Edit", class_name="TEdit")))

    sess = Session(
        session_id="p7", target_app=TargetApp(process="wmain.exe", main_title_re="参数.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            inp(1, "688697"),           # → stock_code（语义命名）
            inp(2, "2025"),             # → year
            inp(3, "每股转增股本"),      # → text_1（通用名带序号）
            Step(index=4, action="select", value="年报",
                 target=Target(window=win,
                               control=ControlInfo(control_type="ComboBox",
                                                   class_name="TRzComboBox"))),   # → choice_1
            Step(index=5, action="key", value="enter"),
        ],
    )
    rows = params_rows(sess)
    assert rows == [{"stock_code": "688697", "year": "2025",
                     "text_1": "每股转增股本", "choice_1": "年报"}], rows

    rt = emit_runtime(sess)
    _compile(rt, "rt_p7")
    assert "def run_once(stock_code='688697', year='2025'" in rt, rt
    assert "for _v in _vals(stock_code):" in rt and "bot.type(_v" in rt
    assert "bot.select(choice_1" in rt
    assert "params.json" in rt and "run_once(**row)" in rt

    raw = emit_raw(sess)
    _compile(raw, "raw_p7")
    assert "def run_once(stock_code='688697'" in raw
    assert "paste_text(stock_code)" in raw
    assert "run_once(**row)" in raw


def test_send_keys_literal() -> None:
    from rpa.generator.util import send_hotkey, send_keys_literal
    assert send_keys_literal("a+b(c)") == "a{+}b{(}c{)}"
    assert send_keys_literal("688697.SH") == "688697.SH"
    assert send_keys_literal("x{y}") == "x{{}y{}}"
    assert send_hotkey("ctrl+v") == "^v"
    assert send_hotkey("shift+tab") == "+{TAB}"
    assert send_hotkey("cmd+r") == "{VK_LWIN down}r{VK_LWIN up}"


def test_hotkey_emit() -> None:
    win = WindowRef(title="Wind金融终端..Alice", process="wmain.exe", class_name="TMasterForm")
    sess = Session(
        session_id="hk", target_app=TargetApp(process="wmain.exe", main_title_re="Wind.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            Step(index=1, action="hotkey", value="ctrl+v"),
        ],
    )
    rt = emit_runtime(sess)
    _compile(rt, "rt_hotkey")
    assert "bot.hotkey('ctrl+v')" in rt, rt
    raw = emit_raw(sess)
    _compile(raw, "raw_hotkey")
    assert "send_keys('^v')" in raw, raw


def test_clipboard_history_drops_synthetic_ctrl_v() -> None:
    win = WindowRef(title="新建文本文档.txt - 记事本", process="notepad.exe", class_name="Notepad")
    sess = Session(
        session_id="cliphist", target_app=TargetApp(process="notepad.exe"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            Step(index=1, action="click", target=Target(window=win)),
            Step(index=2, action="hotkey", value="cmd+v"),
            Step(index=3, action="key", value="down"),
            Step(index=4, action="key", value="enter"),
            Step(index=5, action="hotkey", value="ctrl+v"),
            Step(index=6, action="hotkey", value="ctrl+s"),
        ],
    )

    actions = [(s.action, s.value) for s in normalize(sess)]
    assert ("hotkey", "ctrl+v") not in actions, actions
    assert ("hotkey", "cmd+v") in actions and ("key", "enter") in actions

    rt = emit_runtime(sess)
    _compile(rt, "rt_clipboard_history")
    assert "bot.hotkey('cmd+v')" in rt and "bot.key('enter')" in rt, rt
    assert "bot.hotkey('ctrl+v')" not in rt, rt
    assert "bot.hotkey('ctrl+s')" in rt, rt


def test_option_click_parameterization() -> None:
    """选项点击(option_click=True) → 参数进 params 模板 + verify_rel 后验参照；
    非选项(False，开下拉/按钮) → 不生成参数；None(旧录制未重富化) → 旧行为 pick_N。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="参数编辑器 - x", process="wmain.exe", class_name="TfrmX",
                    rect=[0, 0, 1000, 800])

    def clk(i, text, rel, opt):
        t = Target(window=win, locators=[
            Locator(kind="ocr", text=text, match="contains", offset=[0, 0]),
            Locator(kind="relative_coord", rx=rel[0], ry=rel[1], dpi=96),
        ], raw_coord=[int(rel[0] * 1000), int(rel[1] * 800)])
        s = Step(index=i, action="click", target=t)
        s.option_click = opt
        return s

    sess = Session(
        session_id="opt", target_app=TargetApp(process="wmain.exe"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            clk(1, "年报", (0.5, 0.5), False),      # 开下拉的点击：不参数化
            clk(2, "2025", (0.5, 0.6), True),       # 下拉里的选项：year 参数 + 后验
            clk(3, "确定", (0.7, 0.8), None),       # 旧录制：沿用 pick_N 可选参数
        ])
    rows = params_rows(sess)
    assert rows == [{"year": "2025"}], rows          # 选项参数进模板，pick 不进
    rt = emit_runtime(sess)
    _compile(rt, "rt_opt")
    assert "def run_once(year='2025', pick_1='确定'):" in rt, rt
    assert "ocr='年报'" in rt and "ocr_rec='年报'" not in rt, rt   # 非选项：字面量无参数
    assert "verify_rel=(0.5, 0.5)" in rt, rt         # 后验参照 = 上一点击（开下拉那步）


def test_structured_emission() -> None:
    """结构化生成：重复的「搜索框→键入→编辑器→确定」块 → 每种编辑器一个方法
    （种类=行标签集合）+ run_once(entry, codes, indicators) + 业务 params 模板。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="Wind金融终端..X", process="wmain.exe",
                    class_name="TMasterForm", rect=[0, 0, 1000, 800])

    def clk(i, text, rel, opt=False, row_label=None):
        t = Target(window=win, locators=[
            Locator(kind="ocr", text=text, match="contains", offset=[0, 0]),
            Locator(kind="relative_coord", rx=rel[0], ry=rel[1], dpi=96),
        ], raw_coord=[int(rel[0] * 1000), int(rel[1] * 800)])
        s = Step(index=i, action="click", target=t, t_offset_ms=800)
        s.option_click = opt
        s.row_label = row_label
        return s

    def inp(i, val):
        return Step(index=i, action="input", value=val, t_offset_ms=800,
                    target=Target(window=win))

    def key(i):
        return Step(index=i, action="key", value="enter", t_offset_ms=200)

    sess = Session(
        session_id="st", target_app=TargetApp(process="wmain.exe",
                                              main_title_re="Wind金融终端.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            clk(1, "命令行", (0.9, 0.95)), inp(2, "mfde"), key(3),
            clk(4, "输入代码", (0.1, 0.9)),
            inp(5, "027894"), key(6), inp(7, "028271"), key(8),
            # 指标块 1：收费类型（复合组：两个 pick 合并成列表值）
            clk(9, "按拼音查找指标", (0.05, 0.6)), inp(10, "rengou "), key(11), key(12),
            clk(13, "前端", (0.48, 0.51), row_label="收费类型"),
            clk(14, "前端", (0.47, 0.55), opt=True),
            clk(27, "月度", (0.5, 0.51), row_label="月度"),   # 自显示标签→回溯组键
            clk(28, "月度", (0.5, 0.56), opt=True),
            # 确定按钮 OCR 常带快捷键后缀变体（确定(0)/确定（○））——块收尾检测
            # 必须吃下它们；真实事故：精确比较 '确定' 全部漏检 → 确定点击被丢
            clk(15, "确定(0)", (0.6, 0.57)),
            clk(30, "按拼音查找指标", (0.05, 0.6)),           # 确定后的噪声点击（多点了
                                                              # 一次搜索框）→ 应被丢弃
            # 指标块 2：收费类型 + 交易日期
            clk(16, "按拼音查找指标", (0.06, 0.61)), inp(17, "zuigao "), key(18), key(19),
            clk(20, "前端", (0.47, 0.43), row_label="收费类型"),
            clk(21, "后端", (0.47, 0.48), opt=True),
            clk(22, "2026-07-13", (0.45, 0.62), row_label="交易日期"),
            inp(23, "2025-12-31"), key(24),
            clk(25, "确定（○）", (0.61, 0.68)),
            clk(26, "导出数据", (0.19, 0.14)),               # 收尾（块外）
        ])
    rt = emit_runtime(sess)
    _compile(rt, "rt_struct")
    # 通用编辑器：无按种类分发的定制方法，按 params 键序逐行 edit_row + 确定
    assert "def apply_editor(bot, params):" in rt, rt
    assert "bot.edit_row(_k, _v)" in rt, rt
    assert "apply_editor(bot, params)" in rt, rt
    assert "editor_" not in rt and "EDITORS" not in rt, rt
    assert "def run_once(entry='mfde', codes=None, indicators=None):" in rt, rt
    # apply_editor 收尾 = 录制的确定点击（丢确定=回放必挂），且锚点文字归一：
    # '确定(0)'→'确定'，回放按包含匹配吃下 确定(O)/确定（○） 等 OCR 变体
    assert "bot.click(ocr='确定'" in rt and "'导出数据'" in rt, rt
    assert "ocr='确定(0)'" not in rt, rt
    assert "ocr='按拼音查找指标'" in rt, rt   # 收尾后的噪声点击不发射，但手势保留
    assert rt.count("bot.click(ocr='确定'") == 1, rt  # 噪声不成第二个收尾
    # 选中搜索结果的裸回车 → 条件回车（编辑器已弹出就跳过，防误触默认按钮）
    assert "bot.key_unless('enter', seen='参数编辑器')" in rt, rt

    rows = params_rows(sess)
    assert rows[0]["entry"] == "mfde", rows
    assert rows[0]["codes"] == ["027894", "028271"], rows
    # 复合组：块1 两个 pick（'月度' opener 自显示标签→回溯到 收费类型）合并成列表
    assert rows[0]["indicators"][0]["params"] == {"收费类型": ["前端", "月度"]}, rows
    assert rows[0]["indicators"][1]["params"] == \
        {"收费类型": "后端", "交易日期": "2025-12-31"}, rows


def test_structured_noise_tolerant() -> None:
    """录制噪声容错（用户不熟练时的常见毛病都不该整段退回线性）：
    ① 搜索框被连点两下（重新聚焦）→ 中间空块合并，不再 return None；
    ② 点搜索框与键入之间夹了 window_activate → 仍认作搜索框（不漏指标）；
    ③ 某指标没识别出任何参数（编辑器噪声/富化缺失）→ 记为空参数（只添加），
      不拖垮其它已识别指标。只要 ≥2 块、≥1 块有参数，就仍出结构化脚本。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="Wind金融终端..X", process="wmain.exe",
                    class_name="TMasterForm", rect=[0, 0, 1000, 800])

    def clk(i, text, rel, opt=False, row_label=None):
        t = Target(window=win, locators=[
            Locator(kind="ocr", text=text, match="contains", offset=[0, 0]),
            Locator(kind="relative_coord", rx=rel[0], ry=rel[1], dpi=96),
        ], raw_coord=[int(rel[0] * 1000), int(rel[1] * 800)])
        s = Step(index=i, action="click", target=t, t_offset_ms=800)
        s.option_click = opt
        s.row_label = row_label
        return s

    def inp(i, val):
        return Step(index=i, action="input", value=val, t_offset_ms=800,
                    target=Target(window=win))

    def key(i):
        return Step(index=i, action="key", value="enter", t_offset_ms=200)

    def act():
        return Step(index=99, action="window_activate", target=Target(window=win))

    sess = Session(
        session_id="stn", target_app=TargetApp(process="wmain.exe",
                                               main_title_re="Wind金融终端.*"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            clk(1, "命令行", (0.9, 0.95)), inp(2, "ede"), key(3),
            clk(4, "输入代码", (0.1, 0.9)), inp(5, "688697"), key(6),
            # 指标块 1（有参数）：搜索框被连点两下 + 夹 window_activate
            clk(7, "按拼音查找指标", (0.05, 0.6)),               # ① 第一下（重新聚焦，无输入）
            clk(8, "按拼音查找指标", (0.05, 0.6)), act(),         # ② 真正那下 + 夹 activate
            inp(9, "zuigao "), key(10), key(11),
            clk(12, "前端", (0.48, 0.51), row_label="收费类型"),
            clk(13, "后端", (0.47, 0.55), opt=True),
            clk(14, "确定(0)", (0.6, 0.57)),
            # 指标块 2（无参数识别）：搜索→键入→回车→确定，中间没有可参数化交互
            clk(15, "按拼音查找指标", (0.05, 0.6)), inp(16, "shifoufenhong "), key(17), key(18),
            clk(19, "确定(0)", (0.6, 0.57)),
        ])
    rt = emit_runtime(sess)
    _compile(rt, "rt_struct_noise")
    assert "def apply_editor(bot, params):" in rt, "噪声不该让它退回线性"
    assert "def run_once(entry='ede', codes=None, indicators=None):" in rt, rt

    rows = params_rows(sess)
    inds = rows[0]["indicators"]
    assert len(inds) == 2, inds                       # 连点合并后仍是 2 个指标，不是 3
    assert inds[0]["query"] == "zuigao " and \
        inds[0]["params"] == {"收费类型": "后端"}, inds
    assert inds[1]["query"] == "shifoufenhong " and \
        inds[1]["params"] == {}, inds                 # 无参数指标=空参数，不拖垮块1


def test_opener_and_popup_pick_slots() -> None:
    """复合组生成三连修（真实事故 20260715_085830）：
    ① 开下拉的 opener（锚点='2026' 是组合框显示值，恰与单选列左对齐被误判为
      option_click）不当参数值——「下一击在无标题弹层」是 opener 的结构信号；
      否则 '2026' 抢走报告期首值、真正点选的 '2025' 回溯不到标签被静默丢弃；
    ② 弹层内拾取步锚点缺失（高亮行 OCR 读不出）→ 值退富化 row_label 救回
      （'人民币'），不再静默丢弃（铁律：默认回放必须完整复刻录制值）；
    ③ 确定检测三重坑：文字变体归一之外——单位设置组合框**锚到** '确定(0)'
      （offset 大）不算收尾；真确定被 OCR 读成合并行 '确定(O)取消(C)'
      （点击偏左）算收尾，否则 千元+确定 被当尾巴砍掉。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="Wind金融终端..X", process="wmain.exe",
                    class_name="TMasterForm", rect=[0, 0, 1000, 800])
    edt = WindowRef(title="参数编辑器 - X", process="wmain.exe",
                    class_name="TfrmX", rect=[300, 200, 800, 500])
    pop = WindowRef(title=None, process="wmain.exe",              # 无标题弹层
                    class_name="ComboLBox", rect=[400, 350, 600, 500])

    def clk(i, text, rel, w=None, opt=False, row_label=None, off=(0, 0), frm=None,
            option_value=None):
        locs = []
        if text is not None:
            locs.append(Locator(kind="ocr", text=text, match="contains",
                                offset=list(off), offset_from=frm))
        locs.append(Locator(kind="relative_coord", rx=rel[0], ry=rel[1], dpi=96))
        w = w or win
        s = Step(index=i, action="click", t_offset_ms=500, target=Target(
            window=w, locators=locs,
            raw_coord=[int(w.rect[0] + rel[0] * (w.rect[2] - w.rect[0])),
                       int(w.rect[1] + rel[1] * (w.rect[3] - w.rect[1]))]))
        s.option_click = opt
        s.row_label = row_label
        s.option_value = option_value
        return s

    def inp(i, val):
        return Step(index=i, action="input", value=val, t_offset_ms=500,
                    target=Target(window=win))

    sess = Session(
        session_id="op", target_app=TargetApp(process="wmain.exe"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            clk(1, "命令行", (0.9, 0.95)), inp(2, "ede"),
            Step(index=3, action="key", value="enter", t_offset_ms=200),
            # 块1：opener（显示值 '2026' 被误判 option_click）→ 弹层选 '2025' →
            #       类型下拉：被点行悬停高亮读不出、就近锚到邻行 '三季'(dy=10)，
            #       但选值回读 option_value='年报'（真实事故：参数值录反）→ 确定
            clk(4, "按拼音查找指标", (0.05, 0.6)), inp(5, "meigu "),
            Step(index=6, action="key", value="enter", t_offset_ms=200),
            clk(7, "2026", (0.45, 0.6), w=edt, opt=True, row_label="报告期", off=(14, -1)),
            clk(8, "2025", (0.2, 0.15), w=pop, opt=True),
            clk(18, "一季", (0.85, 0.6), w=edt, row_label="报告期", off=(12, -1)),
            clk(19, "三季", (0.3, 0.75), w=pop, opt=True, off=(15, 10),
                option_value="年报"),
            clk(9, "确定(○)", (0.75, 0.9), w=edt, off=(8, 4)),
            # 块2：币种 opener（锚点乱码）→ 弹层拾取**无锚点**（row_label=人民币）
            #       → 单位设置 opener 锚到 '确定(0)'（offset 大）→ 弹层选 '千元'
            #       → 真确定被读成合并行 '确定(O)取消(C)'
            clk(10, "按拼音查找指标", (0.06, 0.61)), inp(11, "xianjin "),
            Step(index=12, action="key", value="enter", t_offset_ms=200),
            clk(13, "影響模摸摸", (0.95, 0.55), w=edt, row_label="币种",
                off=(10, 46), frm="right"),
            clk(14, None, (0.5, 0.2), w=pop, row_label="人民币"),
            clk(15, "确定(0)", (0.6, 0.65), w=edt, row_label="单位设置",
                off=(-47, -42), frm="left"),
            clk(16, "千元", (0.3, 0.25), w=pop, opt=True, row_label="千元",
                off=(48, -3), frm="right"),
            # 可编辑组合框：点显示值聚焦（被误判 option_click）→ 键入拼音换值。
            # 真实事故：聚焦点击被当值型选项，'原始汇率' 和 'renmbi ' 双双流进
            # 上一组——聚焦点击的锚点是显示值不是参数值，它的 row_label 才是组键
            clk(20, "原始汇率", (0.55, 0.72), w=edt, opt=True, row_label="汇率",
                off=(32, 2), frm="right"),
            inp(21, "renmbi "),
            Step(index=22, action="key", value="enter", t_offset_ms=200),
            # 同窗内下拉（新模块：下拉不弹独立窗口）：opener + 带选值回读的拾取
            # ——拾取步锚点缺失、row_label 是被下拉遮住的别组标签，全靠 option_value
            clk(23, "默认基准", (0.5, 0.78), w=edt, row_label="基准", off=(10, -2)),
            clk(24, None, (0.5, 0.85), w=edt, row_label="使用多报告期",
                option_value="沪深300"),
            clk(17, "确定(O)取消(C)", (0.76, 0.9), w=edt, off=(-25, 3)),
        ])
    rt = emit_runtime(sess)
    _compile(rt, "rt_opener")
    rows = params_rows(sess)
    p1 = rows[0]["indicators"][0]["params"]
    p2 = rows[0]["indicators"][1]["params"]
    # opener 的 '2026' 没抢值；邻行坏锚点 '三季'(dy=10) 被选值回读 '年报' 纠正
    assert p1 == {"报告期": ["2025", "年报"]}, rows
    # 锚点缺失救回 + 千元没被砍 + 可编辑组合框的键入归到自己的组（汇率），
    # 聚焦点击的显示值 '原始汇率' 不成参数 + 同窗下拉靠选值回读成参数（基准）
    assert p2 == {"币种": "人民币", "单位设置": "千元", "汇率": "renmbi ",
                  "基准": "沪深300"}, rows
    assert "'2026'" not in rt.split("def apply_editor")[0], rt   # 默认值里没有显示值
    assert "bot.click(ocr='确定'" in rt, rt        # apply_editor 收尾仍在


def test_enter_submitted_dialog_synth_confirm() -> None:
    """录制里对话框用**回车**提交（回车=默认按钮的变体）→ 块内没有确定点击可
    复刻 → apply_editor 曾不发射任何确认、回放参数改完对话框永不提交。修：
    合成语义确定（纯 OCR 找按钮，对话框按钮唯一精确命中豁免环境比对）——
    不合成回车："回车会不会被控件吞掉"是变体轮盘赌。"""
    from rpa.generator.parameterize import params_rows

    win = WindowRef(title="Wind金融终端..X", process="wmain.exe",
                    class_name="TMasterForm", rect=[0, 0, 1000, 800])
    edt = WindowRef(title="参数编辑器 - X", process="wmain.exe",
                    class_name="TfrmX", rect=[300, 200, 800, 500])

    def clk(i, text, rel, w=None, opt=False, row_label=None):
        w = w or win
        s = Step(index=i, action="click", t_offset_ms=500, target=Target(
            window=w, locators=[
                Locator(kind="ocr", text=text, match="contains", offset=[0, 0]),
                Locator(kind="relative_coord", rx=rel[0], ry=rel[1], dpi=96)],
            raw_coord=[int(w.rect[0] + rel[0] * (w.rect[2] - w.rect[0])),
                       int(w.rect[1] + rel[1] * (w.rect[3] - w.rect[1]))]))
        s.option_click = opt
        s.row_label = row_label
        return s

    def inp(i, val):
        return Step(index=i, action="input", value=val, t_offset_ms=500,
                    target=Target(window=win))

    def key(i):
        return Step(index=i, action="key", value="enter", t_offset_ms=200)

    sess = Session(
        session_id="es", target_app=TargetApp(process="wmain.exe"),
        steps=[
            Step(index=0, action="window_activate", target=Target(window=win)),
            clk(1, "命令行", (0.9, 0.95)), inp(2, "ede"), key(3),
            clk(4, "按拼音查找指标", (0.05, 0.6)), inp(5, "meigu "), key(6),
            clk(7, "2025", (0.45, 0.6), w=edt, opt=True, row_label="报告期"),
            key(8),                                   # 回车提交对话框（无确定点击！）
            clk(9, "按拼音查找指标", (0.06, 0.61)), inp(10, "xianjin "), key(11),
            clk(12, "2024", (0.45, 0.6), w=edt, opt=True, row_label="报告期"),
            key(13),                                  # 同样回车提交
        ])
    rt = emit_runtime(sess)
    _compile(rt, "rt_enter_submit")
    assert "def apply_editor(bot, params):" in rt, rt
    assert "bot.click(ocr='确定', win_class='TfrmX')" in rt, rt   # 合成的语义确定
    rows = params_rows(sess)
    assert rows[0]["indicators"][0]["params"] == {"报告期": "2025"}, rows
    assert rows[0]["indicators"][1]["params"] == {"报告期": "2024"}, rows


def main() -> int:
    test_example_emit()
    test_criteria_prefers_class_over_autoid()
    test_merge_combobox_listitem()
    test_merge_combobox_typed()
    test_transient_window_no_activate()
    test_win_class_verification_emitted()
    test_runtime_kwargs_emits_ocr_anchor()
    test_runtime_kwargs_emits_win_rect_dpi()
    test_runtime_kwargs_ocr_edge_reference()
    test_dropdown_option_param_and_batch_input()
    test_click_text_optional_param()
    test_double_click_emit()
    test_scroll_emit_coordinates()
    test_drop_overlay_clicks()
    test_parameterize()
    test_send_keys_literal()
    test_hotkey_emit()
    test_clipboard_history_drops_synthetic_ctrl_v()
    test_option_click_parameterization()
    test_structured_emission()
    test_structured_noise_tolerant()
    test_opener_and_popup_pick_slots()
    test_enter_submitted_dialog_synth_confirm()
    test_normalize_filters_other_apps()
    print("OK  generate: emit_raw/emit_runtime 可编译 + select/enter/input 正确 + "
          "win_class 校验 + P7 参数化 + normalize 过滤跨App")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
