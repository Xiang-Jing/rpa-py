# rpa-py

Windows 桌面端 RPA 录制与回放工具。项目目标是把用户在桌面客户端中的鼠标、键盘、窗口操作录制为 `recording.json`，再生成可读、可维护、可参数化的 Python 回放脚本。

本项目优先使用 OCR、图像模板和相对坐标进行回放定位，并为生成脚本提供运行时封装版与原生 pywinauto/pyautogui 版两种输出。

## 功能概览

- 录制桌面鼠标、键盘、滚轮、窗口激活等操作。
- 使用 `Ctrl+Alt+K` 结束录制。
- 每次录制生成 `recording.json`、截图、OCR 锚点图和图像模板。
- 支持录制后 OCR 富化，为点击步骤补充文本锚点。
- 支持从 `recording.json` 生成回放脚本。
- 支持自动参数化常见输入值，并生成批量参数 JSON。
- 回放时按 OCR、图像模板、相对坐标、绝对坐标逐级降级。
- 提供 stdlib-only smoke tests，便于在无真实桌面/OCR 服务的环境中验证核心逻辑。

## 环境要求

- Windows 10/11
- Python 3.10+
- 建议使用虚拟环境
- 部分录制能力依赖 Windows 桌面会话和输入监听权限

安装依赖：

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## 快速开始

启动图形工具栏：

```powershell
python -m rpa.cli gui
```

工具栏会置顶悬浮在桌面上，包含 `● 录制`、`■ 完成`、`> 回放`、`■ 停止`、`= 历史`、`= 日志` 六个按钮，右侧直接显示 `就绪/录制中/生成中/回放中` 和运行模式下拉框。录制中按钮会变成 `● 录制中` 并禁用回放相关操作；`■ 停止` 会结束当前回放；运行模式可选 `默认`、`最小化`、`自动隐藏`，选择会保存到本地，下次启动自动沿用：默认不改变窗口，最小化会在录制/回放时收成一个小圆球（拖动移动，双击展开），自动隐藏会在录制/回放时隐藏并在结束后恢复；`> 回放` 默认使用最新录制；`= 历史` 会在工具栏下方展开历史面板，可滚动查看、按备注搜索、选择回放、反复保存备注或删除历史；`= 日志` 会展开运行日志，可刷新或清空，录制/回放子进程的控制台输出也会写入这里。GUI 和子进程日志按日期写入 `var/rpa_engine/logs/engine-YYYY-MM-DD.log`，回放过程中仍可按 `Ctrl+Alt+K` 停止。

查看命令帮助：

```powershell
python -m rpa.cli --help
```

开始录制：

```powershell
python -m rpa.cli record
```

指定录制名称并在结束后立即生成脚本：

```powershell
python -m rpa.cli record -n demo -g --style runtime
```

从已有录制生成脚本：

```powershell
python -m rpa.cli generate generated\demo\recordings\recording.json --style both
```

对已有录制重新执行 OCR 富化：

```powershell
python -m rpa.cli enrich generated\demo\recordings\recording.json
```

### 便携包快速开始

使用现有 `.venv` 构建无需目标机安装 Python 的 Windows x64 包：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
.\build.ps1 -Target Engine
.\build.ps1 -Target Full
```

发布 ZIP 位于 `release/`。解压后：

- 双击 `app/RpaEngine.exe` 打开录制工具条。
- 新录制和测试流程保存在 `generated/`；人工验收后把整个流程目录复制到 `flows/<可读流程名>/`，API 默认只执行 flows 中的已发布流程。
- Full 包使用 `start-api.cmd`、`status-api.cmd`、`stop-api.cmd` 管理本地服务。
- 其他机器通过 `http://<部署主机IP>:8000` 调用接口。

当前 API 不包含鉴权，只能部署在可信内网，并由部署方通过网络和防火墙限制来源，禁止暴露到互联网。完整构建、分发、升级和验收说明见 [docs/PACKAGING.md](docs/PACKAGING.md)，整体设计见 [便携打包与分发设计](docs/superpowers/specs/2026-07-17-rpa-portable-packaging-distribution-design.md)。

## CLI 命令

### `record`

录制桌面操作并保存到 `generated/<session_id>/recordings/`。

常用参数：

- `-o, --out`：生成包根目录，默认 `generated`
- `-n, --name`：本次录制名称，默认使用时间戳
- `-g, --generate`：录制结束后立即生成回放脚本
- `--style`：生成脚本风格，可选 `runtime`、`raw`、`both`

