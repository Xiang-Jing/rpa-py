# FastAPI RPA 异步回放服务设计

## 1. 背景与目标

当前项目可以录制桌面操作并在 `generated/<session_id>/` 下生成回放包，但尚不能通过 HTTP 接口提交和管理回放。回放脚本存在两类：

- 参数化脚本：通常包含 `run_once(**kwargs)`、`run()` 和同目录 `params.json`。
- 无参数脚本：通常只包含 `run()`，同目录不存在 `params.json`。

本设计新增一个与 `rpa/` 同级的 `rpa_api/` 包，通过 FastAPI 提供异步任务接口。调用方可以传入 session ID、相对路径、绝对目录或具体 `run.py`，并可为单次任务传入与 `params.json` 相同形态的参数。

目标如下：

1. HTTP 请求立即返回任务 ID，调用方通过后续接口查询状态和日志。
2. 同一时刻只运行一个桌面回放，其他任务按 FIFO 排队。
3. 请求参数只对本次任务生效，绝不覆盖或临时改写生成包内的 `params.json`。
4. 支持无 `params.json` 的无参数脚本。
5. 支持绝对路径和相对路径，同时限制脚本必须位于配置的允许根目录列表内。
6. 使用 SQLite 保存任务状态，服务重启后仍能查询历史结果。
7. 支持取消排队任务、停止运行任务、超时终止和独立日志查询。
8. 服务和回放子进程均使用项目现有 `.venv` 虚拟环境。

## 2. 范围与非目标

### 2.1 本次范围

- FastAPI 应用与启动入口。
- JSON 配置加载和校验。
- 脚本路径解析、安全校验和静态入口检查。
- SQLite 任务仓库。
- 单工作线程 FIFO 调度器。
- 独立子进程执行适配器。
- 创建、查询、列表、日志、取消和健康检查接口。
- 单元测试、接口测试、子进程集成测试和使用文档。

### 2.2 非目标

- 不提供用户、角色或 API Key 鉴权。
- 不提供跨主机分布式队列或多执行节点调度。
- 不提供 Web 管理页面。
- 不修改录制流程和桌面定位策略。
- 不自动重试失败或被服务重启中断的桌面任务，避免重复操作产生业务副作用。
- 不在自动化测试中启动真实 Wind 或执行真实鼠标键盘回放。

## 3. 方案比较与决策

### 3.1 工程目录

采用与 `rpa/` 同级的 `rpa_api/`：

```text
rpa-py/
├─ rpa/                         # 现有录制、生成、回放核心
├─ rpa_api/                     # FastAPI 与任务调度
│  ├─ __init__.py
│  ├─ __main__.py
│  ├─ app.py
│  ├─ config.py
│  ├─ errors.py
│  ├─ models.py
│  ├─ path_resolver.py
│  ├─ repository.py
│  ├─ scheduler.py
│  ├─ executor.py
│  └─ runner.py
├─ config/
│  └─ rpa_api.json
├─ tests/
│  └─ api/
├─ var/                         # 运行时产生，加入 .gitignore
│  └─ rpa_api/
└─ requirements.txt
```

这样 FastAPI、SQLite 和任务调度只单向依赖现有 RPA 核心，`rpa/` 不反向依赖 Web 服务。没有采用 `rpa/api/`，因为它会把部署入口和持久化逻辑混入核心包；也没有采用根目录单文件 `api.py`，因为队列、取消和持久化职责无法长期维持清晰边界。

### 3.2 参数执行方式

采用独立子进程加载脚本并直接调用入口：

- 请求带 `params` 时，调用目标模块的 `run_once(**row)`。
- 请求不带 `params` 且脚本不需要参数时，调用 `run()`。
- 不调用参数化脚本原有的 `run()`，避免它读取原目录中的 `params.json`。

没有采用复制完整生成包并写临时 `params.json`，因为录制图片可能较多且复制会增加路径兼容成本；没有要求所有脚本支持参数文件环境变量，因为这会破坏旧脚本的即用兼容性。

## 4. 配置

