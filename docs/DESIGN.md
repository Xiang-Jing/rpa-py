# 设计方案：Python Windows 桌面端「录制 + 回放」自动化工具

> 本文是经评审确认的设计文档（本轮交付：完整设计 + MVP 路线图，暂不落地代码）。
> 同步副本，权威源为评审计划文件。

## Context（为什么做、解决什么问题）

目标是构建一个 Windows 桌面端 RPA 工具：命令行启动后录制用户在桌面客户端上的鼠标/键盘/窗口操作，按 `Ctrl+Alt+K` 结束，自动产出**可读、可维护、可参数化**的 Python 回放脚本。

核心痛点：类似 Pulover's Macro Creator 生成的 AutoHotkey **纯坐标脚本不稳定**——坐标只承载「位置」不承载「语义」，窗口移动、分辨率/DPI 变化、布局变动、弹窗遮挡都会让回放失效。因此本工具的关键价值在于：**录制时尽量抓取控件语义（窗口/控件名/类型/AutomationId/ClassName/路径），回放时优先用控件驱动，失败再逐级降级到图像匹配、OCR 文本锚点、相对坐标**。

现状：仓库为空白工程（venv 仅 `pip`），唯一资产是 `ocr-provider.py`——一个跑在 `127.0.0.1:9999/ocr` 的 FastAPI/MCP 服务，输入**图片路径**、输出文本块（四点四边形坐标 `P0..P3` + 置信度）。这是降级定位的现成能力，设计中作为一等公民。

**本轮交付**：完整设计文档 + 分阶段 MVP 路线图（不落地代码）。已确认三项关键取向：① 目标应用「混合/不确定」→ 采用**自适应**定位；② 脚本风格「两种都生成」→ 运行时库版 + 原生版双 emitter；③ 本轮只出设计 + 路线图。

---

## 1. 推荐技术架构

事件驱动、分层解耦。录制内核与 UI 解耦（前期 CLI，后期 PySide6 悬浮窗只发 start/stop 信号）。`recording.json` 是唯一事实源，脚本是它的可读导出物；回放既可直接解释 JSON，也可运行生成的脚本（脚本调用同一套 `runtime`）。

```
┌──────────────────────────────────────────────────────────────────┐
│ UI 层    CLI(前期)  /  PySide6 悬浮窗 + 托盘(后期)                    │
├──────────────────────────────────────────────────────────────────┤
│ 录制层 Recorder                                                     │
│  pynput 事件监听 ─┐                                                  │
│  keyboard 全局热键 ├─→ 事件队列 ─→ Worker(后台线程)                   │
│  win32 前台窗口Hook┘        │  ├ uiautomation 控件解析(ElementFromPoint)│
│                            │  ├ 截图(mss/PrintWindow, 排除自身)        │
│                            │  └ 键盘聚合→input / IME→UIA value         │
│                            └─→ Step 组装 ─→ recording.json + 截图     │
├──────────────────────────────────────────────────────────────────┤
│ 模型层 Model (pydantic)  Session / Step / Target / Locator[] / Wait  │
├──────────────────────────────────────────────────────────────────┤
│ 生成层 Generator  Normalize → Parameterize → Emit                   │
│   ├ emit_runtime  (运行时库风格, 简洁)                                │
│   └ emit_raw      (pywinauto/pyautogui 原生, 直白)   [Jinja2]        │
├──────────────────────────────────────────────────────────────────┤
│ 回放运行时 runtime (被生成脚本调用, 也可直接跑 JSON)                   │
│   LocatorEngine 多级定位 + 自适应排序                                 │
│     UIA控件 → 窗口标题+控件文本 → 图像模板 → OCR文本锚点 → 相对坐标      │
│   ActionExecutor(click/type/select/scroll/wait) · WindowManager      │
│   ImageMatcher(OpenCV) · OcrAnchor(→127.0.0.1:9999/ocr)              │
└──────────────────────────────────────────────────────────────────┘
```

**关键设计原则**：钩子回调里只做「入队 + 时间戳」，绝不阻塞（控件解析/截图都很慢，阻塞 OS 钩子会导致鼠标卡顿甚至钩子被系统摘除）；解析在 Worker 线程做。全程 **DPI-aware**（启动即 `SetProcessDpiAwareness(PER_MONITOR_AWARE)`），坐标统一用物理像素并记录每窗 DPI。

