# 可配置 OCR Provider 适配层设计

## 1. 背景与目标

当前 RPA 的 OCR 调用链为：

```text
rpa.runtime.ocr_anchor
  -> rpa.util.ocrutil.call_ocr_api
  -> Wind OCR/V2
  -> rpa.util.ocrutil.extract_text_items
  -> list[OcrTextItem]
```

目标机器可能无法访问 Wind 内部 OCR，但可以访问百度智能云 OCR。需要在不改变录制富化、回放定位、DPI 放大、文本匹配和坐标换算逻辑的前提下，增加可配置的 OCR Provider 适配层。

本次实现目标：

- 通过 `config/rpa_engine.json` 选择 `wind` 或 `baidu`。
- 默认继续使用 `wind`，保持旧配置和现有部署兼容。
- 百度 Provider 使用 API Key 和 Secret Key 获取 Access Token。
- Token 只在当前进程内缓存，最长复用 10 天。
- 百度提前判定 Token 无效或过期时，自动刷新并重试原 OCR 请求一次。
- 两种 Provider 都输出统一的 `list[OcrTextItem]`。
- 不自动在 Provider 之间回退。
- 不提交真实百度密钥，也不提交包含密钥的 `百度ocr接口.txt`。
- 不新增第三方运行时依赖，不执行打包。

## 2. 非目标

本次不实现：

- Wind 和百度之间的自动故障转移。
- Access Token 的磁盘持久化或跨进程共享。
- 多组百度账号轮换、额度调度或 QPS 限流。
- OCR 识别结果缓存。
- 百度高精度版、异步版或其他 OCR 产品。
- 自动压缩、缩放或转换不符合百度限制的图片。
- 通过命令行参数传递百度 AK/SK。
- 修改现有 OCR 文本定位和业务适配算法。

## 3. 已确认的产品决策

1. 默认后端为 `wind`。
2. `backend=baidu` 时只调用百度，失败不回退 Wind。
3. 百度 AK/SK 明确配置在 `config/rpa_engine.json` 中。
4. 环境变量可以覆盖 JSON，便于安全要求更高的部署。
5. 仓库中的正式配置和示例配置都只保留空的百度密钥字段。
6. `backend=baidu` 且有效 AK/SK 缺失时，程序启动阶段报配置错误。
7. Token 进程内最多缓存 10 天；程序重启后的首次百度 OCR 调用一定重新获取。
8. 百度返回 Token 无效或过期时，刷新后只重试原 OCR 请求一次。

## 4. 配置模型

`config/rpa_engine.json` 和 `config/rpa_engine.example.json` 增加：

```json
{
  "ocr": {
    "backend": "wind",
    "timeout_seconds": 15,
    "wind": {
      "url": "http://10.200.131.42/OCR/V2",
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

### 4.1 字段规则

- `ocr` 缺失时使用以上默认值。
- `backend` 仅允许 `wind` 和 `baidu`，忽略首尾空白并按小写规范化。
- `timeout_seconds` 必须为大于零的整数或浮点数，布尔值无效。
- Wind 的 `url` 在 `backend=wind` 时必须非空。
- 百度的 `api_key` 和 `secret_key` 在 `backend=baidu` 时必须非空。
- 未选中的 Provider 允许保留空凭据。
- 百度 Token URL 和通用文字识别 URL 使用代码内的 HTTPS 官方默认值，不作为普通配置暴露。

### 4.2 环境变量覆盖

环境变量优先级高于 JSON：

| 环境变量 | 作用 |
| --- | --- |
| `RPA_OCR_BACKEND` | 覆盖 `ocr.backend` |
| `RPA_OCR_TIMEOUT` | 覆盖 `ocr.timeout_seconds` |
| `RPA_OCR_URL` | 兼容现有部署，覆盖 Wind URL |
| `RPA_BAIDU_OCR_API_KEY` | 覆盖百度 API Key |
| `RPA_BAIDU_OCR_SECRET_KEY` | 覆盖百度 Secret Key |

环境变量覆盖完成后再执行与当前后端相关的必填校验。因此，JSON 中的百度密钥可以为空，而目标机器通过环境变量提供密钥。

### 4.3 配置装载时机

OCR 配置归入 `EngineConfig`，和路径、日志配置一起从便携包根目录的 `config/rpa_engine.json` 读取。现有 `rpa.config` 暴露兼容常量或新的结构化配置，供运行时使用。

配置在进程启动时读取。修改 JSON 或环境变量后必须重启程序才生效，也会同时清空旧 Token 缓存。

## 5. Provider 架构

新增独立 OCR Provider 模块，职责边界如下：

### 5.1 通用接口

Provider 对上层提供单一能力：

```python
recognize(image_path: str | Path) -> list[OcrTextItem]
```

Provider 工厂依据已经校验的配置创建当前后端实例。每个进程只复用当前配置对应的 Provider 实例，使百度 Token 缓存与 Provider 生命周期一致。

### 5.2 Wind Provider

Wind Provider 封装现有行为：

- 图片 Base64 后构造 Wind OCR/V2 JSON。
- 保留现有请求头和禁用系统代理的行为。
- 保留 Wind 原始响应、旧代理响应的解析兼容性。
- 继续返回现有 `OcrTextItem`。

现有 `call_ocr_api` 可以作为 Wind 协议兼容入口保留，避免破坏独立工具或外部调用；Provider 将请求协议从 `ocr_anchor` 中隔离出来。

### 5.3 百度 Provider

百度 Provider 负责：

- 获取和缓存 Access Token。
- 使用 Token 调用通用文字识别 `general` 接口。
- 解析百度错误码。
- 将 `words_result` 转换成统一文本项。

百度响应映射：

```text
words_result[].words
  -> OcrTextItem.text

