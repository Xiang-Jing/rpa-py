# RPA 绿色打包与分发设计

## 1. 背景

当前项目已经具备桌面操作录制、脚本生成、人工回放，以及基于 FastAPI 的异步单任务队列回放能力。开发环境通过项目源码和 venv 运行，不适合直接复制到目标机器。

本设计将录制、生成、回放和 Web 服务打包为普通用户可直接使用的 Windows 绿色程序。目标机器不需要安装 Python、不需要复制项目源码或 venv，也不要求管理员权限。

目标机器已经具备可交互的 Windows 登录会话。账号保持登录、自启动、计划任务和 Windows 服务均属于部署环境职责，不由程序创建或管理。

## 2. 目标

1. 产出解压即用的 Windows x64 ZIP 包。
2. 使用通用、与具体业务品牌无关的程序名称。
3. 在同一个 app 目录中提供 RpaApi.exe 和 RpaEngine.exe，并共享运行依赖。
4. 目标机器同时支持录制、脚本生成、人工回放和 API 队列回放。
5. 录制草稿与已发布流程分开保存。
6. 配置、流程、日志和任务数据均放在 app 目录之外，升级程序时不覆盖。
7. 提供本地启动、停止和状态检查脚本。
8. 任务目录可由人工直接识别执行日期、流程和任务。
9. 任务与日志默认保留 15 天。
10. 形成可重复执行的打包脚本和完整打包说明。

## 3. 非目标

- 不制作需要管理员权限的 MSI 或安装程序。
- 不实现开机自启、登录后启动、计划任务或 Windows 服务。
- 不实现自动更新器。
- 不增加 API 鉴权。
- 不提供远程关闭 Web 服务的接口。
- 不提供流程上传、修改或删除接口。
- 不自动把 generated 中的测试流程发布到 flows。
- 不保存不可变流程快照，也不处理同一路径脚本被覆盖后的历史版本追溯。
- 不实现多执行节点或分布式队列。

## 4. 方案比较与决策

### 4.1 选定方案：一个 onedir 产物中的两个 EXE

采用 PyInstaller onedir 多程序构建：

~~~text
app\
├─ RpaApi.exe
├─ RpaEngine.exe
└─ _internal\
~~~

两个 EXE 共用 Python 运行时、自动化、OCR、图像和 Web 依赖。RpaApi.exe 负责 HTTP、队列和任务管理；RpaEngine.exe 负责桌面 RPA 能力。

该方案启动速度快、依赖只保存一份，并且比单文件 EXE 更容易排查缺失 DLL、动态导入和数据文件问题。

### 4.2 未采用：两个独立 onedir 包

独立包便于分别升级，但会重复 Python 和大型自动化依赖，并容易出现 API 与执行引擎版本不一致。

### 4.3 未采用：两个 onefile EXE

单文件 EXE 外观简洁，但启动时需要解压到临时目录。API 会为每个任务启动 RpaEngine.exe，重复解压会增加任务启动时间，也会增加临时文件和杀毒软件扫描问题。

## 5. 程序边界

### 5.1 RpaEngine.exe

RpaEngine.exe 是桌面 RPA 能力入口：

- 无参数双击时打开现有录制工具条界面。
- 录制完成后生成流程草稿。
- 支持从 recording.json 生成回放脚本。
- 支持人工回放。
- 支持由 RpaApi.exe 调用的内部 run-job 模式。

RpaEngine.exe 作为 GUI 程序启动时不额外保留黑色控制台窗口。进入内部任务执行模式后，程序先把标准输出和标准错误重定向到本任务 replay.log，再加载外部 run.py，保证脚本打印和异常堆栈可查询。

内部调用接口概念如下：

~~~powershell
RpaEngine.exe run-job --script <run.py> --job-dir <任务目录>
~~~

请求参数继续通过标准输入传入，不写入或覆盖流程目录中的 params.json。

### 5.2 RpaApi.exe

RpaApi.exe 负责：