### `generate`

读取 `recording.json` 并生成回放包到 `generated/<session_id>/`。

```powershell
python -m rpa.cli generate generated\<session_id>\recordings\recording.json --style runtime
```

输出示例：

- `generated/<session_id>/run.py`
- `generated/<session_id>/raw.py`（`--style both` 时）
- `generated/<session_id>/params.json`
- `generated/<session_id>/recordings/recording.json`

### `enrich`

对已有录制重新执行 OCR 富化，适用于录制时 OCR 服务不可用，或富化逻辑升级后刷新旧录制。

```powershell
python -m rpa.cli enrich generated\<session_id>\recordings\recording.json
```

富化完成后需要重新执行 `generate`。

### `play`

当前为占位命令，后续用于直接回放生成脚本或解释执行 `recording.json`。

## OCR 配置

OCR 后端由 `config/rpa_engine.json` 配置，默认继续使用公司内部 Wind OCR；配置修改后重启应用程序生效：

```json
{
  "ocr": {
    "backend": "wind",
    "timeout_seconds": 15,
    "wind": {
      "url": "http://your-ocr-service/OCR/V2",
      "app_id": "Wind.QC.AI.Interface",
      "biz_id": "0000",
      "app_link": "Wind.QC.AI.Interface"
    },
    "baidu": {
      "api_key": "",
      "secret_key": ""
    }
  }
}
```

需要使用百度 OCR 时，把 `"backend": "wind"` 改为 `"backend": "baidu"`，并填写百度应用的 API Key 和 Secret Key。也可以通过环境变量覆盖，环境变量优先级高于 JSON：

```powershell
$env:RPA_OCR_BACKEND = "baidu"
$env:RPA_BAIDU_OCR_API_KEY = "your-api-key"
$env:RPA_BAIDU_OCR_SECRET_KEY = "your-secret-key"
$env:RPA_OCR_URL = "http://your-ocr-service/OCR/V2"
$env:RPA_OCR_TIMEOUT = "15"
```

选择百度后端但有效 AK/SK 为空时，程序会明确报错，不会自动回退到 Wind OCR。图片内容会发送给百度服务，请先确认数据合规、调用费用和目标机器的外网访问策略。日志和问题反馈中不得记录密钥、完整 Token、带 Token 的 URL 或图片 Base64。

百度 `access_token` 只保存在当前进程内存中，不写入配置或磁盘。新进程第一次调用会重新获取；同一进程最多缓存 10 天，同时受百度返回的 `expires_in` 限制并预留 5 分钟安全时间。若百度提前以错误码 110 或 111 表示 token 无效/过期，程序会刷新 token，并且只重试原 OCR 请求一次。

也可以使用独立 OCR 工具解析图片或已有 OCR 结果：

```powershell
python -m rpa.util.ocrutil --image path\to\image.png --backend wind --url http://your-ocr-service/OCR/V2 --pretty
python -m rpa.util.ocrutil --image path\to\image.png --backend baidu --pretty
python -m rpa.util.ocrutil --result-json result.json --target "确定" --pretty
```

`--url` 仅用于覆盖 Wind OCR 地址；CLI 不提供 AK/SK 参数，百度凭据仍从配置文件或环境变量读取。

## 目录结构

```text
rpa/
  cli.py                  # 命令行入口
  config.py               # 全局配置和路径
  model/                  # recording.json 数据模型与编解码
  recorder/               # 输入监听、窗口解析、截图、步骤组装、OCR 富化
  generator/              # 规范化、参数化、脚本生成
  runtime/                # 生成脚本调用的回放运行时
  util/                   # OCR 等工具函数
docs/
  DESIGN.md               # 设计文档
generated/                # 生成包：脚本、参数文件与录制产物
tests/                    # smoke tests
```

## 录制产物

一次录制通常包含：

- `recording.json`：唯一事实源，记录环境、目标应用、步骤和定位信息。
- `shot_XX.png`：操作时的全屏截图。
- `tpl_XX.png`：图像模板，用于图像匹配兜底。
- `ocr_XX.png`：点击点附近的 OCR 锚点图。

生成脚本依赖同一生成包内 `recordings/` 目录中的图像模板和 `recording.json` 环境信息。移动产物时建议保持整个 `generated/<session_id>/` 包结构完整。

## 回放脚本风格

### runtime

生成 `run.py`，通过 `rpa.runtime.Bot` 执行。定位、轮询、OCR、图像匹配和坐标兜底逻辑封装在运行时中，脚本更短，更适合维护。