### 建议工程结构（待创建）
```
rpa/
  cli.py                 # 入口: record / generate / play
  config.py
  model/schema.py        # pydantic: Session/Step/Target/Locator/Wait
  recorder/
    listener.py          # pynput 事件→队列
    hotkey.py            # Ctrl+Alt+K
    foreground.py        # win32 SetWinEventHook 窗口切换
    resolver.py          # uiautomation ControlFromPoint→控件属性+定位候选
    capture.py           # 截图(全图+局部), 排除悬浮窗自身
    aggregator.py        # 键盘合并成 input; IME→UIA ValuePattern
    session.py           # 组装 Step, 落 recording.json
  generator/
    normalize.py  parameterize.py  emit_runtime.py  emit_raw.py
    templates/
  runtime/
    bot.py  locator_engine.py  actions.py
    image_match.py  ocr_anchor.py  window.py
  ui/overlay.py          # 后期 PySide6
recordings/   generated/   requirements.txt
ocr-provider.py          # 已有
```

---

## 2. 推荐 Python 库组合（逐库结论）

| 能力层 | 选用 | 结论与理由 / 备选 |
|---|---|---|
| 鼠标/键盘全局监听 | **pynput** | 录制主力，稳定、可拿全局事件并区分按键/坐标。备选 `mouse`+`keyboard`（更贴 Windows、需管理员）。|
| 全局热键 `Ctrl+Alt+K` | **keyboard**（或 pynput.GlobalHotKeys） | `keyboard.add_hotkey` 简单可靠。与 pynput 二选一做热键，避免双重底层钩子打架。|
| 前台窗口/焦点切换 | **pywin32** `SetWinEventHook(EVENT_SYSTEM_FOREGROUND)` | 实时捕捉窗口切换，优于轮询 `GetForegroundWindow`。|
| 点击点控件识别 | **uiautomation** `ControlFromPoint` | 录制期「按坐标取控件」最佳：Name/ControlType/AutomationId/ClassName/RuntimeId + 祖先链路径一把拿到，速度快。备选 pywinauto `from_point`（偏重）。|
| 控件驱动回放 | **pywinauto**（`backend="uia"`） | 回放主力：`click_input/type_keys/select/expand/wait` 动作丰富，`child_window(auto_id=,control_type=,title=)` 查找表达力强。|
| 坐标兜底/滚动/字符输入 | **pyautogui** | 仅兜底层：坐标点击、滚轮、整屏截图。不作主定位。|
| 截图 | **mss**（快） + **pywin32 PrintWindow**（抓被遮挡窗口） | 局部控件截图给图像匹配；PrintWindow 可抓后台/被遮挡窗口。|
| 图像模板匹配 | **OpenCV** `matchTemplate` | 多尺度+灰度+掩码兜底；不用 pyautogui.locate（精度/速度不足）。|
| OCR 文本锚点 | **你的 OCR 服务** 127.0.0.1:9999/ocr | 已有，输入图片路径→文本+四点坐标。自绘控件的关键兜底。|
| 系统级(句柄/DPI/坐标换算/COM) | **pywin32 / comtypes** | uiautomation/pywinauto 已封装，特殊属性时直用。|
| 桌面 UI（后期） | **PySide6** | 无边框置顶悬浮窗、托盘、信号槽线程模型；LGPL 友好。备选 customtkinter（更轻）。|
| 数据模型 | **pydantic v2** | 与 ocr-provider 一致，校验+序列化。|
| 脚本模板 | **Jinja2** | 生成可读 `.py`。|
| 数据驱动 | **openpyxl/csv** | 批量参数（多个股票代码）来源。|

`requirements.txt`：`pynput keyboard pywinauto uiautomation pyautogui opencv-python mss pywin32 comtypes pydantic jinja2 httpx pillow openpyxl`（后期加 `PySide6`）。

---

## 3. 录制模块设计

**线程模型**：pynput 监听线程 + win32 窗口钩子 → 统一事件队列 → 单一 Worker 线程消费（COM 在 Worker 线程 STA 初始化，uiautomation 调用都在这里）。`keyboard` 热键独立监听 `Ctrl+Alt+K` 触发停止。