配置文件固定为项目根目录下的 `config/rpa_api.json`。配置中的相对路径均以项目根目录为基准，修改后重启服务生效。

初始配置：

```json
{
  "host": "0.0.0.0",
  "port": 8000,
  "default_generated_root": "generated",
  "allowed_script_roots": [
    "generated"
  ],
  "data_dir": "var/rpa_api",
  "cancel_grace_seconds": 5,
  "job_timeout_seconds": 3600,
  "max_queue_size": 100,
  "max_params_rows": 1000
}
```

约束：

- `host` 非空，`port` 范围为 1 到 65535。
- `default_generated_root` 必须位于 `allowed_script_roots` 的某个根目录内。
- `allowed_script_roots` 是非空列表，启动时解析为规范化绝对路径。
- `cancel_grace_seconds` 大于 0。
- `job_timeout_seconds` 大于 0；达到后任务进入取消流程。
- `max_queue_size` 和 `max_params_rows` 大于 0。
- `data_dir` 不放在 `generated/` 内，避免与录制包混合。

服务通过项目虚拟环境启动：

```powershell
.\.venv\Scripts\python.exe -m rpa_api
```

`rpa_api.__main__` 加载配置并启动 Uvicorn。调度器使用 `sys.executable` 创建回放子进程，从而保证服务和回放使用同一个 Python 虚拟环境。`requirements.txt` 增加 `fastapi` 和 `uvicorn`。

## 5. 请求契约与路径解析

### 5.1 创建请求

```json
{
  "script": "20260717_100005",
  "params": [
    {
      "stock_code": "688825.SH",
      "pick_1": "整，.代码/名称/简拼/功能",
      "pick_2": "十大股东明细"
    }
  ]
}
```

- `script` 为必填非空字符串。
- `params` 可省略，可为一个 JSON 对象，也可为非空对象数组。
- 单个对象归一化为只包含一行的数组。
- 参数数组长度不得超过 `max_params_rows`。
- 每一行必须是 JSON 对象；空数组不表示无参数，而是 `INVALID_PARAMS`。

### 5.2 路径形式

以下形式均受支持：

1. 裸 session ID，例如 `20260717_100005`：解析为 `<default_generated_root>/20260717_100005/run.py`。
2. 相对路径，例如 `generated/20260717_100005`：以项目根目录解析，目录自动追加 `run.py`。
3. 绝对目录，例如 `D:\git\rpa-py\generated\20260717_100005`：目录自动追加 `run.py`。
4. 直接脚本路径，例如 `D:\git\rpa-py\generated\20260717_100005\run.py`：使用该文件。

只有单个、不含目录分隔符且不是 `.py` 文件名的输入被视为裸 session ID，避免相对路径解析歧义。

### 5.3 安全校验

路径在入队前和真正执行前各校验一次：

1. 解析为真实绝对路径。
2. 文件必须存在、是普通文件且扩展名为 `.py`。
3. 解析后的文件必须位于至少一个 `allowed_script_roots` 内。
4. 使用解析后的真实路径做包含关系判断，阻止 `..` 和目录链接逃逸。
5. 执行前再次解析并校验，防止排队期间文件被删除、移动或替换为越界链接。

首版允许调用允许目录内任意符合入口契约的 `.py` 文件。由于接口具备执行 Python 和控制桌面的能力，服务只能部署在可信内网，并应通过主机防火墙限制可访问来源。

### 5.4 静态入口检查

入队前通过 Python AST 读取顶层函数定义，不 import、不执行脚本：

- 同目录存在 `params.json` 时，脚本被视为需要请求参数；未传 `params` 返回 `PARAMS_REQUIRED`。
- 请求传入 `params` 时，脚本必须定义顶层 `run_once`，否则返回 `PARAMS_NOT_SUPPORTED`。
- 请求未传 `params` 且同目录不存在 `params.json` 时，脚本必须定义顶层 `run`，否则返回 `SCRIPT_ENTRYPOINT_MISSING`。
- 请求传入 `params` 时仍要求每行必须能在子进程中绑定到 `run_once` 签名；绑定失败返回任务失败，并指出参数行号和缺少或多余的字段。AST 检查只判断入口存在，实际签名由子进程中的 `inspect.signature(...).bind(**row)` 校验。

