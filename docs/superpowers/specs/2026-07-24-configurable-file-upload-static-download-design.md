# RPA API 可配置文件上传与静态下载设计

## 1. 背景与目标

当前 `rpa_api` 提供回放任务管理接口，但没有通用文件上传能力，也没有对发布包内文件目录提供静态访问。发布包目前不会创建 `static/`。

本次变更实现以下目标：

1. 将运行时允许上传和允许下载的目录分别配置为列表，首期均只配置 `static`。
2. 修改配置后重启应用即可生效，不需要改代码。
3. 通过 multipart POST 接口上传单个文件，默认拒绝覆盖，调用方可显式允许覆盖。
4. 通过 FastAPI/Starlette 静态目录挂载直接访问文件。
5. Full 发布包根目录包含空的 `static/`。
6. 将运行依赖和构建依赖按当前项目 `.venv` 精确锁定。
7. 本次修改不执行 PyInstaller 或 ZIP 打包。

## 2. 范围与非目标

### 2.1 本次范围

- 扩展 `rpa_api.json` 配置模型和示例配置。
- 增加 multipart 单文件上传接口。
- 增加配置驱动的静态目录挂载。
- 增加上传大小、路径边界和覆盖行为校验。
- 更新 Full 构建目录契约、使用文档和自动化测试。
- 精确锁定直接依赖版本，并将 `python-multipart` 安装到当前 `.venv`。

### 2.2 非目标

- 不增加文件删除、移动、重命名、目录浏览或批量上传接口。
- 不允许通过该接口写入 `flows/`，除非未来显式修改配置。
- 不增加鉴权、用户配额、文件类型白名单或恶意文件扫描。
- 不为静态下载再实现一套 `/api/v1` 下载接口。
- 不执行实际打包。

## 3. 方案选择

采用“配置目录列表 + multipart 上传 + `StaticFiles` 挂载”方案。

没有采用原始请求体 PUT，因为调用方已明确希望使用 POST，并接受 `python-multipart` 依赖。没有采用完整文件管理 API，因为当前只需要上传和静态访问，删除、列表和重命名均属额外范围。

## 4. 配置设计

`config/rpa_api.json` 和 `config/rpa_api.example.json` 增加：

```json
{
  "upload_directories": ["static"],
  "download_directories": ["static"],
  "max_upload_size_bytes": 104857600
}
```

配置语义：

- `upload_directories` 是允许通过上传接口写入的目录名列表。
- `download_directories` 是需要挂载为静态访问入口的目录名列表。
- 两个列表相互独立；目录可只读、只写或同时可读写。
- `max_upload_size_bytes` 是单文件最大字节数，默认值为 `104857600`，即 100 MiB。
- 配置只在应用启动时加载，修改后重启生效。

目录名必须是非空字符串，只能包含 ASCII 字母、数字、下划线和短横线，并且不得使用 `api`、`health`、`docs`、`redoc` 等保留入口。每个目录解析为 `<portable_root>/<directory>`，不允许绝对路径、路径分隔符、`.` 或 `..`。列表可以为空，用于完全关闭对应能力；列表内不允许重复项。

应用创建时为配置的上传和下载目录创建缺失目录。下载目录使用 `StaticFiles` 挂载到 `/<directory>`；`static` 因而对应 `/static`。

## 5. 上传接口

### 5.1 请求

```text
POST /api/v1/files/{directory}/{file_path:path}?overwrite=false
Content-Type: multipart/form-data
file=<binary>
```

示例：

```text
POST /api/v1/files/static/reports/result.xlsx
GET  /static/reports/result.xlsx
```

- multipart 文件字段固定为 `file`。
- `directory` 必须存在于 `upload_directories`。
- `file_path` 决定最终相对路径；服务端不使用客户端提供的上传文件名决定目标路径。
- `overwrite` 默认为 `false`。目标已存在时返回 HTTP 409；只有显式传入 `true` 才允许替换。

### 5.2 成功响应

成功创建或替换文件均返回 HTTP 201：

```json
{
  "directory": "static",
  "path": "reports/result.xlsx",
  "size": 12345,
  "download_url": "/static/reports/result.xlsx"
}
```

若上传目录不在 `download_directories` 中，`download_url` 为 `null`。路径段按 URL 规则编码后返回，避免空格或非 ASCII 文件名生成无效链接。

### 5.3 写入流程

1. 校验上传目录和目标相对路径。
2. 解析规范化绝对路径，确认目标始终位于配置目录内。
3. 创建缺失的目标父目录，并再次确认父目录没有通过符号链接或目录联接逃逸。
4. 在目标目录创建唯一临时文件。
5. 分块读取 `UploadFile` 并写入临时文件，同时累计实际字节数。
6. 超过 `max_upload_size_bytes` 时停止读取，删除临时文件并返回 HTTP 413。
7. 写入成功后刷新并关闭临时文件。
8. 根据 `overwrite` 执行拒绝覆盖或原子替换。
9. 任一步骤失败均尽力清理临时文件，不留下半成品。