- 启动 FastAPI 服务。
- 校验脚本路径和单次请求参数。
- 创建、查询、取消任务。
- 使用 SQLite 保存任务状态。
- 维护 FIFO 单执行任务队列。
- 启动同目录的 RpaEngine.exe 执行任务。
- 管理服务日志、任务日志和 15 天清理。

打包后不再使用 sys.executable -m rpa_api.runner，因为冻结程序中的 sys.executable 指向当前 EXE，而不是可执行任意 Python 模块的 python.exe。

## 6. 最终绿色包结构

完整包结构如下：

~~~text
RpaPortable\
├─ app\
│  ├─ RpaApi.exe
│  ├─ RpaEngine.exe
│  └─ _internal\
├─ config\
│  ├─ rpa_api.example.json
│  ├─ rpa_api.json
│  ├─ rpa_engine.example.json
│  └─ rpa_engine.json
├─ generated\
├─ flows\
├─ var\
│  ├─ rpa_api\
│  │  ├─ jobs.sqlite3
│  │  ├─ api.instance.json
│  │  ├─ jobs\
│  │  └─ logs\
│  └─ rpa_engine\
│     └─ logs\
├─ start-api.cmd
├─ stop-api.cmd
├─ status-api.cmd
├─ VERSION
└─ README.md
~~~

config 中的正式 JSON、generated、flows 和 var 都是用户数据。升级时不得覆盖或删除。

相对路径始终以 RpaPortable 根目录为基准，不以当前命令行工作目录为基准。整个绿色目录移动到其他普通用户可写位置后仍应运行。配置同时支持绝对路径。

## 7. 流程生命周期

### 7.1 草稿区

双击 RpaEngine.exe 打开工具条并完成录制后，产物写入：

~~~text
generated\<录制时间>\
├─ run.py
├─ params.json            # 仅参数化流程存在
└─ recordings\
   ├─ recording.json
   └─ 图像、OCR 与定位资源
~~~

generated 表示流程仍处于录制、生成和人工测试阶段。RpaApi.exe 默认不允许执行该目录。

### 7.2 发布区

第一版通过人工复制完成发布：

~~~text
generated\20260717_094012
    → flows\daily_report
~~~

复制的是整个流程目录，不能只复制 run.py，否则相对引用的 recording.json 和图像资源会丢失。

flows 表示已确认、允许 API 执行的流程。API 默认根目录为 flows。调用方只传 daily_report 时，服务解析为 flows\daily_report\run.py。

如测试环境确需通过 API 执行 generated，必须在 allowed_script_roots 中显式加入 generated；正式环境不建议这样配置。

## 8. 配置

### 8.1 rpa_api.json

~~~json
{
  "host": "0.0.0.0",
  "port": 8000,
  "default_script_root": "flows",
  "allowed_script_roots": [
    "flows"
  ],
  "engine_executable": "app/RpaEngine.exe",
  "data_dir": "var/rpa_api",
  "cancel_grace_seconds": 5,
  "shutdown_grace_seconds": 15,
  "job_timeout_seconds": 3600,
  "max_queue_size": 100,
  "max_params_rows": 1000,
  "job_retention_days": 15,
  "log_retention_days": 15
}
~~~

allowed_script_roots 是列表，元素可以是绿色包根目录下的相对路径，也可以是绝对路径。例如：

~~~json
{
  "allowed_script_roots": [
    "flows",
    "generated",
    "D:\\SharedRpaFlows"
  ]
}
~~~

### 8.2 rpa_engine.json

~~~json
{
  "generated_dir": "generated",
  "published_flows_dir": "flows",
  "log_dir": "var/rpa_engine/logs",
  "log_retention_days": 15
}
~~~

API 与引擎配置分开，避免 Web 队列设置影响录制工具，也避免录制目录设置意外扩大 API 允许执行范围。

发布包保存 example 文件。首次启动时，如果正式配置不存在，则复制对应 example；如果正式配置已经存在，绝不覆盖。新版本新增但用户配置缺失的可选字段使用程序默认值，并在升级说明中列出。

修改配置后重启对应程序生效，不需要重新打包。

## 9. API 任务执行

### 9.1 任务定义

一次创建回放的 POST 请求对应一个任务。查询状态、查询日志、取消任务和列出任务不会创建新任务。