目录中没有 `params.json` 并不禁止调用方传入参数；只要脚本提供 `run_once` 就可以执行。目录中存在 `params.json` 时，原文件只作为“该脚本需要参数”的契约标志，其内容不会被 API 读取或执行。

## 6. API 设计

所有业务接口使用前缀 `/api/v1`。

### 6.1 创建回放

`POST /api/v1/replays`

- 校验请求、脚本路径、允许根目录和脚本入口。
- 当当前 `queued` 数量达到 `max_queue_size` 时返回 HTTP 429 和 `QUEUE_FULL`。
- 成功时写入 SQLite 并返回 HTTP 202。

响应示例：

```json
{
  "job_id": "550e8400-e29b-41d4-a716-446655440000",
  "status": "queued",
  "queue_position": 2,
  "created_at": "2026-07-17T10:30:00+08:00"
}
```

`job_id` 使用标准库生成的 UUID v4 字符串，不新增任务 ID 第三方依赖。

### 6.2 查询单个任务

`GET /api/v1/replays/{job_id}`

返回任务 ID、状态、脚本真实路径、动态排队位置、创建/开始/结束时间、退出码、错误码和错误摘要。不会回显请求参数。

### 6.3 查询任务列表

`GET /api/v1/replays?status=failed&offset=0&limit=50`

- `status` 可省略。
- `offset` 默认为 0。
- `limit` 默认为 50，最大 200。
- 按创建时间倒序返回。

### 6.4 查询日志

`GET /api/v1/replays/{job_id}/logs?offset=0&limit=65536`

- `offset` 是 UTF-8 日志文件的字节偏移量。
- `limit` 默认 65536，最大 1048576。
- 响应包含本次文本、下一偏移量和是否到达文件末尾。
- 读取器不得在 UTF-8 多字节字符中间截断；必要时向后读取至当前字符结束，并以实际消费的字节位置作为下一偏移量。
- 日志不存在但任务存在时返回空文本，不视为任务不存在。

### 6.5 取消任务

`POST /api/v1/replays/{job_id}/cancel`

- `queued`：在事务中直接转为 `cancelled`，工作线程领取时会跳过。
- `running`：转为 `cancelling`，向任务专属 `control.json` 写入停止信号。
- `cancelling`：幂等返回当前状态。
- 终态任务：返回 HTTP 409 和 `JOB_ALREADY_FINISHED`。

### 6.6 健康检查

`GET /health`

检查配置已加载、SQLite 可读写且调度线程存活。全部正常返回 HTTP 200；任一关键检查失败返回 HTTP 503，并列出失败组件。

## 7. 状态机与持久化

任务状态：

```text
queued ───────→ running ───────→ succeeded
  │               │  └────────→ failed
  │               └───────────→ cancelling ─→ cancelled
  └───────────────────────────→ cancelled

queued / running / cancelling ─→ interrupted（服务重启恢复）
```

SQLite 数据库路径为 `<data_dir>/jobs.sqlite3`，启用 WAL、foreign keys 和 busy timeout。单张 `replay_jobs` 表至少包含：

- `id`：文本主键。
- `script_path`：入队时解析的绝对脚本路径。
- `status`：受约束的状态文本。
- `params_json`：仅等待和执行期间保存的规范化参数；终态后清空。
- `created_at`、`started_at`、`finished_at`。
- `exit_code`。
- `error_code`、`error_message`。
- `log_path`、`control_path`。
- `cancel_requested_at`。

并发规则：

- 每个 FastAPI 请求使用独立数据库事务。
- 创建任务和检查队列容量在同一写事务中完成。
- 单调度线程在写事务中原子领取创建时间最早的 `queued` 任务并更新为 `running`。
- 排队位置按当前任务之前仍为 `queued` 的任务数量动态计算，不作为固定字段保存。
- 单工作线程确保同一时刻最多一个任务为 `running` 或 `cancelling`。