不信任请求的 `Content-Length` 作为大小判定依据；实际流式读取的字节数是最终依据。

## 6. 路径与安全边界

- 拒绝空路径、绝对路径、驱动器路径、UNC 路径、`.`、`..` 和 NUL 字符。
- `/` 可用于表达配置目录内的子目录；反斜杠按路径分隔符处理并执行同等校验。
- 目标文件和每一级现有父目录解析后都必须位于配置根目录内。
- 已存在目标若是目录，则返回稳定冲突错误，不尝试替换。
- 静态访问只挂载 `download_directories`，未配置目录不会因其存在于磁盘而自动公开。
- 本功能不提供鉴权，因此部署边界仍是受信任内网和主机防火墙。

## 7. 错误模型

上传接口沿用现有统一错误结构：

```json
{
  "error": {
    "code": "FILE_ALREADY_EXISTS",
    "message": "目标文件已存在",
    "details": {}
  }
}
```

主要错误：

| HTTP | 错误码 | 含义 |
|---|---|---|
| 400 | `INVALID_FILE_PATH` | 目标路径为空、非法或试图越界 |
| 403 | `UPLOAD_DIRECTORY_NOT_ALLOWED` | 目录未配置为允许上传 |
| 409 | `FILE_ALREADY_EXISTS` | 默认拒绝覆盖已存在文件 |
| 409 | `FILE_PATH_CONFLICT` | 目标或父路径与目录/文件类型冲突 |
| 413 | `UPLOAD_TOO_LARGE` | 实际上传内容超过配置限制 |
| 500 | `FILE_WRITE_ERROR` | 服务端无法安全完成文件写入 |

multipart 请求缺少 `file` 字段时沿用 FastAPI 的 HTTP 422 请求校验错误。静态目录中的文件不存在时沿用 `StaticFiles` 的 HTTP 404。

## 8. 依赖锁定

`requirements.txt` 只记录项目直接依赖，不展开传递依赖。现有依赖按当前 `.venv` 锁定为：

```text
pynput==1.8.2
keyboard==0.13.5
pywin32==312
uiautomation==2.0.29
mss==10.2.0
pillow==12.2.0
pywinauto==0.6.9
pyautogui==0.9.54
opencv-python==4.13.0.92
httpx==0.28.1
pydantic==2.13.4
jinja2==3.1.6
openpyxl==3.1.5
fastapi==0.139.0
uvicorn==0.51.0
psutil==7.2.2
python-multipart==0.0.32
```

`requirements-build.txt` 继续引用 `requirements.txt`，并将构建依赖锁定为：

```text
pyinstaller==6.21.0
```

实现阶段先将 `python-multipart==0.0.32` 安装到当前 `.venv`，再运行测试。不会升级 pip 或任何无关依赖。

## 9. 打包与目录结构

Full 构建的暂存目录增加：

```text
RpaPortable-Full-<version>-win-x64/
├─ app/
├─ config/
├─ flows/
├─ static/
└─ var/
```

`static/` 是运行时可写目录，不作为 PyInstaller `datas` 打进 `app/`。构建脚本只创建空目录。Engine 构建不提供 RPA API，因此不承诺创建 `static/`。

本轮只修改并测试构建契约，不调用 `build.ps1` 进行真实打包。

## 10. 组件边界

- `rpa_api/config.py`：解析并验证目录列表和大小限制。
- 新的文件存储模块：负责安全路径解析、流式临时写入、大小限制、覆盖和清理。
- `rpa_api/app.py`：声明上传路由、组装响应并挂载静态目录。
- `build.ps1`：为 Full 发布暂存目录创建 `static/`。
- 配置文件和文档：声明默认值及调用示例。

文件系统细节不直接堆入 `app.py`，使路径安全与写入行为可以独立单元测试。

## 11. 测试与验收

自动化测试至少覆盖：

1. 默认配置和显式配置解析。
2. 空列表可关闭上传或下载。
3. 非法目录名、重复目录和保留目录被拒绝。
4. 成功上传文件并通过 `/static/...` 读取相同字节。
5. 嵌套路径和需要 URL 编码的文件名正确工作。
6. 默认拒绝覆盖并保留原文件。
7. `overwrite=true` 成功替换原文件。
8. 按实际读取字节数执行 100 MiB 限制。
9. 未授权上传目录返回 403。
10. 绝对路径、`..`、反斜杠越界和链接逃逸被拒绝。
11. 写入失败和大小超限后没有遗留临时文件。
12. Full 构建脚本及打包契约包含 `static/`，Engine 不作该承诺。
13. 现有 API 和回放测试保持通过。
14. 所有新增或修改文本文件均为 UTF-8 无 BOM。

验证命令包括：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests/api -v
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -m compileall rpa_api tests/api
```

验收结果是：修改配置并重启后，调用方可以向允许目录上传文件；默认不会覆盖已有文件；允许覆盖时替换完整且无半文件；配置为可下载的目录可通过静态 URL 直接访问；Full 构建逻辑会创建 `static/`；依赖文件全部使用精确版本。
