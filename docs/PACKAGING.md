# RPA 便携包构建、分发与运维说明

本文说明如何把项目构建为无需目标机安装 Python、源码或虚拟环境的 Windows x64 便携包。发布分为 Engine 和 Full 两种：Engine 只包含录制、生成与人工回放能力；Full 在同一套 Engine 能力上增加本地 FastAPI 异步回放服务。

## 1. 构建机要求

- Windows 10/11 x64，使用 64 位 PowerShell 和 64 位 Python。
- 仓库已有可工作的 `.venv`，且已安装 `requirements.txt` 中的运行依赖。
- Git 命令可用，构建脚本会把当前短提交号写入发布包 `VERSION`。
- 构建目录可写，磁盘需要为 `build/`、`dist/`、`release/` 预留足够空间。
- 不要求管理员权限。企业杀毒软件可能在扫描新生成的 EXE/DLL 时短暂锁文件，构建和验证脚本已进行有限次数重试。

构建产物只面向 Windows x64。不要在 32 位 Python、Linux 或 macOS 上生成正式包。

## 2. 使用现有 .venv 构建

构建沿用项目现有虚拟环境，不创建第二套环境。首次在构建机安装构建依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-build.txt
```

默认 `build.ps1` 只检查 PyInstaller，不会静默修改 `.venv`。确实需要由构建命令安装依赖时，显式增加开关：

```powershell
.\build.ps1 -Target Full -InstallBuildRequirements
```

根目录 `VERSION` 是源码开发版本信息。构建时会在临时 staging 中生成包含本地构建时间、`windows-x64` 和 Git 提交号的新 `VERSION`，不会改写根目录文件。

## 3. Engine 与 Full 构建命令

构建仅含录制与回放能力的 Engine 包：

```powershell
.\build.ps1 -Target Engine
```

构建同时包含 Engine 与 API 服务的 Full 包：

```powershell
.\build.ps1 -Target Full
```

可显式指定发布版本：

```powershell
.\build.ps1 -Target Full -Version 1.0.1
```

产物位于：

```text
release\RpaPortable-Engine-<版本>-win-x64.zip
release\RpaPortable-Full-<版本>-win-x64.zip
```

构建每次清理对应目标的 `build/<Target>`、`dist/<Target>` 和 staging，不依赖上次输出。验证命令：

```powershell
.\packaging\verify_package.ps1 -Target Engine -PackagePath .\release\RpaPortable-Engine-1.0.1-win-x64.zip
.\packaging\verify_package.ps1 -Target Full -PackagePath .\release\RpaPortable-Full-1.0.1-win-x64.zip
```

## 4. 发布包目录说明

Full 包解压后的主要结构：

```text
RpaPortable\
├─ app\
│  ├─ RpaEngine.exe
│  ├─ RpaApi.exe
│  └─ _internal\
├─ config\
│  ├─ rpa_engine.json
│  ├─ rpa_engine.example.json
│  ├─ rpa_api.json
│  └─ rpa_api.example.json
├─ generated\
├─ flows\
├─ static\
├─ var\
│  ├─ rpa_engine\logs\
│  └─ rpa_api\
├─ start-api.cmd
├─ status-api.cmd
├─ stop-api.cmd
├─ VERSION
├─ README.md
└─ docs\PACKAGING.md
```

Engine 包不包含 `RpaApi.exe`、API 配置、API 启停脚本和 `var/rpa_api`。Full 包中的两个 EXE 共用一个 `app/_internal`，不要单独移动某个 EXE，也不要拆分或删除 `_internal`。

`config/`、`generated/`、`flows/` 和 `var/` 是可变数据；`app/` 是可替换的程序版本。这个边界是升级和回退的基础。

## 5. 无 Python 目标机首次部署

1. 把所需 ZIP 复制到目标 Windows x64 机器。
2. 解压到当前专用账号可读写的普通目录，例如 `D:\RpaPortable`。目录可以包含空格或中文。
3. 不需要安装 Python、复制源码或创建 `.venv`，也不需要管理员权限。
4. 检查 `config/rpa_engine.json`；Full 包还需检查 `config/rpa_api.json` 的监听地址、端口和允许流程目录。
5. 目标账号必须已登录，并保持交互式桌面会话；锁屏、远程会话断开或切换用户都可能影响桌面自动化。

应用不会配置 Windows 登录，不会创建开机启动项、计划任务或 Windows 服务，也不会修改防火墙。账号登录、自动启动和网络放行如有需要，应由部署方按现有运维规范手工配置。

## 6. RpaEngine 录制、生成和人工回放

双击 `app/RpaEngine.exe` 会打开现有录制工具条，不显示额外控制台。工具条可开始录制、完成并生成、选择历史流程、人工回放和停止回放。

默认录制与生成目录由 `config/rpa_engine.json` 控制：

```json
{
  "generated_dir": "generated",
  "published_flows_dir": "flows",
  "log_dir": "var/rpa_engine/logs",
  "log_retention_days": 15,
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

目标机器无法访问内部 OCR、但允许访问百度 OCR 时，将 `"backend": "wind"` 改为 `"backend": "baidu"` 并填写百度 AK/SK。也可以使用 `RPA_OCR_BACKEND`、`RPA_BAIDU_OCR_API_KEY`、`RPA_BAIDU_OCR_SECRET_KEY`、`RPA_OCR_TIMEOUT` 环境变量覆盖 JSON；内部 Wind 地址可用 `RPA_OCR_URL` 覆盖。配置修改后重启应用程序生效。选择百度后端但凭据为空会启动失败，不会自动回退到 Wind OCR。

百度 `access_token` 仅在进程内存中缓存，进程重启后的第一次 OCR 一定会重新获取。单进程缓存上限为 10 天；若接口返回的 `expires_in` 更短，则按其有效期并提前 5 分钟刷新。百度错误码 110 或 111 表示 token 无效或过期时，会立即刷新 token 并只重试原 OCR 请求一次。图片会发送至外部百度服务，部署前需确认业务数据合规、调用费用、代理和防火墙策略。日志和故障材料不得包含 AK/SK、完整 Token、带 Token 的 URL 或图片 Base64。

一次完整流程包通常包含 `run.py`、可选 `params.json`、`recordings/recording.json`、截图和定位模板。移动或发布时复制整个流程目录，不要只复制 `run.py`。

工具条的停止按钮和回放期间的 `Ctrl+Alt+K` 用于停止当前人工回放。录制的完成/终止仍由录制工具自身处理，不依赖 HTTP API。

## 7. generated 测试与 flows 人工发布

两个目录用途不同：

- `generated/<录制ID>/`：目标机上新录制、生成和调试的测试流程，不会自动成为线上 API 可执行流程。
- `flows/<流程名>/`：经过人工确认后发布给 API 的流程；名称应稳定、可读，例如 `flows/daily_report/`。

推荐发布步骤：

1. 在 `generated` 中人工回放并确认流程和参数行为。
2. 为流程选择业务可读名称。
3. 将整个 `generated/<录制ID>` 目录复制到 `flows/<流程名>`。
4. 检查 `flows/<流程名>/run.py`、`params.json` 和 `recordings/` 是否完整。
5. 通过 API 以 `<流程名>` 提交一次验收任务。

系统不会自动从 generated 发布到 flows，也不会在任务排队时为脚本制作快照。更新已发布流程由运维或流程维护者手工完成。

## 8. RpaApi 启动、状态与停止

Full 包根目录提供三个脚本：

```text
start-api.cmd   启动后台 API 服务
status-api.cmd  显示 PID、URL、版本、当前任务和排队数量
stop-api.cmd    请求优雅停止，超时后只终止身份校验通过的进程树
```

也可直接执行：

```powershell
.\app\RpaApi.exe start --config .\config\rpa_api.json
.\app\RpaApi.exe status --config .\config\rpa_api.json
.\app\RpaApi.exe stop --config .\config\rpa_api.json
```

服务使用 PID、进程创建时间、真实可执行文件路径和随机 token 校验本地实例，不按进程名批量终止，也没有远程 shutdown 接口。重启时，原 running/cancelling 任务变为 `interrupted/SERVICE_RESTARTED`，queued 任务保留并继续按 FIFO 单任务执行。

## 9. API 请求示例

默认地址为 `http://<部署主机IP>:8000`。当前版本没有鉴权，只能用于可信内网，并应由部署方在网络和 Windows 防火墙层限制来源，禁止暴露到互联网。

提交无参数流程：

```powershell
$baseUrl = "http://192.168.1.20:8000"
$job = Invoke-RestMethod -Method Post `
  -Uri "$baseUrl/api/v1/replays" `
  -ContentType "application/json; charset=utf-8" `
  -Body '{"script":"daily_report"}'
```

提交本次任务专用参数：

```powershell
$body = @{
  script = "daily_report"
  params = @(
    @{ stock_code = "688825.SH"; year = 2026 }
  )
} | ConvertTo-Json -Depth 10
$job = Invoke-RestMethod -Method Post `
  -Uri "$baseUrl/api/v1/replays" `
  -ContentType "application/json; charset=utf-8" `
  -Body $body
```

请求中的 params 仅属于这一次任务，不会覆盖或改写流程包原有 `params.json`。流程存在 `params.json` 但请求未传 params 时返回 `PARAMS_REQUIRED`；无参数流程可以省略 params。

查询、日志和取消：

```powershell
Invoke-RestMethod "$baseUrl/api/v1/replays/$($job.job_id)"
Invoke-RestMethod "$baseUrl/api/v1/replays/$($job.job_id)/logs?offset=0&limit=65536"
Invoke-RestMethod -Method Post "$baseUrl/api/v1/replays/$($job.job_id)/cancel"
Invoke-RestMethod "$baseUrl/health"
```

一次创建回放任务的接口请求对应一个任务和一个 job_id。

### 文件上传与静态访问

Full 包默认包含根目录 `static\`。API 配置使用以下三个字段控制文件能力，修改配置后需要重启服务：

```json
{
  "upload_directories": ["static"],
  "download_directories": ["static"],
  "max_upload_size_bytes": 104857600,
  "max_archive_entries": 10000,
  "max_extracted_size_bytes": 1073741824
}
```

上传目录和下载目录列表相互独立。默认单次上传最大 100 MiB；ZIP 最多允许 10000 个条目，实际解压总量最大 1073741824 字节（1 GiB）。同名文件默认返回冲突，不会覆盖：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "$baseUrl/api/v1/files/static/reports/result.xlsx"
```

只有调用方显式指定 `overwrite=true` 才会替换原文件：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\result.xlsx" `
  "$baseUrl/api/v1/files/static/reports/result.xlsx?overwrite=true"
```

`extract` 默认不解压（不传或传 `false`），上传内容按普通单文件保存。批量上传时可传入有效 ZIP，并显式指定 `extract=true`；此时 URL 中的目标路径按目录解释：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\release.zip" `
  "$baseUrl/api/v1/files/static/releases/2026-07?extract=true"
```

解压成功后不保留上传的 ZIP。默认只要任一同名目标文件已存在，整批解压就会失败且不会留下部分文件；传 `overwrite=true` 时只替换 ZIP 中的同名文件，不影响目标目录中的其他文件。接口按压缩文件实际内容识别 ZIP，不以扩展名为准；非 ZIP、加密 ZIP、路径穿越、链接和特殊文件会被拒绝。普通可捕获异常会触发回滚，但进程被强制终止、系统崩溃或断电时不保证跨文件绝对原子性。

下载列表中的目录由 FastAPI 直接挂载，可以使用静态地址访问：

```powershell
Invoke-WebRequest `
  "$baseUrl/static/reports/result.xlsx" `
  -OutFile ".\result.xlsx"
```

文件接口没有鉴权，只允许部署在可信内网，并应通过 Windows 防火墙限制访问来源。

## 10. 任务目录、日志与 15 天保留

API 数据目录默认是 `var/rpa_api`：

```text
var\rpa_api\
├─ jobs.sqlite3
├─ jobs\
│  └─ YYYY-MM-DD\
│     └─ HH-MM-SS__流程名__短UUID\
│        ├─ job.json
│        ├─ replay.log
│        ├─ control.json        运行或取消时可能出现
│        └─ artifacts\         执行产物按需出现
└─ logs\
   └─ api-YYYY-MM-DD.log
```

Engine 日志位于 `var/rpa_engine/logs/engine-YYYY-MM-DD.log`。日志按本地自然日切换，使用严格 UTF-8。任务目录名包含日期、时间、流程名和短 UUID，完整 job_id 保存在 SQLite、`job.json` 和接口响应中。

终态任务和日期日志默认保留 15 天；严格早于“本地日期减 15 天”的内容才会清理。queued/running 不会因年龄被清理。任务 params 在 SQLite 中保持私有，不出现在公共 API、`job.json` 或服务日志里，并随到期任务整行删除。

## 11. 手工升级、数据库备份与回退

升级前：

1. 执行 `stop-api.cmd`，用 `status-api.cmd` 确认服务停止。
2. 备份 `config/`、`generated/`、`flows/` 和整个 `var/`，至少保存 `var/rpa_api/jobs.sqlite3`。
3. 记录当前 `VERSION` 和旧发布 ZIP 的 SHA256。
4. 从新 ZIP 中替换 `app/`、根目录 CMD、`VERSION`、`README.md` 和 `docs/`。
5. 不覆盖现有业务配置和运行数据；如配置示例新增字段，人工合并到实际 JSON。
6. 启动服务并执行 status、health 和一个安全流程验收。

回退时先停止服务，再恢复旧 `app/`、CMD、`VERSION` 和对应配置备份，然后启动验证。不要在 API 运行时直接复制 SQLite 文件。数据库结构发生版本变化时，应同时遵循该版本发布说明，不要只回退 EXE。

## 12. 干净 Windows x64 验收清单

正式发布前，在没有 Python、源码和 `.venv` 的干净 Windows x64 机器执行：

- [ ] 解压 Full ZIP 到包含空格和中文的用户可写目录。
- [ ] 双击 `RpaEngine.exe`，确认只保留工具条并可正常退出。
- [ ] 录制一个安全操作，确认 generated 中生成完整流程包。
- [ ] 从工具条人工回放成功。
- [ ] 将完整流程包复制到可读的 `flows/<流程名>`。
- [ ] 启动 API，从另一台可信内网机器按流程名提交、查询和读取日志，再停止服务。
- [ ] 同时准备一个 running 和一个 queued，停止并重启后确认前者 interrupted、后者继续执行。
- [ ] 检查可读任务目录、`job.json`、replay.log 和日期服务日志。
- [ ] 模拟替换 app，确认 config、generated、flows 和 var 保留。
- [ ] 记录目标 OS 版本、ZIP SHA256、杀毒提示和验收结果。

仓库自动验证覆盖包结构、Engine no-op 回放和 Full API 生命周期，但不能代替真实桌面、真实业务软件和跨机器网络验收。

## 13. 杀毒软件、DLL、OCR、端口与路径排障

- 杀毒软件：新 EXE、OpenBLAS、OpenCV、Tcl/Tk 或 UIAutomation DLL 可能触发扫描。先核对 ZIP SHA256 和来源；按组织安全流程申请白名单，不要直接关闭防护。构建/验证脚本遇到短暂锁会重试，持续锁定会明确失败。
- DLL：不要拆散 `app/_internal`。若提示缺 DLL，重新解压完整 ZIP，并用 `verify_package.ps1` 检查；确认系统为 Windows x64。
- OCR：先确认 `config/rpa_engine.json` 的 backend。Wind 后端检查 `RPA_OCR_URL`；百度后端检查 `RPA_BAIDU_OCR_API_KEY`、`RPA_BAIDU_OCR_SECRET_KEY`、代理/防火墙和目标机器 HTTPS 连通性。百度 110/111 会自动刷新 token 一次，其他业务错误不会自动回退。OCR 不可用时可先保留录制，后续 enrich 并重新 generate。
- 端口：确认 `config/rpa_api.json` 的 host/port 未被占用。可用 `Get-NetTCPConnection -LocalPort 8000` 排查。防火墙放行由部署方手工完成，程序不会修改规则。
- 路径：配置相对路径以便携包根目录为基准。API 请求的绝对/相对脚本最终必须位于 `allowed_script_roots`；推荐只允许 flows。移动流程时复制整个目录。
- 桌面：确认专用账号处于交互式登录状态，分辨率、DPI、主题和目标窗口状态符合录制条件。

详细设计见 [便携打包与分发设计](superpowers/specs/2026-07-17-rpa-portable-packaging-distribution-design.md)。