params 为对象数组时，所有参数行仍属于同一个任务，由同一个 RpaEngine.exe 子进程顺序执行，共用任务状态和 replay.log。任意参数行失败时整个任务失败；终止任务会阻止剩余参数行继续执行。

调用方重复发送两次创建请求会生成两个不同任务。本设计不增加幂等键。

### 9.2 参数规则

- 流程存在 params.json 时，请求必须传入 params，否则创建请求直接返回错误。
- 流程不存在 params.json 时，允许不传 params，并调用 run()。
- params 只通过子进程标准输入传递。
- 不创建临时 params.json，也不修改原流程的 params.json。
- 完整参数可以保存在 SQLite 任务记录中，但不写入服务级普通日志。
- 任务记录超过 15 天后，参数随任务记录一并删除。

### 9.3 任务目录

任务目录采用：

~~~text
jobs\<日期>\<时间>__<流程名>__<短UUID>\
~~~

示例：

~~~text
var\rpa_api\jobs\
└─ 2026-07-17\
   └─ 15-20-30__daily_report__e648cf89\
      ├─ job.json
      ├─ control.json
      ├─ replay.log
      └─ artifacts\
~~~

流程名优先取请求中流程目录的名称。输入为具体 run.py 时，默认取父目录名称。用于目录名的流程名必须替换 Windows 非法字符并限制长度。短 UUID 用于人工识别，完整 UUID 仍是 API 和数据库中的权威任务 ID。

job.json 至少包含：

~~~json
{
  "job_id": "e648cf89-31dc-423a-90a3-5a28ae1db58a",
  "flow_name": "daily_report",
  "requested_script": "daily_report",
  "resolved_script_path": "D:\\RpaPortable\\flows\\daily_report\\run.py",
  "engine_version": "1.0.0",
  "created_at": "2026-07-17T15:20:30+08:00"
}
~~~

本设计只增强目录可读性，不复制或冻结脚本版本。排查时通过 job.json 和 replay.log 确认任务对应的脚本路径。

control.json 用于 API 与执行进程间传递停止信号。replay.log 保存本任务的脚本输出和异常。artifacts 是可选的任务产物目录，可通过 RPA_JOB_DIR 和 RPA_ARTIFACTS_DIR 环境变量提供给脚本；没有产物时可以不创建。

replay.log 开头写入任务 ID、流程名、解析后的脚本路径、引擎版本和开始时间。

## 10. 日志与清理

### 10.1 按日期日志

服务日志：

~~~text
var\rpa_api\logs\
├─ api-2026-07-17.log
└─ api-2026-07-18.log
~~~

录制与人工操作日志：

~~~text
var\rpa_engine\logs\
├─ engine-2026-07-17.log
└─ engine-2026-07-18.log
~~~

按目标机器本地时间在每日零点切换文件。同一天重启程序继续追加当天文件。

api 日志记录服务启停、请求摘要、入队、状态变化、数据库异常和清理异常，不记录完整 params。任务回放的标准输出与错误只进入本任务 replay.log。

### 10.2 15 天保留

服务启动时以及运行期间每日执行一次清理：

- 删除结束超过 15 天的数据库任务记录。
- 删除对应任务目录。
- 删除超过 15 天的 API 和 Engine 日期日志。
- 删除空的任务日期目录。
- 不删除 queued、running 或 cancelling 任务。
- 不自动清理 generated 和 flows。
- 清理失败写日志，但不阻止服务启动或回放。

SQLite WAL 模式运行期间可能出现 jobs.sqlite3-wal 和 jobs.sqlite3-shm。这些是正常运行文件，服务运行时不得单独删除或复制。

## 11. 服务启动、停止和状态

### 11.1 start-api.cmd

- 普通用户双击即可后台启动。
- 固定使用同一绿色包中的 app\RpaApi.exe 和 config\rpa_api.json。
- 启动前检查已有实例，防止重复启动两个队列。
- 成功后写入 api.instance.json。
- 端口占用、配置错误或启动失败时显示清晰错误，避免窗口一闪而过。