words_result[].location.{left, top, width, height}
  -> OcrTextItem.bbox
     (left, top, left + width, top + height)

confidence
  -> None
```

百度 `words_result` 缺失时，成功响应按空识别结果处理。条目缺失有效文字或位置时跳过；顶层含 `error_code` 时不得按成功响应处理。

### 5.4 上层调用

`rpa.runtime.ocr_anchor.ocr_image_items()` 改为调用统一 Provider，不再直接构造 Wind 请求头。它仍负责现有的短时网络抖动重试，并把 Provider 返回值交给现有定位逻辑。

现有可选 `url` 参数只作为 Wind 后端的兼容覆盖；选择百度时不得用它改变百度地址。独立命令行新增明确的 `--backend` 覆盖，避免用 URL 猜测 Provider。

## 6. 百度 HTTP 协议

### 6.1 Token 请求

请求：

```text
POST https://aip.baidubce.com/oauth/2.0/token
Content-Type: application/x-www-form-urlencoded

grant_type=client_credentials
client_id=<API Key>
client_secret=<Secret Key>
```

响应必须包含非空字符串 `access_token`。`expires_in` 若存在，必须能解析为正数；异常响应产生明确鉴权错误。

### 6.2 OCR 请求

请求：

```text
POST https://aip.baidubce.com/rest/2.0/ocr/v1/general?access_token=<token>
Content-Type: application/x-www-form-urlencoded
Accept: application/json

