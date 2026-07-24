# ZIP 批量上传与安全解压设计

## 1. 背景与目标

当前 `rpa_api` 支持把一个 multipart 文件上传到配置允许的目录，并可通过 `StaticFiles` 直接访问。批量文件仍需调用方逐个请求，不适合已有 ZIP 包或大量文件。

本次扩展现有上传接口，让调用方可以选择将上传内容作为 ZIP 安全解压到指定目录：

1. 默认行为保持不变，不传参数时仍按单文件保存。
2. `extract=true` 时只接受有效 ZIP，并把内容解压到 URL 指定的目标目录。
3. 解压成功后不保留原 ZIP。
4. 解压沿用现有上传目录白名单和覆盖参数。
5. 防止路径穿越、ZIP 炸弹、链接条目、加密条目和批量提交中的半成品。
6. 使用 Python 标准库实现，不新增运行依赖。
7. 本次不执行打包，也不修改用户当前未跟踪的 `static/` 测试目录。

## 2. 范围与非目标

### 2.1 本次范围

- 现有文件上传接口增加 `extract` 查询参数。
- 支持标准 ZIP 文件的校验、限额、暂存解压、覆盖预检、提交和普通异常回滚。
- 增加 ZIP 条目数和实际解压总大小配置。
- 增加解压结果响应、稳定错误码、自动化测试和使用文档。

### 2.2 非目标

- 不支持 RAR、7z、tar、tar.gz 或其他压缩格式。
- 不支持带密码或加密 ZIP。
- 不提供 ZIP 内容预览、目录浏览、异步解压任务或进度查询。
- 不增加 `keep_archive`；解压时始终不保留 ZIP。
- 不保证进程被强制终止、操作系统崩溃或机器断电时跨多个目标文件的绝对事务原子性。
- 不改变现有单文件上传和静态访问的默认契约。

## 3. 方案选择

采用“扩展现有上传接口并在内部按 `extract` 分流”的方案：

- 普通上传继续调用现有 `file_storage.store_upload`。
- ZIP 解压交给新的 `archive_storage.extract_upload`。
- HTTP 层只负责参数分流和响应组装。

没有新增独立 `/archives` 接口，因为它会重复目录授权、上传限额和错误适配。没有采用多文件 multipart，因为调用方已有压缩包，且逐项传递目标路径的客户端契约更复杂。

## 4. API 契约

### 4.1 请求

```text
POST /api/v1/files/{directory}/{target_path:path}
    ?overwrite=false
    &extract=false
Content-Type: multipart/form-data
file=<binary>
```

参数语义：

- `extract` 默认为 `false`，可以不传。
- `extract=false` 时，`target_path` 是保存后的文件相对路径，所有现有行为不变。
- `extract=true` 时，`target_path` 是解压目标目录的相对路径。
- `overwrite` 在普通上传时保持现有语义，在解压时控制 ZIP 内同名目标文件是否可以替换。
- multipart 字段名继续固定为 `file`。

示例：

```text
# ZIP 作为普通文件保存
POST /api/v1/files/static/packages/data.zip

# ZIP 内容解压到 static/releases/2026-07/
POST /api/v1/files/static/releases/2026-07?extract=true
```

服务端通过 ZIP 内容签名和目录结构判断有效性，不依赖上传文件名或扩展名。有效 ZIP 即使客户端文件名没有 `.zip` 也可以解压；非 ZIP 或损坏 ZIP 在 `extract=true` 时返回 HTTP 400。

### 4.2 普通上传响应

`extract=false` 的 HTTP 201 响应完全保持现有结构：

```json
{
  "directory": "static",
  "path": "packages/data.zip",
  "size": 12345,
  "download_url": "/static/packages/data.zip"
}
```

### 4.3 解压响应

`extract=true` 成功返回 HTTP 201：

```json
{
  "directory": "static",
  "path": "releases/2026-07",
  "extracted": true,
  "file_count": 25,
  "total_size": 73400320,
  "download_base_url": "/static/releases/2026-07/"
}
```

- `file_count` 只统计普通文件，不统计目录条目。
- `total_size` 是实际写出的所有普通文件字节数之和。
- `download_base_url` 是解压文件静态 URL 的公共前缀，不表示开启目录浏览。
- 目标目录不在 `download_directories` 时，`download_base_url` 为 `null`。
- 空 ZIP 或只含目录的 ZIP 是有效输入，返回 `file_count=0` 和 `total_size=0`。