服务启动时，将遗留的 `queued`、`running` 和 `cancelling` 统一标记为 `interrupted`，错误码设为 `SERVICE_RESTARTED`，并清空 `params_json`。服务不会自动重放它们。

## 8. 子进程执行与隔离

每个任务建立独立目录：

```text
<data_dir>/jobs/<job_id>/
├─ replay.log
└─ control.json
```

执行步骤：

1. 调度器重新校验目标路径和入口契约。
2. 创建任务目录及初始 `control.json`，内容为 `{"paused": false, "stop": false}`。
3. 使用 `sys.executable -m rpa_api.runner <script_path>` 创建独立子进程。
4. 子进程工作目录为项目根目录；环境变量 `RPA_CONTROL_FILE` 指向任务专属控制文件，并设置 `PYTHONUTF8=1`、`PYTHONIOENCODING=utf-8`。
5. 规范化后的参数 JSON 通过子进程标准输入传递，不写入命令行、环境变量、日志或原脚本目录。
6. stdout 和 stderr 合并写入任务专属 `replay.log`。
7. `runner` 使用 `importlib.util.spec_from_file_location` 加载目标文件；`__file__` 保持原脚本路径，且不会触发 `if __name__ == "__main__"`。
8. 有参数时，逐行用 `inspect.signature(run_once).bind(**row)` 校验并调用 `run_once(**row)`；任一行失败即终止后续参数行，异常包含失败行号。
9. 无参数时调用 `run()`。
10. 子进程退出后，调度器根据退出码和取消标记写入终态，清空数据库中的 `params_json`，再领取下一个任务。

任务的参数、控制文件、日志文件和进程句柄均按 `job_id` 关联，不能使用进程级全局“当前参数”或共享控制文件。即使多个客户端同时提交请求，各任务也不会发生参数串用、文件覆盖或停止信号错位。

## 9. 取消、超时与进程退出

- 排队取消不启动子进程。
- 运行取消先写任务专属控制文件。现有 `rpa.runtime.Bot` 会在动作、等待和定位轮询边界检查 `RPA_CONTROL_FILE` 并抛出停止异常。
- 调度器在 `cancel_grace_seconds` 内等待子进程自行退出。
- 超过宽限期后终止该任务的子进程树，防止脚本自行派生的子进程残留。
- Windows 上创建独立进程组，并使用可测试的进程树终止封装；只针对记录在当前任务中的 PID，不使用进程名批量终止。
- 达到 `job_timeout_seconds` 时，将错误码记为 `JOB_TIMEOUT`，走同一停止和强制终止流程，最终状态为 `failed`，而不是 `cancelled`。
- 调用方取消后最终状态为 `cancelled`；即使子进程因停止异常返回非零退出码，也不改记为 `failed`。

## 10. 错误模型

HTTP 错误统一返回：

```json
{
  "error": {
    "code": "PARAMS_REQUIRED",
    "message": "该脚本需要 params，请在请求体中传入",
    "details": {}
  }
}
```

主要错误码：

| HTTP | 错误码 | 含义 |
|---|---|---|
| 400 | `INVALID_PARAMS` | 参数不是对象/对象数组、数组为空或超过上限 |
| 404 | `SCRIPT_NOT_FOUND` | 脚本或目录不存在 |
| 403 | `SCRIPT_OUTSIDE_ALLOWED_ROOTS` | 脚本不在允许目录中 |
| 422 | `SCRIPT_ENTRYPOINT_MISSING` | 缺少本次执行所需的入口 |
| 422 | `PARAMS_REQUIRED` | 存在 `params.json` 但请求未传参数 |
| 422 | `PARAMS_NOT_SUPPORTED` | 请求传参但脚本没有 `run_once` |
| 404 | `JOB_NOT_FOUND` | 任务不存在 |
| 409 | `JOB_ALREADY_FINISHED` | 终态任务不能取消 |
| 429 | `QUEUE_FULL` | 排队任务达到上限 |
| 500 | `DATABASE_ERROR` | 任务仓库操作失败 |