api.instance.json 包含 PID、启动时间、版本、监听地址和端口。

### 11.2 stop-api.cmd

stop-api.cmd 调用本地的 RpaApi.exe stop 控制模式，不暴露远程 shutdown API，也不直接根据一个可能过期的 PID 随意杀进程。

停止过程：

1. 停止接收新请求。
2. 向当前任务发送停止信号。
3. 当前任务标记为 interrupted。
4. 保留 queued 任务。
5. 刷新数据库和日志。
6. 在关闭宽限时间内退出；超时后只强制结束已经验证属于本实例的进程树。

服务下次启动后继续执行原 queued 任务。

### 11.3 status-api.cmd

status-api.cmd 显示：

- 服务是否运行。
- PID、地址、端口、启动时间和版本。
- 当前任务 ID。
- 排队任务数量。

实例文件过期且进程不存在时，显示服务未运行并安全清理失效状态。

## 12. 构建目标

### 12.1 Engine

~~~powershell
.\build.ps1 -Target Engine
~~~

产物命名：

~~~text
RpaPortable-Engine-1.0.0-win-x64.zip
~~~

包含 RpaEngine.exe、其依赖、引擎配置示例、generated、flows、var\rpa_engine、VERSION 和引擎使用说明。不包含 FastAPI、SQLite 任务服务和 API 启停脚本。

### 12.2 Full

~~~powershell
.\build.ps1 -Target Full
~~~

产物命名：

~~~text
RpaPortable-Full-1.0.0-win-x64.zip
~~~

包含 RpaEngine.exe、RpaApi.exe、共享依赖、两份配置、完整目录、启停脚本和完整说明。

不提供缺少 RpaEngine.exe 的 API 包。API 回放依赖执行引擎，将两个程序一起发布可以避免版本错配。

### 12.3 构建要求

- 使用项目当前 venv 中固定的依赖构建。
- 使用受版本控制的 PyInstaller spec 和 build.ps1。
- 构建目标固定为 Windows x64。
- 显式收集 pywin32、UI 自动化、OCR、OpenCV、图像模板及其他动态导入或数据文件。
- 构建目录和最终产物目录不进入 Git。
- 每次构建生成 VERSION，包含版本、构建日期、平台和源码提交。
- 所有文本文件使用 UTF-8 无 BOM。

## 13. 分发与升级

### 13.1 首次分发

目标机器无需 Python、源码或 venv。用户将 ZIP 解压到普通用户有读写权限的目录，按需修改配置，然后双击 RpaEngine.exe 或 start-api.cmd。

不要把绿色包放入普通用户无法写入的 Program Files，因为 generated、config 和 var 需要写权限。

### 13.2 手工升级

第一版不实现自动更新：

1. 执行 stop-api.cmd。
2. 关闭录制工具条和人工回放进程。
3. 备份当前 app 和 jobs.sqlite3。
4. 使用新版本完整替换 app。
5. 更新根目录 CMD、VERSION、README 和 example 配置。
6. 保留 config 中的正式配置、generated、flows 和 var。
7. 运行 start-api.cmd 与 status-api.cmd。
8. 执行一次录制、人工回放和 API 回放冒烟验证。

数据库结构变化时，新版本启动执行向前迁移。迁移前备份 jobs.sqlite3。设计不提供自动降级；回退时恢复旧 app 和迁移前数据库备份。

## 14. 错误处理与恢复

- 脚本不在允许根目录：拒绝请求，不创建任务。
- 相对路径、绝对目录和 run.py 都先解析为真实绝对路径，再检查允许范围。
- 通过父目录跳转、符号链接或目录联接逃逸允许根目录：拒绝请求。
- 参数化脚本未传 params：拒绝请求。
- RpaEngine.exe 缺失或不可执行：启动检查失败并记录明确路径。
- 队列已满：返回 HTTP 429。
- 执行进程异常：任务标记 failed，退出码和堆栈进入任务记录及 replay.log。
- 用户取消运行任务：先写 control.json，宽限时间后仍未退出则终止已验证的进程树。
- API 异常退出后重启：原 running 和 cancelling 任务标记 interrupted，queued 任务继续排队。
- 日志或过期数据清理失败：记录异常，不阻断主要能力。