### raw

生成 `run.py`（仅 raw 时）或 `raw.py`（`--style both` 时），尽量展开为 pywinauto/pyautogui 调用，便于脱离本项目二次改造。部分高级兜底能力仍以 runtime 版更完整。

## 参数化

生成器会从 `input`、`select` 等步骤中识别可参数化值，例如股票代码、年份、选项文本等，并生成：

```text
generated/<session_id>/params.json
```

生成脚本会按参数列表逐行调用 `run_once(**row)`，适合批量执行同一录制流程。

## HTTP 异步回放服务

项目提供独立的 `rpa_api/` FastAPI 服务。HTTP 请求只负责校验和入队，后台按 FIFO 顺序执行，并且同一时刻最多运行一个桌面回放，避免多个任务抢占前台窗口、鼠标和键盘。

### 安装与启动

使用项目现有虚拟环境安装依赖并启动：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m rpa_api
```

默认监听 `0.0.0.0:8000`，其他机器可通过 `http://<部署主机IP>:8000` 访问。

> 当前版本不包含鉴权，并且接口有权执行允许目录内的 Python 回放脚本、控制部署主机桌面。只能部署在可信内网，并应使用 Windows 防火墙限制可访问的来源 IP，禁止直接暴露到互联网。

配置文件为 `config/rpa_api.json`，修改后重启服务生效：

```json
{
  "host": "0.0.0.0",
  "port": 8000,
  "default_script_root": "flows",
  "allowed_script_roots": [
    "flows"
  ],
  "engine_executable": "app/RpaEngine.exe",
  "data_dir": "var/rpa_api",
  "upload_directories": ["static"],
  "download_directories": ["static"],
  "max_upload_size_bytes": 104857600,
  "max_archive_entries": 10000,
  "max_extracted_size_bytes": 1073741824,
  "cancel_grace_seconds": 5,
  "shutdown_grace_seconds": 15,
  "job_timeout_seconds": 3600,
  "max_queue_size": 100,
  "max_params_rows": 1000,
  "job_retention_days": 15,
  "log_retention_days": 15
}
```

`allowed_script_roots` 必须是非空列表。绝对路径和相对路径最终都必须落在其中一个允许根目录内；相对配置路径以项目根目录为基准。

### 文件上传与静态访问

`upload_directories` 和 `download_directories` 分别控制允许上传和允许公开访问的目录，列表可以独立配置。默认的 `static` 位于便携包根目录，Full 包会创建该目录。`max_upload_size_bytes` 默认限制单次上传为 100 MiB；`max_archive_entries` 默认最多允许 10000 个 ZIP 条目；`max_extracted_size_bytes` 默认限制实际解压总量为 1073741824 字节（1 GiB）。配置修改后需要重启 API 服务才会生效。

上传使用 multipart 表单，字段名固定为 `file`。默认不覆盖同名文件：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "http://127.0.0.1:8000/api/v1/files/static/reports/result.xlsx"
```

确实需要替换时必须显式传入 `overwrite=true`：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "http://127.0.0.1:8000/api/v1/files/static/reports/result.xlsx?overwrite=true"
```

`extract` 默认不解压（不传或传 `false`），上传内容会按普通单文件保存。批量上传时可传入有效 ZIP，并显式指定 `extract=true`；此时 URL 中的目标路径按目录解释：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\release.zip" `
  "http://127.0.0.1:8000/api/v1/files/static/releases/2026-07?extract=true"
```

解压成功后不保留上传的 ZIP。默认只要任一同名目标文件已存在，整批解压就会失败且不会留下部分文件；传 `overwrite=true` 时只替换 ZIP 中的同名文件，不影响目标目录中的其他文件。接口按压缩文件实际内容识别 ZIP，不以扩展名为准；非 ZIP、加密 ZIP、路径穿越、链接和特殊文件会被拒绝。普通可捕获异常会触发回滚，但进程被强制终止、系统崩溃或断电时不保证跨文件绝对原子性。

上传后的文件可以通过静态地址直接访问：

```powershell
Invoke-WebRequest `
  "http://127.0.0.1:8000/static/reports/result.xlsx" `
  -OutFile ".\result.xlsx"