回放运行期错误不会改变创建任务接口的 HTTP 响应，而是记录到任务的 `failed` 状态、`error_code`、`error_message` 和日志中。错误摘要限制长度，完整 traceback 只写任务日志。

## 11. 安全与运维约束

- 服务默认监听 `0.0.0.0:8000`，可由其他机器通过部署主机 IP 访问。
- 首版不实现鉴权，因此只允许部署在受信任内网，并必须用防火墙限制调用来源。
- 允许根目录列表是脚本执行的必要安全边界，不能提供关闭校验的配置。
- API 不提供上传脚本、修改脚本、修改 `params.json` 或删除生成包的能力。
- API 查询不回显原始参数；任务终态后清除 SQLite 中的 `params_json`。
- `runner` 不在日志中主动打印请求参数。目标脚本自己的输出仍会原样进入任务日志，部署方应按业务敏感度保护 `data_dir`。
- `var/` 加入 `.gitignore`，避免数据库、控制文件和运行日志被提交。
- SQLite 初始化失败、配置无效或调度线程无法启动时，服务不得进入可接收任务的状态。

## 12. 测试与验收

项目虚拟环境当前未安装 pytest，因此新增测试使用标准库 `unittest`，FastAPI 接口使用其 `TestClient`。测试不启动真实 Wind 或真实桌面回放。

### 12.1 路径与契约测试

- 裸 session ID、项目相对路径、绝对目录和绝对 `.py` 路径均能解析到同一脚本。
- 目录输入自动追加 `run.py`。
- 不存在文件、非 `.py` 文件、`..` 越界和目录链接逃逸均被拒绝。
- 有 `params.json` 未传参数返回 `PARAMS_REQUIRED`。
- 无 `params.json` 且有 `run()` 可以无参数入队。
- 传入参数但无 `run_once()` 返回 `PARAMS_NOT_SUPPORTED`。
- 无参数对象、空数组、非对象行和超出行数上限返回 `INVALID_PARAMS`。

### 12.2 仓库与调度测试

- 并发创建任务后记录各自保留正确的脚本路径和参数。
- 工作线程严格按创建顺序领取任务。
- 任何时刻只有一个任务处于运行态。
- 排队位置随前置任务状态变化而更新。
- 排队取消后永不启动。
- 启动恢复把遗留状态改为 `interrupted` 并清除参数。
- 终态任务的参数字段被清空，历史元数据仍可查询。

### 12.3 执行器测试

使用临时 Python 脚本代替桌面回放：

- `run()` 无参数执行成功。
- `run_once(**row)` 按参数数组顺序执行。
- 两个任务的输入和输出不会串用。
- 参数字段不匹配时指出准确行号。
- 脚本异常使任务失败并保留 traceback 日志。
- 正常取消通过独立控制文件结束。
- 忽略控制文件的脚本在宽限期后只终止自己的进程树。
- 超时任务标记 `failed/JOB_TIMEOUT`，队列继续执行后续任务。

### 12.4 API 测试

- 创建接口返回 HTTP 202、任务 ID和初始排队位置。
- 单任务查询、筛选分页、日志分段和健康检查响应符合契约。
- 排队任务取消、运行任务取消及终态重复取消符合状态机。
- 所有错误响应符合统一结构。
- 响应中不出现原始 `params`。

### 12.5 回归与编码验证

- 运行 `python -m unittest discover -s tests/api -v`。
- 运行 README 列出的全部现有 smoke tests。
- 对新增 Python 文件执行 `python -m compileall rpa_api tests/api`。
- 检查所有新增或修改文本文件为 UTF-8 无 BOM。

验收标准是：使用 `.venv` 启动服务后，可以从另一台内网机器提交参数化或无参数回放任务；任务按 FIFO 单个执行；参数文件不被修改；可以查询状态和日志、取消任务；服务重启后历史任务仍可查询且未完成任务不会自动重放。