image=<Base64 后再进行 URL 编码的图片>
```

图片参数的编码方式遵循百度官方要求。Base64 本身不包含 `data:image/...;base64,` 前缀。

百度官方文档说明，图片 Base64 经 URL 编码后不得超过 4 MiB，最短边至少 15 像素，最长边最大 4096 像素。本实现至少在发送前校验编码后图片参数大小；尺寸和格式由百度返回稳定业务错误，不在本次自动修改图片。

参考：

- [百度文字识别 OCR 调用方式](https://cloud.baidu.com/doc/OCR/s/Ck3h7y2ia)
- [百度文字识别 OCR 错误码](https://cloud.baidu.com/doc/OCR/s/Ak3h7y8q6)

## 7. Token 生命周期

### 7.1 进程内缓存

Provider 实例保存：

- 当前 Token。
- 基于单调时钟计算的本地过期时刻。
- 保护 Token 获取和刷新的线程锁。

不把 Token 写入磁盘、配置、日志或异常文本。程序退出后缓存消失。

### 7.2 有效期计算

本地缓存时长为：

```text
min(10 天, max(0, expires_in - 5 分钟))
```

百度官方说明 Access Token 通常有效 30 天，并建议依据 `expires_in` 缓存。固定 10 天是本项目采用的更保守上限；5 分钟安全余量用于避免临界点请求。

若响应没有 `expires_in`，使用固定 10 天。若 `expires_in` 非法，Token 响应视为鉴权错误，不缓存也不调用 OCR。

### 7.3 主动刷新

当前时间达到本地过期时刻后，下一个请求在锁内重新获取 Token。其他并发线程等待刷新完成后复用新 Token，避免惊群。

### 7.4 提前失效容错

百度官方 OCR 错误码：

- `110`：Access Token 无效。
- `111`：Access Token 过期。

当 OCR 请求收到 `110` 或 `111`：

1. 记录导致失败的 Token 标识，仅在内存比较，不记录 Token 内容。
2. 在锁内检查当前缓存是否仍是该旧 Token。
3. 若其他线程已经刷新，直接使用最新 Token。
4. 否则废弃旧 Token并重新获取。
5. 使用新 Token重试原 OCR 请求一次。
6. 若重试仍失败，向上抛出错误，不再刷新、不再重试、不回退 Wind。

## 8. 错误与重试语义

错误分为：

1. **配置错误**：后端非法、当前后端必填字段缺失、超时值非法。启动阶段失败。
2. **传输错误**：DNS、连接、HTTP 传输、超时。可参与现有“快速失败最多重试一次”策略。
3. **鉴权错误**：Token 接口失败或返回无效内容。不得按普通网络抖动无限尝试。
4. **Token 失效**：OCR 返回 `110/111`，由百度 Provider 内部刷新并重试一次。
5. **百度业务错误**：额度、权限、参数、图片格式或尺寸等其他 `error_code`。直接失败，不刷新 Token。
6. **响应协议错误**：成功响应不是 JSON 或字段类型不合法。直接失败并给出安全摘要。

`ocr_anchor` 的快速重试应只针对明确的传输错误。Provider 业务错误和鉴权错误不参与外层重试，避免一次调用产生不可控的重复计费或刷新循环。

所有异常必须满足：

- 不包含 API Key。
- 不包含 Secret Key。
- 不包含完整 Access Token。
- 不包含带 Token 的完整请求 URL。
- 可以包含百度 `error_code` 和经过长度限制的安全错误说明。

## 9. 独立命令行

原有命令继续支持：

```powershell
python -m rpa.util.ocrutil --image .\test.png --pretty
python -m rpa.util.ocrutil --result-json .\result.json --pretty
```

行为调整：

- `--image` 默认使用 `config/rpa_engine.json` 选中的 Provider。
- 新增 `--backend wind|baidu`，只覆盖本次调用的后端。
- 现有 `--url` 保留为 Wind URL 覆盖。
- 百度 AK/SK 只从配置或环境变量读取。
- 不增加 `--api-key` 或 `--secret-key`，避免密钥进入命令行历史和系统进程列表。
- `--result-json` 离线解析 Wind、旧代理和百度响应，不发起网络请求。

## 10. 测试策略

所有自动测试均离线运行，不访问 Wind 或百度。

### 10.1 配置测试

- 旧配置缺少 `ocr` 时默认选择 Wind。
- 完整 Wind 配置正常解析。
- 完整百度配置正常解析。
- 后端名称非法时失败。
- `backend=baidu` 且 AK/SK 缺失时启动失败。
- `backend=wind` 时允许百度密钥为空。
- 环境变量覆盖 JSON 后再校验。
- 超时非法时失败。

### 10.2 Wind 回归测试

- 请求体、请求头和禁用代理行为保持不变。
- Wind 原始响应解析保持不变。
- 旧 9999 代理响应解析保持不变。
- 现有 OCR 定位、富化和 DPI 放大测试继续通过。

### 10.3 百度协议测试

- Token 请求采用正确 URL 和表单字段。
- OCR 请求采用正确 Content-Type、Base64 和 URL 编码。
- 最小化 `words_result/location` 夹具正确转换为 `OcrTextItem`。
- 空 `words_result` 返回空列表。
- 无效响应和其他业务错误产生稳定异常。
- 超过编码大小限制时请求前失败。

### 10.4 Token 测试

- 首次调用获取 Token。
- 10 天内重复调用复用 Token。
- 模拟单调时钟越过过期时刻后刷新。
- 新建 Provider 实例模拟程序重启，首次调用重新获取。
- `110` 和 `111` 各自触发刷新并只重试一次。
- 第二次认证失败不再循环。
- 其他百度错误不刷新。
- 多线程首次调用和同时提前失效只进行一次有效刷新。
- 异常文本不泄露 AK/SK/Token。

### 10.5 集成与文档测试

- `ocr_anchor` 根据配置选中正确 Provider。
- 百度失败不调用 Wind。
- 独立命令行的配置默认值和 `--backend` 覆盖正确。
- README 和打包指南写明配置位置、重启要求、密钥安全和 Token 行为。
- 完整现有测试套件通过。
- 所有修改文本保持 UTF-8 无 BOM。

## 11. 部署与安全

- 目标机器在 `config/rpa_engine.json` 中把 `backend` 改为 `baidu`，并填写 AK/SK。
- 修改配置后重启 RpaEngine；Full 包中由 API 启动的 Engine 子进程也会读取同一引擎配置。
- 对安全要求更高的机器，JSON 密钥保持空值，改用环境变量注入。
- `百度ocr接口.txt` 含实际凭据，保持未跟踪，不纳入任何提交和发布包。
- 百度 OCR 会把截图发送到外部云服务。部署方必须确认截图内容、网络边界、数据合规和费用策略允许这样处理。
- 错误日志只记录 Provider、错误类别和安全错误码，不记录图片 Base64 或凭据。

## 12. 验收标准

1. 不改配置时，现有 Wind OCR 行为和测试不变。
2. 配置百度并提供有效 AK/SK 后，图片识别结果能转换为现有 `OcrTextItem` 坐标。
3. 同一进程 10 天内不重复获取有效 Token。
4. 程序重启后第一次百度 OCR 调用重新获取 Token。
5. 百度返回 `110/111` 时刷新并只重试一次。
6. 百度失败时不访问 Wind。
7. 配置和运行错误不泄露任何凭据或 Token。
8. 仓库与提交中没有真实 AK/SK，也没有 `百度ocr接口.txt`。
9. 不新增第三方依赖，不执行打包。