**事件 → Step 流水**：
1. **鼠标按下**：记录屏幕坐标、时间戳、按钮 → 入队。Worker 取出后 `ControlFromPoint(x,y)` 解析控件、抓全图截图 + 控件 bbox 局部截图、生成多个 Locator 候选 → 暂存为 `click` Step。
2. **键盘**：进入「输入聚合」状态机。可见字符缓冲合并；遇到导航/功能键（Tab/Enter/方向键/Esc）、焦点切换、或下一次点击，则**切分边界**，把缓冲落成一个 `input` Step。功能键单独落 `hotkey`/`key` Step。
3. **IME（中文输入法）**：逐键不可靠（合成态）。策略——输入结束切分时，优先读取目标编辑控件的 **UIA ValuePattern / LegacyIAccessible.Value 最终上屏文本**作为 `input.value`，按键流仅作兜底。
4. **窗口切换**：`EVENT_SYSTEM_FOREGROUND` 触发 → 落 `window_activate` Step（记录新窗口 title/class/process/rect/dpi），并作为输入聚合的切分点。
5. **滚动**：pynput scroll → `scroll` Step（绑定当前控件/窗口 + 方向/格数）。
6. **等待**：相邻 Step 时间间隔超阈值 → 自动插入 `wait(ms)`；检测到新窗口出现 → 插入 `wait_window`。

**截图策略**：全图存 `recordings/<session>/shot_<idx>.png`；控件局部图存 `ctrl_<idx>.png`（给图像匹配当模板）。**必须排除录制器自身悬浮窗**（按 hwnd 排除或抓图瞬间隐藏）。

**自适应 UIA 质量探测**（对应「混合/不确定」）：每遇到新窗口，对其 root 下 2–3 层后代采样，算「有名/有 AutomationId 的控件占比」。占比高→该窗口 Locator 链「控件优先」；占比低（全是无名 Pane，典型自绘客户端）→自动把 **图像/OCR 提到链前面**。探测结果写进该窗口所属 Step 的 `locator_hint`，回放沿用。

---

## 4. 控件识别模块设计

`resolver.py` 输入屏幕点，输出一个**有序 Locator 候选列表**（录制期就把多种定位都算好存下，回放期按序尝试）：

- `from el = uiautomation.ControlFromPoint(x, y)` 取：`Name, ControlType, AutomationId, ClassName, RuntimeId, BoundingRectangle, 是否 Enabled/Offscreen`。
- 向上回溯祖先链到顶层窗口，构造：
  - **window 标识**：title / title_re / class_name / process(exe)。
  - **control_path**：祖先序列 `[(ControlType, index_in_parent), ...]`，相对窗口根的稳定路径。
- 生成候选（按稳定性排序）：
  1. `uia_auto_id`：`{window, auto_id, control_type}`
  2. `uia_props`：`{window, control_type, name/规则(eq|contains|regex), 同名兄弟中的序号}`
  3. `uia_path`：`{window, control_path}`
  4. `image`：局部控件截图模板（多尺度兜底）
  5. `ocr`：控件可见文本（给 OCR 锚点用）
  6. `relative_coord`：点击点相对**窗口客户区**的归一化比例 `(rx, ry)` + 录制 DPI
- 同时附 `raw_coord`（屏幕绝对坐标，仅最终兜底）与 `confidence`（该控件 UIA 信息是否可靠：有 auto_id 最高，纯无名 Pane 最低）。

---

## 5. 回放执行模块设计（runtime）

`LocatorEngine.resolve(step) -> 命中元素或点` 按 Locator 列表**逐级尝试**，每级带超时；命中即返回，并记录「实际命中策略」便于观测调参。**自适应排序**：依据 `locator_hint`/运行时 UIA 质量动态决定该步链顺序（自绘窗口把 image/ocr 前置）。

**多级定位链（默认顺序，可 per-step 覆盖）**：
1. **UIA + AutomationId**（最稳，语义级）：`window.child_window(auto_id=, control_type=)`。
2. **UIA + 窗口标题 + 控件文本/类型**：`child_window(title/title_re=, control_type=)`，name 支持 eq/contains/regex + 兄弟序号。
3. **UIA 控件路径**：沿 `control_path` 逐层下钻。
4. **图像模板匹配**：在目标窗口客户区内 `cv2.matchTemplate`，多尺度（0.8–1.25）+ 灰度，阈值通过则取中心点。
5. **OCR 文本锚点**：截目标窗口区域存临时图 → POST `/ocr` → 在 `TextLines` 里按文本（精确/归一化/模糊）匹配 → 四点取中心 → **加上截图原点换算回屏幕坐标** → 点击。
6. **相对坐标**：先用 UIA/标题定位到**窗口对象**拿当前 rect+DPI，再按 `(rx,ry)` 归一化比例 + DPI 校正换算落点。绝对坐标仅在窗口都找不到时最后兜底。