## 15. 安全边界

- API 可监听 0.0.0.0 供局域网机器访问。
- 第一版无身份认证，因此只能部署在受信网络。
- Windows 防火墙和来源网段限制由部署环境负责，程序不修改系统防火墙。
- allowed_script_roots 是代码执行边界，默认仅 flows。
- 只允许部署可信流程包；run.py 本质上可以执行任意本机代码。
- 不提供脚本远程上传、编辑、删除和服务远程关闭能力。
- 服务日志不写完整参数。
- 参数随任务数据库记录保留 15 天。

## 16. 验收标准

构建产物必须在没有安装 Python、没有项目源码和 venv 的干净 Windows x64 机器上验证：

1. ZIP 可解压到普通用户可写目录并运行。
2. 安装路径含中文和空格时仍可运行。
3. 双击 RpaEngine.exe 只打开录制工具条，不出现持续黑色控制台窗口。
4. 能完成录制，并在 generated 下产生完整流程目录。
5. 能生成脚本和人工回放。
6. 人工复制到 flows 后，API 能按流程目录名称创建任务。
7. 绝对路径和相对路径按允许目录配置工作。
8. 单执行任务队列按 FIFO 处理多个请求。
9. 请求 params 不修改原始 params.json。
10. 无 params.json 的脚本可无参数执行。
11. 缺少必需 params 时返回清晰错误。
12. 每个任务目录可以从名称直接看出日期、时间和流程。
13. job.json、replay.log 与 SQLite 中的任务对应一致。
14. start-api.cmd、status-api.cmd 和 stop-api.cmd 正常工作。
15. 停止服务时当前任务变为 interrupted，queued 任务重启后继续。
16. API 和 Engine 日志按日期生成，中文无乱码。
17. 已结束任务和日期日志超过 15 天后正确清理。
18. 替换 app 升级后，正式配置、generated、flows 和 var 不丢失。
19. Engine 和 Full 两种 ZIP 都能从空目录部署。
20. 构建产物不依赖构建机上的 Python、venv 或项目绝对路径。

## 17. 打包说明文档要求

实现阶段除代码和构建脚本外，还必须交付一份面向维护者和部署者的打包说明，至少覆盖：

- 构建机要求与 venv 使用。
- Engine 和 Full 构建命令。
- PyInstaller spec、隐藏导入和数据文件说明。
- 最终目录与每类产物解释。
- 首次部署与配置。
- 录制、测试、人工发布和 API 回放。
- 服务启动、状态检查与停止。
- 日志、任务目录和 15 天清理。
- 程序升级、数据库迁移和回退。
- 干净机器验收清单。
- 杀毒软件误报、缺 DLL、OCR 或图像依赖、端口占用和路径问题排障。

## 18. 实现影响

实现本设计至少涉及：

- 新增 PyInstaller spec 和 build.ps1。
- 新增 RpaEngine.exe 的冻结入口和内部 run-job 模式。
- 修改 API 执行器，使其调用同目录或配置指定的 RpaEngine.exe。
- 新增绿色包根目录解析。
- 拆分 API 与 Engine 配置。
- 调整录制输出到可配置 generated。
- 调整 API 默认执行根为 flows。
- 新增可读任务目录和 job.json。
- 新增按日期日志与 15 天清理。
- 新增 API 本地实例控制及启停状态脚本。
- 新增版本信息、构建目标、升级逻辑和测试。
- 更新 README，并新增打包说明。

上述变化应保持源码开发模式可用。开发环境仍可使用当前 venv 运行模块，冻结入口只是新的分发入口。

## 19. 参考资料

- PyInstaller Operating Mode: https://pyinstaller.org/en/stable/operating-mode.html
- PyInstaller Run-time Information: https://pyinstaller.org/en/stable/runtime-information.html
- PyInstaller Spec Files: https://pyinstaller.org/en/latest/spec-files.html
- Microsoft Interactive Services: https://learn.microsoft.com/en-us/windows/win32/services/interactive-services