```

文件接口同样没有鉴权，只能用于可信内网，不能暴露到互联网。

### 创建回放任务

`script` 支持四种形式，短名称默认从 `flows` 解析：

- 流程名：`daily_report`
- 项目相对目录：`flows/daily_report`
- 绝对目录：`D:\RpaPortable\flows\daily_report`
- 具体脚本：`D:\RpaPortable\flows\daily_report\run.py`

参数化脚本请求示例：

```powershell
$body = @{
    script = "daily_report"
    params = @(
        @{
            stock_code = "688825.SH"
            pick_1 = "整，.代码/名称/简拼/功能"
            pick_2 = "十大股东明细"
        }
    )
} | ConvertTo-Json -Depth 10

$job = Invoke-RestMethod `
    -Method Post `
    -Uri "http://127.0.0.1:8000/api/v1/replays" `
    -ContentType "application/json; charset=utf-8" `
    -Body $body
$job
```

`params` 可以是一个 JSON 对象，也可以是对象数组。请求参数通过任务子进程的标准输入传递，只对本次任务生效；服务不会读取、覆盖或临时改写原生成包的 `params.json`。

如果脚本目录存在 `params.json` 而请求未传 `params`，接口返回 `PARAMS_REQUIRED`。如果请求传了参数但脚本没有 `run_once()`，返回 `PARAMS_NOT_SUPPORTED`。

没有 `params.json` 的无参数脚本可以省略 `params`：

```powershell
$job = Invoke-RestMethod `
    -Method Post `
    -Uri "http://127.0.0.1:8000/api/v1/replays" `
    -ContentType "application/json" `
    -Body '{"script":"daily_report"}'
```

创建成功返回 HTTP 202 和 `job_id`。任务状态包括 `queued`、`running`、`succeeded`、`failed`、`cancelling`、`cancelled` 和 `interrupted`。

### 查询、日志与取消

```powershell
# 查询单个任务
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/replays/$($job.job_id)"

# 查询成功任务列表
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/replays?status=succeeded&offset=0&limit=50"

# 分页读取 UTF-8 日志
Invoke-RestMethod "http://127.0.0.1:8000/api/v1/replays/$($job.job_id)/logs?offset=0&limit=65536"

# 取消排队任务或停止正在运行的任务
Invoke-RestMethod -Method Post "http://127.0.0.1:8000/api/v1/replays/$($job.job_id)/cancel"

# 健康检查
Invoke-RestMethod "http://127.0.0.1:8000/health"
```

运行任务取消时，服务先通过该任务独立的控制文件请求现有 `Bot` 安全停止；超过 `cancel_grace_seconds` 仍未退出才终止该任务的子进程树。达到 `job_timeout_seconds` 的任务记为 `failed/JOB_TIMEOUT`。

任务元数据和日志位于 `var/rpa_api/`。服务重启后，原先处于 running/cancelling 的任务会标记为 `interrupted/SERVICE_RESTARTED`；queued 任务保持排队并继续 FIFO 执行；已完成历史仍可查询。任务目录采用 `jobs/日期/时间__流程名__短UUID/`，API 与 Engine 服务日志分别按日期写入 `api-YYYY-MM-DD.log` 和 `engine-YYYY-MM-DD.log`，默认保留 15 天。

## 开发验证

运行全部 smoke tests：

```powershell
python -m tests.smoke_model
python -m tests.smoke_worker
python -m tests.smoke_runtime
python -m tests.smoke_generate
python -m tests.smoke_hotkey
python -m tests.smoke_image_ocr
```

这些测试以假驱动、假 OCR 或示例数据覆盖模型 round-trip、录制组装、生成器、runtime 定位降级等核心逻辑。

## 注意事项

- 录制和真实回放需要在 Windows 桌面会话中运行。
- 全局热键和输入监听可能需要管理员权限，取决于目标环境和安全策略。
- OCR 服务不可用时，录制仍会保存，后续可用 `enrich` 补充 OCR 锚点。
- 回放稳定性依赖目标窗口、分辨率、DPI、主题和控件结构，建议优先保留 OCR/图像/相对坐标多级定位信息。
- 跨 DPI 回放（如 150% 缩放录制 → 100% 缩放回放）：新生成的脚本每步携带录制窗口矩形与 DPI（`win_rect`/`win_dpi`），运行时按 DPI 比例换算坐标（各轴锚最近窗口边缘）、放大截图补偿小字 OCR、放宽锚点环境比对。旧脚本重新 `generate` 一次即可获得该能力；`RPA_OCR_UPSCALE=0` 可关闭 OCR 放大。
- `generated/` 可能包含本机录制产物、脚本和参数，提交前请确认是否需要纳入版本控制。