**动作执行**：`click/double_click/right_click`（控件 `click_input` 优先，落到坐标时 pyautogui）；`type`（控件 ValuePattern.SetValue 优先，IME 安全；不支持则 `type_keys`/pyautogui.write）；`select`（SelectionItemPattern/ExpandCollapse，记录项文本）；`scroll`；`key/hotkey`。

**稳健保障**：每个动作前 `wait_for`（exists→visible→enabled，指数退避重试）；`WindowManager` 校验「期望窗口在前台」；**弹窗处理器**（已知弹窗 title 规则→自动确认/关闭，或显式 `wait_window` 步骤）；统一日志记录每步命中的定位策略与耗时。

---

## 6. 脚本生成模块设计（两种都生成）

`Normalize`（去抖、合并连续输入、裁剪过长等待、去掉录制器自身噪声）→ `Parameterize`（见 §7）→ 两个 Jinja2 emitter：

- **emit_runtime（运行时库版，简洁可维护）**：一行一步，调用 `runtime.Bot`，等待/重试/多级兜底全封装在库里。适合长期维护与人工改写。
- **emit_raw（原生 pywinauto/pyautogui 版，直白无自定义依赖）**：把控件查找 + try/except 坐标兜底展开进脚本，便于不依赖本项目库直接运行/二次开发。

两者同源于 `recording.json`，文件名 `generated/<name>_runtime.py` 与 `<name>_raw.py`。每步生成带注释（录制时控件名、截图引用、命中策略），可读可改。脚本顶部含 `PARAMS` 区与 `if __name__ == "__main__"` 入口及数据驱动循环。

---

## 7. 参数化改造方案

- **候选识别**：`Parameterize` 扫描 `input.value`，按规则标注可参数化项：股票代码正则 `^\d{6}\.(SH|SZ|BJ)$`、日期、纯数字、金额等；也允许录制时手动标记「这是参数」。
- **变量抽取**：把字面量替换为变量并提升到 `PARAMS`/函数形参；如 `688697.SH` → `stock_code`。命名按控件标签/字段推断（"代码"→`stock_code`）。
- **数据驱动**：生成 `run_once(stock_code)` + 外层循环，数据源支持 Python 列表 / CSV / Excel(openpyxl)：
  ```python
  STOCK_CODES = ["688697.SH", "600519.SH", "000001.SZ"]  # 或 read_excel("codes.xlsx")
  for code in STOCK_CODES:
      run_once(stock_code=code)
  ```
- 每条数据执行前可 reset（回到起始窗口/清空输入），失败隔离（记录失败项继续下一条）。

---

## 8. 桌面悬浮窗方案（后期）

- **PySide6** 无边框 + 置顶 + 半透明 + 可拖拽小胶囊：开始/暂停/停止、实时步数、最近一步预览、热键提示；系统托盘图标。
- **与内核解耦**：UI 只发 start/stop 信号，录制内核跑独立线程（Qt 信号槽跨线程通信）。
- **自排除截图**：录制时把自身 hwnd 排除或抓图瞬间隐藏，避免把工具录进截图/挡住目标。
- 录制中缩成最小胶囊；停止后弹出「生成脚本」对话框（选 runtime/raw/两者、参数标注确认）。

---

## 9. 稳定性分析

**为什么纯坐标不稳**：坐标只承载位置不承载语义——窗口移动、分辨率/多屏、DPI 缩放(125%/150%)、布局随数据变化、Z 序/弹窗遮挡、主题字体变化，任一改变都失效。控件定位承载「语义身份」，环境变了仍能命中。

**稳定性排序（高→低）**：
1. UIA + AutomationId / 唯一属性（语义级，最稳）
2. UIA + 窗口标题 + 控件文本/类型组合
3. 图像模板匹配（受主题/缩放/渲染影响，中）
4. OCR 文本锚点（受字体/识别率影响，中；自绘控件常优于图像）
5. 相对坐标（相对客户区 + 缩放归一化，较低）
6. 绝对坐标（最低，仅最终兜底）