## 5. 配置

`config/rpa_api.json` 和 `config/rpa_api.example.json` 增加：

```json
{
  "max_archive_entries": 10000,
  "max_extracted_size_bytes": 1073741824
}
```

- `max_archive_entries` 统计 ZIP 中的全部文件和目录条目，默认最多 10000 个。
- `max_extracted_size_bytes` 限制实际解压出的普通文件总字节数，默认 1 GiB。
- 两项都必须是正整数。
- 上传的压缩数据仍受现有 `max_upload_size_bytes=104857600` 限制。
- 配置在应用启动时加载，修改后重启生效。

## 6. 组件边界

### 6.1 `rpa_api/file_storage.py`

保持单一职责：普通单文件上传、上传流限额、临时文件和原子发布。为 ZIP 解压提供一个内部复用的“将上传流写入受限临时文件”边界时，可以提取通用私有辅助函数，但普通上传的公共接口和行为不变。

### 6.2 `rpa_api/archive_storage.py`

新模块负责：

- 将上传流写入临时 ZIP；
- 校验 ZIP 格式、条目和限额；
- 安全规范化 ZIP 内路径；
- 解压到暂存目录并按实际字节数再次限额；
- 对目标目录进行覆盖预检；
- 提交暂存文件并在普通异常时回滚；
- 清理临时 ZIP、暂存和备份目录；
- 返回 `ExtractedArchive` 结果。

公共结果类型为
`ExtractedArchive(directory: str, relative_path: str, file_count: int, total_size: int)`。
异步入口为
`extract_upload(upload, *, portable_root, directory, relative_path, max_upload_bytes, max_entries, max_extracted_bytes, overwrite) -> ExtractedArchive`。

### 6.3 `rpa_api/app.py`

HTTP 路由增加 `extract: bool = Query(False)`：

- `false`：调用 `store_upload` 并返回现有响应。
- `true`：调用 `extract_upload` 并返回解压响应。

目录白名单检查继续只在路由入口执行一次，两个存储模块都执行自己的路径边界校验，形成纵深防御。

## 7. ZIP 条目安全规则

整包在写入目标目录前完成预检。任一条目不安全即拒绝整个 ZIP：

1. 拒绝空条目名、NUL 字符、绝对路径、UNC 路径和 Windows 驱动器路径。
2. 将反斜杠视为路径分隔符，拒绝空路径段、`.` 和 `..`。
3. 所有规范化路径必须落在解压目标目录内。
4. 在 Windows 语义下按 `casefold()` 检查重复路径，拒绝 `A.txt` 与 `a.txt` 同时出现。
5. 检查 ZIP 内部的文件/目录结构，拒绝同一路径既是文件又是目录，或某个文件同时又是其他条目的父目录。
6. 只接受普通文件和目录；拒绝 Unix 符号链接、设备文件、FIFO、socket 等特殊类型。
7. 拒绝设置了加密标志的条目。
8. 条目总数不得超过 `max_archive_entries`。
9. ZIP 目录中声明的未压缩总大小不得超过 `max_extracted_size_bytes`，用于提前拒绝明显超限内容。
10. 解压时不信任声明大小，按实际写出的字节数再次执行总量限制。

不调用 `ZipFile.extract` 或 `extractall` 直接写入目标目录。每个普通文件通过受控流复制到暂存路径。

## 8. 覆盖、提交与回滚

### 8.1 暂存

1. 上传内容先写入允许目录内的唯一临时 ZIP，累计压缩数据大小。
2. 校验通过后，在允许目录内创建唯一暂存目录。
3. ZIP 内容只写入暂存目录。
4. 暂存成功后才检查和修改最终目标。

临时 ZIP、暂存目录和备份目录均使用难以冲突的内部名称，不能由请求控制。

### 8.2 `overwrite=false`

- 既有目标目录可以复用。
- ZIP 中需要创建的子目录若已存在且确实是目录，可以复用。
- 只要任一目标普通文件已存在，返回 HTTP 409 和 `ARCHIVE_TARGET_EXISTS`。
- 目标路径存在文件/目录类型冲突时返回 HTTP 409 和 `ARCHIVE_PATH_CONFLICT`。
- 预检失败时不提交任何暂存文件。

### 8.3 `overwrite=true`