> 注：3 与 4 的相对顺序**随应用而变**——自绘文字多/控件无语义时 OCR 优于图像，图标按钮则图像优于 OCR。故引擎支持 per-step 配置兜底顺序 + 自适应排序。

**环境变化处理**：
- 窗口移动 → 永远先定位「窗口对象」，再在窗口内定位控件；坐标全相对客户区。
- 分辨率/DPI 缩放 → 全程 DPI-aware；记录每窗 rect+DPI；坐标归一化换算；图像多尺度匹配。
- 控件名变化 → 多属性组合 + contains/regex 模糊匹配 + 兜底链。
- 弹窗干扰 → 每步前校验前台窗口 + 弹窗处理器 + 显式 `wait_window`。
- 异步加载 → 动作前 `wait_for`(exists/visible/enabled) + 指数退避重试。

---

## 10. 关键难点与解决思路

| 难点 | 解决思路 |
|---|---|
| 自绘客户端 UIA 失效（全是无名 Pane） | OCR/图像作一等公民 + 自适应排序自动前置；你已有的 OCR 服务是关键优势 |
| 钩子回调阻塞导致鼠标卡顿/钩子被摘 | 回调只入队+时间戳；ControlFromPoint/截图放 Worker 线程 |
| 录制器自身事件/窗口污染 | 过滤悬浮窗 hwnd；热键事件不记录；截图排除/隐藏自身 |
| 中文 IME 输入逐键不可靠 | 切分时读目标控件 UIA ValuePattern 最终文本作为 input，按键流仅兜底 |
| DPI/多屏坐标错乱 | 启动即 PER_MONITOR_AWARE；物理像素 + 每窗 DPI；归一化比例换算 |
| OCR 坐标系换算 | OCR 坐标相对所截图片；务必加截图原点偏移换回屏幕坐标 |
| COM 线程亲和性 | uiautomation 调用集中在单一 STA Worker 线程，避免跨线程 COM 问题 |
| 异步弹窗/加载时序 | wait_for + 重试 + 弹窗处理器 + 自动/显式 wait |
| 跨机器图像差异 | 多尺度+灰度+掩码+容差阈值，模板存小局部图 |

---

## 11. 最小可行 Demo（MVP）开发步骤

> 本轮只设计，不落地代码。以下为获批后的执行路线；每阶段有验收标准。先用 **记事本/计算器(UIA 友好)** 打通主链路，再用**自绘客户端**验证自适应降级。

- **P0 依赖与骨架**：建 `rpa/` 包结构 + `requirements.txt` + `cli.py` 三子命令骨架。验收：`python -m rpa.cli --help` 可运行。
- **P1 事件监听 + 热键停止**：pynput 监听鼠标/键盘打印事件，`keyboard` 监听 `Ctrl+Alt+K` 停止。验收：能起停、控制台见事件流。
- **P2 控件解析 + 截图 + 落 JSON**：点击时 `ControlFromPoint` 取属性、抓全图+局部图、生成 Locator 候选，落 `recording.json`。验收：点记事本菜单/按钮，JSON 含 auto_id/name/path 与截图。
- **P3 输入聚合 + 窗口跟踪**：键盘合并成 `input`（IME 走 UIA value）；`EVENT_SYSTEM_FOREGROUND` 落 `window_activate`。验收：输入 `688697.SH` 合成单个 input；切窗口有记录。
- **P4 脚本生成（双 emitter）**：Jinja2 出 `_runtime.py` 与 `_raw.py`。验收：两脚本均可读、可手改、能直接运行（先只走 UIA + 坐标兜底）。
- **P5 runtime 两级定位跑通**：LocatorEngine 先实现 UIA→相对坐标，含 wait_for+重试。验收：移动窗口/改 DPI 后回放仍成功。
- **P6 OCR + 图像兜底**：接 OpenCV 多尺度模板匹配 + OCR 锚点（含坐标换算）。验收：在自绘窗口（UIA 信息缺失）上靠 OCR/图像命中。
- **P7 参数化 + 数据驱动**：`688697.SH`→`stock_code`，Excel/列表批量循环。验收：一份录制跑通多代码批量。
- **P8 PySide6 悬浮窗**：封装 start/stop + 步数显示 + 自排除截图。验收：点「开始/结束」完成录制并生成脚本。

---

## 12. 示例录制数据 JSON

```json
{
  "session_id": "20260630_153012_a1b2",
  "created_at": "2026-06-30T15:30:12+08:00",
  "env": {
    "os": "Windows 10 19363", "screen": [1920, 1080],
    "primary_dpi": 96, "scale": 1.0, "user": "jxwang"
  },
  "target_app": { "process": "TradeClient.exe", "main_title_re": "行情交易.*" },
  "steps": [
    {
      "index": 0, "t_offset_ms": 0, "action": "window_activate",
      "target": { "window": { "title_re": "行情交易.*", "class_name": "TXGuiFoundation",
        "process": "TradeClient.exe", "rect": [100, 80, 1500, 950], "dpi": 96 } },
      "locator_hint": "poor_uia"
    },
    {
      "index": 1, "t_offset_ms": 1200, "action": "click",
      "target": {
        "window": { "title_re": "行情交易.*", "process": "TradeClient.exe" },
        "control": { "name": "搜索", "control_type": "Button",
          "auto_id": "btnSearch", "class_name": "Button", "runtime_id": "42.1.7" },
        "locators": [
          { "kind": "uia_auto_id", "window": "行情交易.*", "auto_id": "btnSearch", "control_type": "Button" },
          { "kind": "uia_props", "control_type": "Button", "name": { "match": "eq", "value": "搜索" } },
          { "kind": "uia_path", "control_path": [["Pane",0],["ToolBar",0],["Button",2]] },
          { "kind": "image", "template": "ctrl_01.png", "scales": [0.9,1.0,1.1], "threshold": 0.88 },
          { "kind": "ocr", "text": "搜索", "match": "contains" },
          { "kind": "relative_coord", "rx": 0.12, "ry": 0.05, "dpi": 96 }
        ],
        "raw_coord": [268, 132], "confidence": "high"
      },
      "screenshot": "shot_01.png", "control_shot": "ctrl_01.png", "fallback_order": "auto"
    },
    {
      "index": 2, "t_offset_ms": 900, "action": "input",
      "target": {
        "window": { "title_re": "行情交易.*" },
        "control": { "name": "代码", "control_type": "Edit", "auto_id": "txtCode" },
        "locators": [
          { "kind": "uia_auto_id", "auto_id": "txtCode", "control_type": "Edit" },
          { "kind": "ocr", "text": "代码", "match": "contains", "offset": [60, 0] }
        ],
        "raw_coord": [360, 132], "confidence": "high"
      },
      "value": "688697.SH",
      "param": { "is_param": true, "name": "stock_code", "pattern": "^\\d{6}\\.(SH|SZ|BJ)$" },
      "input_method": "uia_value", "screenshot": "shot_02.png"
    },
    { "index": 3, "t_offset_ms": 300, "action": "key", "value": "enter" },
    {
      "index": 4, "t_offset_ms": 1500, "action": "select",
      "target": { "window": { "title_re": "行情交易.*" },
        "control": { "name": "操作", "control_type": "ComboBox", "auto_id": "cmbAction" },
        "locators": [ { "kind": "uia_auto_id", "auto_id": "cmbAction", "control_type": "ComboBox" } ],
        "raw_coord": [620, 132], "confidence": "high" },
      "value": "买入"
    },
    { "index": 5, "t_offset_ms": 800, "action": "wait", "ms": 800 },
    {
      "index": 6, "t_offset_ms": 0, "action": "click",
      "target": { "window": { "title_re": "行情交易.*" },
        "control": { "name": "确定", "control_type": "Button", "auto_id": null },
        "locators": [
          { "kind": "uia_props", "control_type": "Button", "name": { "match": "eq", "value": "确定" } },
          { "kind": "image", "template": "ctrl_06.png", "threshold": 0.9 },
          { "kind": "ocr", "text": "确定", "match": "eq" },
          { "kind": "relative_coord", "rx": 0.46, "ry": 0.62, "dpi": 96 }
        ],
        "raw_coord": [880, 670], "confidence": "low" },
      "screenshot": "shot_06.png", "control_shot": "ctrl_06.png"
    }
  ]
}
```