- 允许替换 ZIP 中同名的既有普通文件。
- 目标目录中与 ZIP 无关的文件和目录保持不动。
- 文件/目录类型冲突仍然拒绝，不通过覆盖参数删除整棵目录或把目录改成文件。

### 8.4 提交与普通异常回滚

提交阶段在进程内互斥执行，避免同一服务实例中的两个解压请求交叉修改目标：

1. 创建本次提交备份目录。
2. 把将被覆盖的既有文件移动到备份目录并记录日志。
3. 创建需要的新目录并记录。
4. 把暂存普通文件逐一原子移动到目标位置并记录。
5. 全部成功后删除备份、空暂存目录和临时 ZIP。

若步骤 2 至 4 发生普通异常：

1. 删除本次已经放入目标的文件；
2. 从备份目录恢复被替换文件；
3. 逆序删除本次新建且仍为空的目录；
4. 清理暂存、备份和临时 ZIP；
5. 返回 `ARCHIVE_EXTRACT_ERROR`。

该回滚覆盖可捕获的运行时错误。进程被强制终止、操作系统崩溃或机器断电可能中断回滚，因此不宣称跨多个文件的绝对原子事务。

## 9. 错误模型

接口沿用现有统一错误响应。新增主要错误：

| HTTP | 错误码 | 含义 |
|---|---|---|
| 400 | `INVALID_ARCHIVE` | `extract=true` 但上传内容不是有效 ZIP 或 ZIP 已损坏 |
| 400 | `UNSAFE_ARCHIVE_ENTRY` | ZIP 含路径穿越、重复路径、链接、特殊文件或加密条目 |
| 409 | `ARCHIVE_TARGET_EXISTS` | 默认覆盖策略下至少一个目标文件已存在 |
| 409 | `ARCHIVE_PATH_CONFLICT` | 目标或 ZIP 内存在文件/目录类型冲突 |
| 413 | `ARCHIVE_TOO_MANY_ENTRIES` | ZIP 条目数超过配置 |
| 413 | `ARCHIVE_TOO_LARGE` | 声明或实际解压总大小超过配置 |
| 500 | `ARCHIVE_EXTRACT_ERROR` | 服务端无法完成暂存、提交或回滚 |

上传压缩数据超过 `max_upload_size_bytes` 时继续使用现有 `UPLOAD_TOO_LARGE`。

## 10. 测试与验收

自动化测试至少覆盖：

1. 不传 `extract` 等价于 `false`，普通文件行为不变。
2. ZIP 在 `extract=false` 时作为普通文件保存。
3. 有效 ZIP 解压到指定目录，保留嵌套层级且不保留 ZIP。
4. 解压文件可以通过对应静态 URL 访问。
5. 私有上传目录的 `download_base_url` 为 `null`。
6. 非 ZIP、截断 ZIP 和损坏中央目录返回 `INVALID_ARCHIVE`。
7. 空 ZIP 和只含目录的 ZIP 成功。
8. `overwrite=false` 遇到任一同名文件时整批拒绝，目标内容不变化。
9. `overwrite=true` 替换同名文件并保留无关文件。
10. ZIP 内和目标中的文件/目录冲突被拒绝。
11. 绝对路径、UNC、驱动器、`..` 和反斜杠穿越被拒绝。
12. 大小写不敏感重复路径被拒绝。
13. 链接、特殊文件和加密标志条目被拒绝。
14. ZIP 条目数限制按文件与目录总数执行。
15. 声明未压缩大小和实际流式解压大小都受 1 GiB 限制。
16. 模拟提交中途失败时，新文件被删除、旧文件被恢复、临时资源被清理。
17. 新配置默认值、显式值和非正整数校验。
18. README 与打包文档包含 `extract=true`、默认不解压和安全限制说明。
19. 全量现有测试保持通过。
20. 所有新增和修改文本文件是 UTF-8 无 BOM。

验收示例：

```powershell
curl.exe -X POST `
  -F "file=@D:\files\release.zip" `
  "http://127.0.0.1:8000/api/v1/files/static/releases/2026-07?extract=true"
```

请求成功后，ZIP 不保留，文件出现在 `static/releases/2026-07/`，并可通过 `/static/releases/2026-07/<ZIP内相对路径>` 访问。默认情况下任一同名文件会让整批拒绝；显式增加 `overwrite=true` 后只替换 ZIP 中对应文件。