## 13. 示例生成脚本

### 13a. 运行时库版（`generated/buy_stock_runtime.py`）
```python
"""自动生成 自 session 20260630_153012_a1b2 — 可读/可改/可参数化。"""
from rpa.runtime import Bot

STOCK_CODES = ["688697.SH"]  # 批量: 改这里 或 Bot.read_excel("codes.xlsx", col="code")

def run_once(stock_code: str):
    bot = Bot.attach(title_re="行情交易.*", process="TradeClient.exe", dpi_aware=True)
    bot.window().activate()
    # [1] 点击「搜索」按钮 (命中优先级: auto_id→文本→路径→图像→OCR→坐标)
    bot.click(auto_id="btnSearch", name="搜索", control_type="Button",
              image="ctrl_01.png", ocr="搜索", rel=(0.12, 0.05))
    # [2] 输入代码 (参数: stock_code; IME 安全=写控件值)
    bot.type(stock_code, into=dict(auto_id="txtCode", control_type="Edit"), ocr="代码")
    bot.key("enter")
    # [4] 下拉选择
    bot.select("买入", into=dict(auto_id="cmbAction", control_type="ComboBox"))
    bot.wait(800)
    # [6] 确定 (无 auto_id, 走文本/图像/OCR/坐标兜底)
    bot.click(name="确定", control_type="Button", image="ctrl_06.png",
              ocr="确定", rel=(0.46, 0.62))

if __name__ == "__main__":
    for code in STOCK_CODES:
        run_once(stock_code=code)
```

### 13b. 原生 pywinauto 版（`generated/buy_stock_raw.py`，节选）
```python
from pywinauto import Desktop
import pyautogui, time

def to_screen(win, rx, ry):
    r = win.rectangle(); return (int(r.left + rx*r.width()), int(r.top + ry*r.height()))

def run_once(stock_code="688697.SH"):
    win = Desktop(backend="uia").window(title_re="行情交易.*")
    win.wait("visible ready", timeout=10)
    # [1] 搜索按钮: 控件优先, 失败相对坐标兜底
    try:
        win.child_window(auto_id="btnSearch", control_type="Button").click_input()
    except Exception:
        pyautogui.click(*to_screen(win, 0.12, 0.05))
    # [2] 输入代码: ValuePattern 写值(IME 安全), 失败键入
    try:
        win.child_window(auto_id="txtCode", control_type="Edit").set_edit_text(stock_code)
    except Exception:
        pyautogui.click(*to_screen(win, 0.19, 0.05)); pyautogui.typewrite(stock_code, interval=0.02)
    pyautogui.press("enter"); time.sleep(0.3)
    # [4] 下拉选择
    win.child_window(auto_id="cmbAction", control_type="ComboBox").select("买入")
    time.sleep(0.8)
    # [6] 确定: 无 auto_id, 文本兜底; (OCR/图像兜底见 runtime 版)
    try:
        win.child_window(title="确定", control_type="Button").click_input()
    except Exception:
        pyautogui.click(*to_screen(win, 0.46, 0.62))

if __name__ == "__main__":
    for code in ["688697.SH"]:
        run_once(code)
```

---

## 验证方式（路线落地后）

- **单元/链路**：P2 录记事本菜单→断言 JSON 含 `auto_id/name/control_path`+截图；P4 双脚本可 import/运行；P5 移动窗口、切 125%/150% DPI 后回放仍成功。
- **自适应降级**：P6 用一个 UIA 信息缺失的自绘窗口，断言命中策略为 `ocr`/`image`（runtime 日志打印实际命中级别）。
- **OCR 联调**：先 `python ocr-provider.py` 起服务，对一张截图 POST `/ocr` 验证返回 `TextBlocks`，再验证坐标加原点偏移后落点正确。
- **端到端**：录制「搜索→输入 688697.SH→选择→确定」→ 生成双脚本 → `for code in [...]` 批量回放，人工核对每步落点与最终状态。

## 备注
- `pynput` vs `keyboard` 热键二选一（避免双重底层钩子冲突）；`keyboard` 需管理员权限。
- 全程以 `recording.json` 为唯一事实源：脚本是导出物，runtime 也能直接解释 JSON 回放——二者共用同一 LocatorEngine，保证「可读」与「健壮」不二选一。
