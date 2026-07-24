# Configurable OCR Provider Backends Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add a configuration-selected Wind/Baidu OCR Provider layer that preserves existing OCR behavior, converts Baidu results into `OcrTextItem`, and safely manages Baidu Access Tokens in memory.

**Architecture:** `EngineConfig` owns a validated, immutable nested OCR configuration. A new `rpa/util/ocr_providers.py` module isolates provider-specific HTTP protocols behind `recognize(image_path) -> list[OcrTextItem]`; the existing `ocrutil.py` retains common parsing and matching, while `ocr_anchor.py` selects a cached provider and only retries transport failures. Baidu Token state belongs to the Baidu provider instance and is protected by a thread lock.

**Tech Stack:** Python 3.12 standard library (`urllib`, `threading`, `time`, `base64`, `json`), dataclasses, unittest, existing PyInstaller discovery

## Global Constraints

- Default OCR backend remains `wind`.
- Supported backend values are exactly `wind` and `baidu`.
- `baidu` never automatically falls back to `wind`.
- Baidu API Key and Secret Key are explicit fields in `config/rpa_engine.json`, but committed values remain empty.
- Environment variables override JSON configuration.
- `backend=baidu` with missing effective credentials fails during configuration loading.
- Access Tokens are cached in process memory only and never persisted or logged.
- A new process always fetches a Token on its first Baidu OCR call.
- Effective Token cache lifetime is `min(864000, expires_in - 300)` seconds; missing `expires_in` uses `864000` seconds.
- Baidu OCR error codes `110` and `111` invalidate the rejected Token, refresh it, and retry the original OCR request exactly once.
- Provider business/authentication errors are not retried by the outer OCR retry loop.
- Do not include API Key, Secret Key, full Access Token, token-bearing URL, image Base64, or `百度ocr接口.txt` in commits or error messages.
- Use the standard library; do not add `requests`, a Baidu SDK, or any other dependency.
- Do not run PyInstaller, `build.ps1`, or create release artifacts.
- Every new or modified text file must be UTF-8 without BOM.

---

### Task 1: Add Validated OCR Configuration to `EngineConfig`

**Files:**
- Modify: `tests/test_portable_config.py`
- Modify: `rpa/engine_config.py`
- Modify: `rpa/config.py`
- Modify: `config/rpa_engine.json`
- Modify: `config/rpa_engine.example.json`

**Interfaces:**
- Consumes: JSON configuration and process environment.
- Produces:
  - `WindOcrConfig(url: str, app_id: str, biz_id: str, app_link: str)`
  - `BaiduOcrConfig(api_key: str, secret_key: str)`
  - `OcrConfig(backend: str, timeout_seconds: float, wind: WindOcrConfig, baidu: BaiduOcrConfig)`
  - `EngineConfig.ocr: OcrConfig`
  - Backward-compatible `rpa.config.OCR_URL`, `OCR_APP_ID`, `OCR_BIZ_ID`, `OCR_APP_LINK`, and `OCR_TIMEOUT`
  - New `rpa.config.OCR_CONFIG`

- [ ] **Step 1: Write failing default and explicit configuration tests**

Add imports to `tests/test_portable_config.py`:

```python
from unittest.mock import patch
```

Extend `EngineConfigTests.test_load_resolves_relative_paths_from_portable_root_without_creating_them`:

```python
self.assertEqual("wind", config.ocr.backend)
self.assertEqual(15.0, config.ocr.timeout_seconds)
self.assertEqual("http://10.200.131.42/OCR/V2", config.ocr.wind.url)
self.assertEqual("Wind.QC.AI.Interface", config.ocr.wind.app_id)
self.assertEqual("0000", config.ocr.wind.biz_id)
self.assertEqual("Wind.QC.AI.Interface", config.ocr.wind.app_link)
self.assertEqual("", config.ocr.baidu.api_key)
self.assertEqual("", config.ocr.baidu.secret_key)
```

Add:

```python
def test_loads_explicit_baidu_ocr_configuration(self) -> None:
    path = self._write_config(
        {
            "generated_dir": "generated",
            "published_flows_dir": "flows",
            "log_dir": "var/rpa_engine/logs",
            "log_retention_days": 15,
            "ocr": {
                "backend": "baidu",
                "timeout_seconds": 8.5,
                "wind": {
                    "url": "http://wind.test/OCR/V2",
                    "app_id": "app",
                    "biz_id": "biz",
                    "app_link": "link",
                },
                "baidu": {
                    "api_key": "test-ak",
                    "secret_key": "test-sk",
                },
            },
        }
    )

    config = EngineConfig.load(path, portable_root=self.root)

    self.assertEqual("baidu", config.ocr.backend)
    self.assertEqual(8.5, config.ocr.timeout_seconds)
    self.assertEqual("test-ak", config.ocr.baidu.api_key)
    self.assertEqual("test-sk", config.ocr.baidu.secret_key)
    self.assertEqual("http://wind.test/OCR/V2", config.ocr.wind.url)
```

- [ ] **Step 2: Run the focused tests and verify the missing field fails**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_portable_config.EngineConfigTests.test_load_resolves_relative_paths_from_portable_root_without_creating_them tests.test_portable_config.EngineConfigTests.test_loads_explicit_baidu_ocr_configuration -v
```

Expected: failures because `EngineConfig` has no `ocr` field.

- [ ] **Step 3: Add failing validation and environment override tests**

Add:

```python
def test_baidu_backend_requires_effective_credentials(self) -> None:
    for baidu in (
        {},
        {"api_key": "ak", "secret_key": ""},
        {"api_key": "", "secret_key": "sk"},
    ):
        with self.subTest(baidu=baidu):
            path = self._write_config(
                {
                    "ocr": {
                        "backend": "baidu",
                        "baidu": baidu,
                    }
                }
            )
            with patch.dict("os.environ", {}, clear=True):
                with self.assertRaisesRegex(
                    EngineConfigError, "百度 OCR.*api_key.*secret_key"
                ):
                    EngineConfig.load(path, portable_root=self.root)

def test_ocr_environment_variables_override_json_before_validation(self) -> None:
    path = self._write_config(
        {
            "ocr": {
                "backend": "wind",
                "timeout_seconds": 15,
                "wind": {"url": "http://json.test/OCR/V2"},
                "baidu": {"api_key": "", "secret_key": ""},
            }
        }
    )
    with patch.dict(
        "os.environ",
        {
            "RPA_OCR_BACKEND": "baidu",
            "RPA_OCR_TIMEOUT": "9.5",
            "RPA_OCR_URL": "http://env.test/OCR/V2",
            "RPA_BAIDU_OCR_API_KEY": "env-ak",
            "RPA_BAIDU_OCR_SECRET_KEY": "env-sk",
        },
        clear=False,
    ):
        config = EngineConfig.load(path, portable_root=self.root)

    self.assertEqual("baidu", config.ocr.backend)
    self.assertEqual(9.5, config.ocr.timeout_seconds)
    self.assertEqual("http://env.test/OCR/V2", config.ocr.wind.url)
    self.assertEqual("env-ak", config.ocr.baidu.api_key)
    self.assertEqual("env-sk", config.ocr.baidu.secret_key)

def test_invalid_ocr_backend_timeout_and_shape_are_rejected(self) -> None:
    values = [
        {"ocr": []},
        {"ocr": {"backend": "other"}},
        {"ocr": {"timeout_seconds": 0}},
        {"ocr": {"timeout_seconds": True}},
        {"ocr": {"wind": []}},
        {"ocr": {"baidu": []}},
    ]
    for value in values:
        with self.subTest(value=value):
            path = self._write_config(value)
            with self.assertRaises(EngineConfigError):
                EngineConfig.load(path, portable_root=self.root)
```

Also import:

```python
from rpa.engine_config import EngineConfig, EngineConfigError
```

- [ ] **Step 4: Run validation tests and verify they fail for missing implementation**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_portable_config.EngineConfigTests.test_baidu_backend_requires_effective_credentials tests.test_portable_config.EngineConfigTests.test_ocr_environment_variables_override_json_before_validation tests.test_portable_config.EngineConfigTests.test_invalid_ocr_backend_timeout_and_shape_are_rejected -v
```

Expected: failures because OCR configuration is not loaded or validated.

- [ ] **Step 5: Implement immutable OCR configuration**

In `rpa/engine_config.py`, add `import math` and `import os`, then add before `EngineConfig`:

```python
DEFAULT_WIND_OCR_URL = "http://10.200.131.42/OCR/V2"


@dataclass(frozen=True)
class WindOcrConfig:
    url: str = DEFAULT_WIND_OCR_URL
    app_id: str = "Wind.QC.AI.Interface"
    biz_id: str = "0000"
    app_link: str = "Wind.QC.AI.Interface"


@dataclass(frozen=True)
class BaiduOcrConfig:
    api_key: str = ""
    secret_key: str = ""


@dataclass(frozen=True)
class OcrConfig:
    backend: str = "wind"
    timeout_seconds: float = 15.0
    wind: WindOcrConfig = WindOcrConfig()
    baidu: BaiduOcrConfig = BaiduOcrConfig()
```

Add to `EngineConfig` after `log_retention_days`:

```python
ocr: OcrConfig = OcrConfig()
```

In `EngineConfig.load`, after checking the root JSON object, call:

```python
ocr = _load_ocr_config(raw.get("ocr", {}))
```

Pass `ocr=ocr` when constructing `EngineConfig`.

Add:

```python
def _load_ocr_config(value: Any) -> OcrConfig:
    if not isinstance(value, dict):
        raise EngineConfigError("ocr 必须是 JSON 对象")
    wind_raw = value.get("wind", {})
    baidu_raw = value.get("baidu", {})
    if not isinstance(wind_raw, dict):
        raise EngineConfigError("ocr.wind 必须是 JSON 对象")
    if not isinstance(baidu_raw, dict):
        raise EngineConfigError("ocr.baidu 必须是 JSON 对象")

    backend_value = os.environ.get(
        "RPA_OCR_BACKEND", value.get("backend", "wind")
    )
    backend = _string(backend_value, "ocr.backend").lower()
    if backend not in {"wind", "baidu"}:
        raise EngineConfigError("ocr.backend 只允许 wind 或 baidu")

    timeout_value: Any = os.environ.get(
        "RPA_OCR_TIMEOUT", value.get("timeout_seconds", 15)
    )
    timeout_seconds = _positive_float(
        timeout_value, "ocr.timeout_seconds"
    )
    wind = WindOcrConfig(
        url=_string(
            os.environ.get(
                "RPA_OCR_URL",
                wind_raw.get("url", DEFAULT_WIND_OCR_URL),
            ),
            "ocr.wind.url",
        ),
        app_id=_string(
            wind_raw.get("app_id", "Wind.QC.AI.Interface"),
            "ocr.wind.app_id",
            allow_empty=True,
        ),
        biz_id=_string(
            wind_raw.get("biz_id", "0000"),
            "ocr.wind.biz_id",
            allow_empty=True,
        ),
        app_link=_string(
            wind_raw.get("app_link", "Wind.QC.AI.Interface"),
            "ocr.wind.app_link",
            allow_empty=True,
        ),
    )
    baidu = BaiduOcrConfig(
        api_key=_string(
            os.environ.get(
                "RPA_BAIDU_OCR_API_KEY",
                baidu_raw.get("api_key", ""),
            ),
            "ocr.baidu.api_key",
            allow_empty=True,
        ),
        secret_key=_string(
            os.environ.get(
                "RPA_BAIDU_OCR_SECRET_KEY",
                baidu_raw.get("secret_key", ""),
            ),
            "ocr.baidu.secret_key",
            allow_empty=True,
        ),
    )
    if backend == "baidu" and (
        not baidu.api_key or not baidu.secret_key
    ):
        raise EngineConfigError(
            "百度 OCR 配置必须同时提供 api_key 和 secret_key"
        )
    return OcrConfig(
        backend=backend,
        timeout_seconds=timeout_seconds,
        wind=wind,
        baidu=baidu,
    )


def _string(value: Any, field: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str):
        raise EngineConfigError(f"{field} 必须是字符串")
    normalized = value.strip()
    if not allow_empty and not normalized:
        raise EngineConfigError(f"{field} 不能为空")
    return normalized


def _positive_float(value: Any, field: str) -> float:
    try:
        parsed = float(value)
    except (TypeError, ValueError) as exc:
        raise EngineConfigError(f"{field} 必须是正数") from exc
    if isinstance(value, bool) or not math.isfinite(parsed) or parsed <= 0:
        raise EngineConfigError(f"{field} 必须是正数")
    return parsed
```

In `rpa/config.py`, replace the current OCR constant definitions with:

```python
OCR_CONFIG = ENGINE_CONFIG.ocr
OCR_URL: str = OCR_CONFIG.wind.url
OCR_APP_ID: str = OCR_CONFIG.wind.app_id
OCR_BIZ_ID: str = OCR_CONFIG.wind.biz_id
OCR_APP_LINK: str = OCR_CONFIG.wind.app_link
OCR_TIMEOUT: float = OCR_CONFIG.timeout_seconds
```

- [ ] **Step 6: Update committed configuration files**

Add this object after `log_retention_days` in both `config/rpa_engine.json` and `config/rpa_engine.example.json`, adding the preceding comma:

```json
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
```

Do not copy values from `百度ocr接口.txt`.

- [ ] **Step 7: Run all portable configuration tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_portable_config -v
```

Expected: all tests report `OK`.

- [ ] **Step 8: Commit OCR configuration**

```powershell
git add rpa/engine_config.py rpa/config.py config/rpa_engine.json config/rpa_engine.example.json tests/test_portable_config.py
git commit -m "feat(ocr): configure provider backend"
```

---

### Task 2: Parse Baidu OCR Results into the Common Model

**Files:**
- Modify: `rpa/util/ocrutil.py`
- Modify: `tests/smoke_image_ocr.py`

**Interfaces:**
- Consumes: A decoded Baidu response with `words_result`.
- Produces: Existing `extract_text_items(ocr_result: Any) -> list[OcrTextItem]` with Baidu support.

- [ ] **Step 1: Add a minimal Baidu response fixture and failing parser test**

Add to `tests/smoke_image_ocr.py`:

```python
BAIDU_GENERAL = {
    "words_result": [
        {
            "words": "_Alice",
            "location": {
                "top": 7,
                "left": 977,
                "width": 47,
                "height": 15,
            },
        },
        {
            "words": "栏目及内容搜索",
            "location": {
                "top": 92,
                "left": 3,
                "width": 128,
                "height": 21,
            },
        },
    ],
    "words_result_num": 2,
    "log_id": "offline-fixture",
}


def test_parse_baidu_general() -> None:
    items = extract_text_items(BAIDU_GENERAL)
    assert [item.text for item in items] == [
        "_Alice",
        "栏目及内容搜索",
    ], items
    assert items[0].bbox == (977.0, 7.0, 1024.0, 22.0)
    assert items[0].center == (1000, 14)
    assert items[0].confidence is None
```

Call `test_parse_baidu_general()` from `main()`.

- [ ] **Step 2: Run the test and verify the parser returns no items**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.smoke_image_ocr.test_parse_baidu_general -v
```

Expected: FAIL because lowercase `words` and `location` are not parsed.

- [ ] **Step 3: Implement explicit Baidu parsing**

Add before `iter_ocr_items` in `rpa/util/ocrutil.py`:

```python
def get_baidu_words_result(obj: Any) -> list[Any] | None:
    if not isinstance(obj, dict):
        return None
    value = obj.get("words_result")
    return value if isinstance(value, list) else None


def iter_baidu_items(words_result: list[Any]):
    for value in words_result:
        if not isinstance(value, dict):
            continue
        text = value.get("words")
        location = value.get("location")
        if not isinstance(text, str) or not text:
            continue
        if not isinstance(location, dict):
            continue
        try:
            left = float(location["left"])
            top = float(location["top"])
            width = float(location["width"])
            height = float(location["height"])
        except (KeyError, TypeError, ValueError):
            continue
        if width < 0 or height < 0:
            continue
        yield OcrTextItem(
            text=text,
            bbox=(left, top, left + width, top + height),
            confidence=None,
        )
```

At the top of `iter_ocr_items` add:

```python
baidu_words = get_baidu_words_result(obj)
if baidu_words is not None:
    yield from iter_baidu_items(baidu_words)
    return
```

- [ ] **Step 4: Run parser and existing OCR smoke tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.smoke_image_ocr -v
```

Expected: Wind raw, legacy proxy, and Baidu parsing tests all report `OK`.

- [ ] **Step 5: Commit common Baidu parsing**

```powershell
git add rpa/util/ocrutil.py tests/smoke_image_ocr.py
git commit -m "feat(ocr): parse baidu text locations"
```

---

### Task 3: Implement Wind and Baidu Provider Protocols

**Files:**
- Create: `rpa/util/ocr_errors.py`
- Create: `rpa/util/ocr_providers.py`
- Create: `tests/test_ocr_providers.py`

**Interfaces:**
- Consumes: `OcrConfig`, image path, injected monotonic clock, and injected form POST function.
- Produces:
  - `OcrProviderError`
  - `OcrTransportError`
  - `OcrAuthenticationError`
  - `OcrServiceError`
  - `WindOcrProvider.recognize(image_path) -> list[OcrTextItem]`
  - `BaiduOcrProvider.recognize(image_path) -> list[OcrTextItem]`
  - `get_ocr_provider(config: OcrConfig, wind_url_override: str | None = None)`

- [ ] **Step 1: Write failing Wind provider and Baidu first-call tests**

Create `tests/test_ocr_providers.py`:

```python
from __future__ import annotations

import base64
import tempfile
import unittest
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from rpa.engine_config import BaiduOcrConfig, OcrConfig, WindOcrConfig
from rpa.util.ocr_providers import (
    BAIDU_OCR_URL,
    BAIDU_TOKEN_URL,
    BaiduOcrProvider,
    WindOcrProvider,
)


class FakePost:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, url, fields, timeout):
        self.calls.append((url, dict(fields), timeout))
        return self.responses.pop(0)


def image(root: Path, content: bytes = b"image-bytes") -> Path:
    path = root / "screen.png"
    path.write_bytes(content)
    return path


class OcrProviderTests(unittest.TestCase):
    def test_wind_provider_preserves_existing_protocol(self) -> None:
        config = OcrConfig(
            backend="wind",
            timeout_seconds=7,
            wind=WindOcrConfig(
                url="http://wind.test/OCR/V2",
                app_id="app",
                biz_id="biz",
                app_link="link",
            ),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            with patch(
                "rpa.util.ocr_providers.call_ocr_api",
                return_value={
                    "Data": {
                        "Prediction": {
                            "TextBlocks": [
                                {
                                    "TextLines": [
                                        {
                                            "Text": "Wind",
                                            "TextRegion": {
                                                "P0": [1, 2],
                                                "P1": [11, 2],
                                                "P2": [11, 12],
                                                "P3": [1, 12],
                                            },
                                        }
                                    ]
                                }
                            ]
                        }
                    }
                },
            ) as call:
                items = WindOcrProvider(config).recognize(path)

        self.assertEqual(["Wind"], [item.text for item in items])
        call.assert_called_once_with(
            path,
            "http://wind.test/OCR/V2",
            timeout=7,
            app_id="app",
            biz_id="biz",
            app_link="link",
        )

    def test_baidu_first_call_fetches_token_then_recognizes(self) -> None:
        post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {
                    "words_result": [
                        {
                            "words": "百度",
                            "location": {
                                "left": 10,
                                "top": 20,
                                "width": 40,
                                "height": 16,
                            },
                        }
                    ]
                },
            ]
        )
        config = OcrConfig(
            backend="baidu",
            timeout_seconds=6,
            baidu=BaiduOcrConfig("ak-value", "sk-value"),
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir))
            provider = BaiduOcrProvider(
                config,
                post_form=post,
            )
            items = provider.recognize(path)

        self.assertEqual(["百度"], [item.text for item in items])
        self.assertEqual(2, len(post.calls))
        token_url, token_fields, token_timeout = post.calls[0]
        self.assertEqual(BAIDU_TOKEN_URL, token_url)
        self.assertEqual(
            {
                "grant_type": "client_credentials",
                "client_id": "ak-value",
                "client_secret": "sk-value",
            },
            token_fields,
        )
        self.assertEqual(6, token_timeout)
        ocr_url, ocr_fields, _ = post.calls[1]
        self.assertEqual(
            "token-1",
            parse_qs(urlsplit(ocr_url).query)["access_token"][0],
        )
        self.assertEqual(
            base64.b64encode(b"image-bytes").decode("ascii"),
            ocr_fields["image"],
        )
        self.assertTrue(ocr_url.startswith(BAIDU_OCR_URL))

    def test_baidu_rejects_oversize_encoded_image_before_http(self) -> None:
        post = FakePost([])
        with tempfile.TemporaryDirectory() as temp_dir:
            path = image(Path(temp_dir), b"large-enough-for-test")
            with patch(
                "rpa.util.ocr_providers.BAIDU_ENCODED_IMAGE_LIMIT",
                10,
            ):
                with self.assertRaisesRegex(
                    OcrServiceError, "4 MiB"
                ):
                    BaiduOcrProvider(
                        OcrConfig(
                            backend="baidu",
                            baidu=BaiduOcrConfig("ak", "sk"),
                        ),
                        post_form=post,
                    ).recognize(path)
        self.assertEqual([], post.calls)

    def test_baidu_token_response_requires_access_token(self) -> None:
        post = FakePost([{"expires_in": 2592000}])
        with tempfile.TemporaryDirectory() as temp_dir:
            with self.assertRaisesRegex(
                OcrAuthenticationError, "access_token"
            ):
                BaiduOcrProvider(
                    OcrConfig(
                        backend="baidu",
                        baidu=BaiduOcrConfig("ak", "sk"),
                    ),
                    post_form=post,
                ).recognize(image(Path(temp_dir)))

    def test_form_transport_urlencodes_fields_and_sets_headers(self) -> None:
        from rpa.util.ocr_providers import _post_form

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return b'{"ok":true}'

        with patch(
            "rpa.util.ocr_providers.request.urlopen",
            return_value=Response(),
        ) as opened:
            result = _post_form(
                "https://example.test/ocr",
                {"image": "a+b/c="},
                7,
            )
        sent = opened.call_args.args[0]
        self.assertEqual(b"image=a%2Bb%2Fc%3D", sent.data)
        self.assertEqual(
            "application/x-www-form-urlencoded",
            sent.get_header("Content-type"),
        )
        self.assertEqual("application/json", sent.get_header("Accept"))
        self.assertEqual(7, opened.call_args.kwargs["timeout"])
        self.assertEqual({"ok": True}, result)
```

Import `OcrAuthenticationError` and `OcrServiceError` from
`rpa.util.ocr_errors`.

- [ ] **Step 2: Run the new provider tests and verify module import failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers -v
```

Expected: import error because `rpa.util.ocr_providers` does not exist.

- [ ] **Step 3: Add shared typed OCR errors**

Create `rpa/util/ocr_errors.py`:

```python
from __future__ import annotations


class OcrProviderError(RuntimeError):
    pass


class OcrTransportError(OcrProviderError):
    pass


class OcrAuthenticationError(OcrProviderError):
    pass


class OcrServiceError(OcrProviderError):
    def __init__(self, message: str, *, code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
```

Modify `rpa/util/ocrutil.py` to import `OcrServiceError` and `OcrTransportError`. In `call_ocr_api`, replace the HTTP/URL error raises with:

```python
except HTTPError as exc:
    body = exc.read().decode("utf-8", errors="replace")
    raise OcrTransportError(
        f"Wind OCR HTTP error: status={exc.code}, body={body[:500]}"
    ) from None
except URLError as exc:
    raise OcrTransportError(f"Wind OCR request failed: {exc.reason}") from None
```

Replace the Wind business-failure raise with:

```python
if isinstance(result, dict) and result.get("Result") is False:
    message = result.get("ErrInfo") or result.get("ErrDetail")
    raise OcrServiceError(f"Wind OCR returned failure: {message}")
```

Wrap invalid response JSON:

```python
try:
    result = json.loads(body)
except json.JSONDecodeError as exc:
    raise OcrServiceError("Wind OCR returned invalid JSON") from exc
```

This preserves Wind protocol while allowing `ocr_anchor` to retry transport failures only.

- [ ] **Step 4: Implement provider classes and form transport**

Create `rpa/util/ocr_providers.py`:

```python
from __future__ import annotations

import base64
import json
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol
from urllib import parse, request
from urllib.error import HTTPError, URLError

from rpa.engine_config import OcrConfig
from rpa.util.ocr_errors import (
    OcrAuthenticationError,
    OcrProviderError,
    OcrServiceError,
    OcrTransportError,
)
from rpa.util.ocrutil import (
    OcrTextItem,
    call_ocr_api,
    extract_text_items,
)


BAIDU_TOKEN_URL = "https://aip.baidubce.com/oauth/2.0/token"
BAIDU_OCR_URL = "https://aip.baidubce.com/rest/2.0/ocr/v1/general"
BAIDU_ENCODED_IMAGE_LIMIT = 4 * 1024 * 1024

FormPost = Callable[[str, Mapping[str, str], float], Any]


class OcrProvider(Protocol):
    def recognize(self, image_path: str | Path) -> list[OcrTextItem]:
        ...


class WindOcrProvider:
    def __init__(
        self,
        config: OcrConfig,
        *,
        url_override: str | None = None,
    ) -> None:
        self._config = config
        self._url = url_override or config.wind.url

    def recognize(self, image_path: str | Path) -> list[OcrTextItem]:
        result = call_ocr_api(
            Path(image_path),
            self._url,
            timeout=self._config.timeout_seconds,
            app_id=self._config.wind.app_id,
            biz_id=self._config.wind.biz_id,
            app_link=self._config.wind.app_link,
        )
        return extract_text_items(result)


class BaiduOcrProvider:
    def __init__(
        self,
        config: OcrConfig,
        *,
        post_form: FormPost | None = None,
    ) -> None:
        if not config.baidu.api_key or not config.baidu.secret_key:
            raise OcrAuthenticationError(
                "百度 OCR 配置缺少 API Key 或 Secret Key"
            )
        self._config = config
        self._post_form = post_form or _post_form

    def recognize(self, image_path: str | Path) -> list[OcrTextItem]:
        path = Path(image_path)
        if not path.is_file():
            raise FileNotFoundError(f"image file not found: {path}")
        image_value = base64.b64encode(path.read_bytes()).decode("ascii")
        encoded_image = parse.urlencode({"image": image_value}).encode(
            "ascii"
        )
        if len(encoded_image) > BAIDU_ENCODED_IMAGE_LIMIT:
            raise OcrServiceError(
                "百度 OCR 图片经 URL 编码后不能超过 4 MiB"
            )

        token = self._fetch_token()
        result = self._request_ocr(token, image_value)
        _raise_baidu_error(
            result,
            secrets=(
                self._config.baidu.api_key,
                self._config.baidu.secret_key,
                token,
            ),
        )
        return extract_text_items(result)

    def _fetch_token(self) -> str:
        result = self._post_form(
            BAIDU_TOKEN_URL,
            {
                "grant_type": "client_credentials",
                "client_id": self._config.baidu.api_key,
                "client_secret": self._config.baidu.secret_key,
            },
            self._config.timeout_seconds,
        )
        token = result.get("access_token") if isinstance(result, dict) else None
        if not isinstance(token, str) or not token:
            raise OcrAuthenticationError(
                "百度 OCR Token 接口未返回有效 access_token"
            )
        return token

    def _request_ocr(self, token: str, image_value: str) -> Any:
        url = f"{BAIDU_OCR_URL}?{parse.urlencode({'access_token': token})}"
        return self._post_form(
            url,
            {"image": image_value},
            self._config.timeout_seconds,
        )


@lru_cache(maxsize=8)
def get_ocr_provider(
    config: OcrConfig,
    wind_url_override: str | None = None,
) -> OcrProvider:
    if config.backend == "wind":
        return WindOcrProvider(config, url_override=wind_url_override)
    if wind_url_override is not None:
        raise OcrProviderError(
            "url override 只适用于 Wind OCR 后端"
        )
    if config.backend == "baidu":
        return BaiduOcrProvider(config)
    raise OcrProviderError(f"不支持的 OCR 后端: {config.backend}")


def _post_form(
    url: str,
    fields: Mapping[str, str],
    timeout: float,
) -> Any:
    data = parse.urlencode(fields).encode("ascii")
    req = request.Request(
        url,
        data=data,
        headers={
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as response:
            body = response.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise OcrTransportError(
            f"OCR HTTP 错误: status={exc.code}, body={_safe_body(body)}"
        ) from None
    except (URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", None) or type(exc).__name__
        raise OcrTransportError(f"OCR 网络请求失败: {reason}") from None
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise OcrServiceError("OCR 服务返回的不是有效 JSON") from exc


def _error_code(result: Any) -> int | None:
    if not isinstance(result, dict):
        return None
    value = result.get("error_code")
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _raise_baidu_error(
    result: Any,
    *,
    secrets: tuple[str, ...] = (),
) -> None:
    code = _error_code(result)
    if code is None:
        if not isinstance(result, dict):
            raise OcrServiceError("百度 OCR 响应格式无效")
        return
    message = result.get("error_msg")
    safe_message = message[:300] if isinstance(message, str) else "未知错误"
    for secret in secrets:
        if secret:
            safe_message = safe_message.replace(secret, "<redacted>")
    raise OcrServiceError(
        f"百度 OCR 调用失败: code={code}, message={safe_message}",
        code=code,
    )
```

Add `import re` and include this helper in the initial implementation rather than waiting for a later hardening pass:

```python
def _safe_body(body: str) -> str:
    if not body:
        return ""
    result = body[:500]
    for key in (
        "access_token",
        "refresh_token",
        "client_secret",
        "client_id",
    ):
        result = re.sub(
            rf'(?i)("{key}"\s*:\s*")[^"]+',
            rf'\1<redacted>',
            result,
        )
    return result
```

The default Baidu transport intentionally uses normal `urlopen` proxy handling. Keep the existing Wind implementation's explicit no-proxy behavior inside `call_ocr_api`.

- [ ] **Step 5: Run provider tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers -v
```

Expected: Wind compatibility and first Baidu token/OCR flow report `OK`.

- [ ] **Step 6: Commit base Provider protocols**

```powershell
git add rpa/util/ocr_errors.py rpa/util/ocrutil.py rpa/util/ocr_providers.py tests/test_ocr_providers.py
git commit -m "feat(ocr): add wind and baidu providers"
```

---

### Task 4: Verify Token Cache, Refresh, Concurrency, and Secret Safety

**Files:**
- Modify: `tests/test_ocr_providers.py`
- Modify: `rpa/util/ocr_providers.py`

**Interfaces:**
- Consumes: `BaiduOcrProvider` from Task 3.
- Produces: Verified 10-day cache, restart semantics, early invalidation recovery, single-refresh concurrency, and redacted transport errors.

- [ ] **Step 1: Add failing cache, short-expiry, restart, and concurrency tests**

Add imports:

```python
import threading
import time
```

Add:

```python
class Clock:
    def __init__(self, value: float = 0.0) -> None:
        self.value = value

    def __call__(self) -> float:
        return self.value


def baidu_config() -> OcrConfig:
    return OcrConfig(
        backend="baidu",
        timeout_seconds=6,
        baidu=BaiduOcrConfig("ak-value", "sk-value"),
    )
```

Add to `OcrProviderTests`:

```python
def test_token_is_reused_for_ten_days_then_refreshed(self) -> None:
    clock = Clock(100)
    post = FakePost(
        [
            {"access_token": "token-1", "expires_in": 2592000},
            {"words_result": []},
            {"words_result": []},
            {"access_token": "token-2", "expires_in": 2592000},
            {"words_result": []},
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        provider = BaiduOcrProvider(
            baidu_config(), post_form=post, monotonic=clock
        )
        provider.recognize(path)
        clock.value += 10 * 24 * 60 * 60 - 1
        provider.recognize(path)
        clock.value += 2
        provider.recognize(path)

    token_calls = [
        call for call in post.calls if call[0] == BAIDU_TOKEN_URL
    ]
    self.assertEqual(2, len(token_calls))

def test_token_respects_shorter_expires_in_with_safety_margin(self) -> None:
    clock = Clock(100)
    post = FakePost(
        [
            {"access_token": "token-1", "expires_in": 600},
            {"words_result": []},
            {"words_result": []},
            {"access_token": "token-2", "expires_in": 600},
            {"words_result": []},
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        provider = BaiduOcrProvider(
            baidu_config(), post_form=post, monotonic=clock
        )
        provider.recognize(path)
        clock.value += 299
        provider.recognize(path)
        clock.value += 2
        provider.recognize(path)
    token_calls = [
        call for call in post.calls if call[0] == BAIDU_TOKEN_URL
    ]
    self.assertEqual(2, len(token_calls))

def test_missing_expires_in_uses_ten_day_cache(self) -> None:
    clock = Clock(100)
    post = FakePost(
        [
            {"access_token": "token-1"},
            {"words_result": []},
            {"words_result": []},
            {"access_token": "token-2"},
            {"words_result": []},
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        provider = BaiduOcrProvider(
            baidu_config(), post_form=post, monotonic=clock
        )
        provider.recognize(path)
        clock.value += 10 * 24 * 60 * 60 - 1
        provider.recognize(path)
        clock.value += 2
        provider.recognize(path)
    token_calls = [
        call for call in post.calls if call[0] == BAIDU_TOKEN_URL
    ]
    self.assertEqual(2, len(token_calls))

def test_invalid_expires_in_is_rejected(self) -> None:
    for value in (True, 0, "invalid"):
        with self.subTest(value=value):
            post = FakePost(
                [{"access_token": "token-1", "expires_in": value}]
            )
            with tempfile.TemporaryDirectory() as temp_dir:
                with self.assertRaisesRegex(
                    OcrAuthenticationError, "expires_in"
                ):
                    BaiduOcrProvider(
                        baidu_config(), post_form=post
                    ).recognize(image(Path(temp_dir)))

def test_new_provider_instance_fetches_token_after_restart(self) -> None:
    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        first_post = FakePost(
            [
                {"access_token": "token-1", "expires_in": 2592000},
                {"words_result": []},
            ]
        )
        second_post = FakePost(
            [
                {"access_token": "token-2", "expires_in": 2592000},
                {"words_result": []},
            ]
        )
        BaiduOcrProvider(
            baidu_config(), post_form=first_post
        ).recognize(path)
        BaiduOcrProvider(
            baidu_config(), post_form=second_post
        ).recognize(path)

    self.assertEqual(BAIDU_TOKEN_URL, first_post.calls[0][0])
    self.assertEqual(BAIDU_TOKEN_URL, second_post.calls[0][0])

def test_concurrent_first_calls_fetch_one_token(self) -> None:
    lock = threading.Lock()
    token_calls = 0

    def post(url, fields, timeout):
        nonlocal token_calls
        if url == BAIDU_TOKEN_URL:
            with lock:
                token_calls += 1
            time.sleep(0.05)
            return {"access_token": "token-1", "expires_in": 2592000}
        return {"words_result": []}

    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        provider = BaiduOcrProvider(
            baidu_config(), post_form=post
        )
        errors = []

        def invoke():
            try:
                provider.recognize(path)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=invoke) for _ in range(5)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

    self.assertEqual([], errors)
    self.assertEqual(1, token_calls)
```

Import `OcrAuthenticationError`.

- [ ] **Step 2: Run cache tests and verify expected failures**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers.OcrProviderTests.test_token_is_reused_for_ten_days_then_refreshed tests.test_ocr_providers.OcrProviderTests.test_token_respects_shorter_expires_in_with_safety_margin tests.test_ocr_providers.OcrProviderTests.test_missing_expires_in_uses_ten_day_cache tests.test_ocr_providers.OcrProviderTests.test_invalid_expires_in_is_rejected tests.test_ocr_providers.OcrProviderTests.test_new_provider_instance_fetches_token_after_restart tests.test_ocr_providers.OcrProviderTests.test_concurrent_first_calls_fetch_one_token -v
```

Expected: reuse, short-expiry, missing-expiry, invalid-expiry, and concurrency tests fail because Task 3 fetches a Token for every OCR request and does not validate `expires_in`. The new-instance test passes.

- [ ] **Step 3: Implement the locked 10-day Token cache**

Add imports and constants to `rpa/util/ocr_providers.py`:

```python
import threading
import time

TOKEN_CACHE_SECONDS = 10 * 24 * 60 * 60
TOKEN_SAFETY_SECONDS = 5 * 60
```

Extend `BaiduOcrProvider.__init__`:

```python
monotonic: Callable[[], float] = time.monotonic,
```

and initialize:

```python
self._monotonic = monotonic
self._token: str | None = None
self._token_expires_at = 0.0
self._token_lock = threading.Lock()
```

Change `recognize` to:

```python
token = self._get_token()
```

Add:

```python
def _get_token(self) -> str:
    now = self._monotonic()
    if self._token and now < self._token_expires_at:
        return self._token
    with self._token_lock:
        now = self._monotonic()
        if self._token and now < self._token_expires_at:
            return self._token
        return self._fetch_token(now)
```

Change `_fetch_token` to accept `now: float`, then after validating the Token add:

```python
expires_in = result.get("expires_in")
if expires_in is None:
    ttl = TOKEN_CACHE_SECONDS
else:
    if isinstance(expires_in, bool):
        raise OcrAuthenticationError(
            "百度 OCR Token expires_in 无效"
        )
    try:
        parsed_expiry = float(expires_in)
    except (TypeError, ValueError) as exc:
        raise OcrAuthenticationError(
            "百度 OCR Token expires_in 无效"
        ) from exc
    if not math.isfinite(parsed_expiry) or parsed_expiry <= 0:
        raise OcrAuthenticationError(
            "百度 OCR Token expires_in 无效"
        )
    ttl = min(
        TOKEN_CACHE_SECONDS,
        max(0.0, parsed_expiry - TOKEN_SAFETY_SECONDS),
    )
self._token = token
self._token_expires_at = now + ttl
return token
```

Add `import math`. Remove the old immediate `return token`.

- [ ] **Step 4: Run cache tests and verify they pass**

Run the Step 2 command again.

Expected: all six tests report `OK`.

- [ ] **Step 5: Add failing invalid-token and single-refresh tests**

Add:

```python
def test_error_110_refreshes_token_and_retries_ocr_once(self) -> None:
    post = FakePost(
        [
            {"access_token": "token-1", "expires_in": 2592000},
            {"error_code": 110, "error_msg": "invalid"},
            {"access_token": "token-2", "expires_in": 2592000},
            {
                "words_result": [
                    {
                        "words": "成功",
                        "location": {
                            "left": 1,
                            "top": 2,
                            "width": 10,
                            "height": 8,
                        },
                    }
                ]
            },
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        items = BaiduOcrProvider(
            baidu_config(), post_form=post
        ).recognize(image(Path(temp_dir)))
    self.assertEqual(["成功"], [item.text for item in items])
    self.assertEqual(4, len(post.calls))

def test_error_111_refreshes_but_second_failure_is_not_retried(self) -> None:
    post = FakePost(
        [
            {"access_token": "token-1", "expires_in": 2592000},
            {"error_code": 111, "error_msg": "expired"},
            {"access_token": "token-2", "expires_in": 2592000},
            {"error_code": 111, "error_msg": "still expired"},
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        with self.assertRaisesRegex(OcrServiceError, "code=111"):
            BaiduOcrProvider(
                baidu_config(), post_form=post
            ).recognize(image(Path(temp_dir)))
    self.assertEqual(4, len(post.calls))

def test_non_token_error_does_not_refresh_or_fall_back(self) -> None:
    post = FakePost(
        [
            {"access_token": "token-1", "expires_in": 2592000},
            {"error_code": 17, "error_msg": "quota"},
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        with self.assertRaisesRegex(OcrServiceError, "code=17"):
            BaiduOcrProvider(
                baidu_config(), post_form=post
            ).recognize(image(Path(temp_dir)))
    self.assertEqual(2, len(post.calls))
```

Import `OcrServiceError`.

- [ ] **Step 6: Run invalid-token tests and verify refresh cases fail**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers.OcrProviderTests.test_error_110_refreshes_token_and_retries_ocr_once tests.test_ocr_providers.OcrProviderTests.test_error_111_refreshes_but_second_failure_is_not_retried tests.test_ocr_providers.OcrProviderTests.test_non_token_error_does_not_refresh_or_fall_back -v
```

Expected: `110` and `111` refresh tests fail because Task 3 raises the first service error; the non-token error test passes.

- [ ] **Step 7: Implement rejected-Token refresh exactly once**

Add:

```python
TOKEN_ERROR_CODES = {110, 111}
```

After the first `_request_ocr` in `recognize`, add:

```python
if _error_code(result) in TOKEN_ERROR_CODES:
    token = self._refresh_rejected_token(token)
    result = self._request_ocr(token, image_value)
```

Add:

```python
def _refresh_rejected_token(self, rejected_token: str) -> str:
    with self._token_lock:
        if self._token and self._token != rejected_token:
            return self._token
        self._token = None
        self._token_expires_at = 0.0
        return self._fetch_token(self._monotonic())
```

The final `_raise_baidu_error` remains after this block, so a second `110/111` is raised without another loop.

- [ ] **Step 8: Add concurrent refresh and secret-safety tests**

Add:

```python
def test_concurrent_invalid_token_causes_one_refresh(self) -> None:
    lock = threading.Lock()
    barrier = threading.Barrier(5)
    token_calls = 0
    token_one_ocr_calls = 0

    def post(url, fields, timeout):
        nonlocal token_calls, token_one_ocr_calls
        if url == BAIDU_TOKEN_URL:
            with lock:
                token_calls += 1
                token = f"token-{token_calls}"
            return {"access_token": token, "expires_in": 2592000}
        token = parse_qs(urlsplit(url).query)["access_token"][0]
        if token == "token-1":
            with lock:
                token_one_ocr_calls += 1
                call_number = token_one_ocr_calls
            if call_number == 1:
                return {"words_result": []}
            barrier.wait(timeout=2)
            return {"error_code": 110, "error_msg": "invalid"}
        return {"words_result": []}

    with tempfile.TemporaryDirectory() as temp_dir:
        path = image(Path(temp_dir))
        provider = BaiduOcrProvider(
            baidu_config(), post_form=post
        )
        provider.recognize(path)
        errors = []
        threads = [
            threading.Thread(
                target=lambda: _capture_error(
                    errors, lambda: provider.recognize(path)
                )
            )
            for _ in range(5)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    self.assertEqual([], errors)
    self.assertEqual(2, token_calls)

def test_errors_do_not_expose_credentials_or_token(self) -> None:
    secrets = ("ak-value", "sk-value", "token-secret")
    post = FakePost(
        [
            {"access_token": "token-secret", "expires_in": 2592000},
            {
                "error_code": 17,
                "error_msg": "ak-value sk-value token-secret",
            },
        ]
    )
    with tempfile.TemporaryDirectory() as temp_dir:
        with self.assertRaises(OcrServiceError) as raised:
            BaiduOcrProvider(
                baidu_config(), post_form=post
            ).recognize(image(Path(temp_dir)))
    message = str(raised.exception)
    for secret in secrets:
        self.assertNotIn(secret, message)

def test_http_body_redaction_removes_authentication_values(self) -> None:
    from rpa.util.ocr_providers import _safe_body

    body = (
        '{"access_token":"token-secret",'
        '"refresh_token":"refresh-secret",'
        '"client_id":"ak-value",'
        '"client_secret":"sk-value"}'
    )
    safe = _safe_body(body)
    for secret in (
        "token-secret",
        "refresh-secret",
        "ak-value",
        "sk-value",
    ):
        self.assertNotIn(secret, safe)
```

Add this module-level test helper:

```python
def _capture_error(errors, operation) -> None:
    try:
        operation()
    except Exception as exc:
        errors.append(exc)
```

- [ ] **Step 9: Run all Provider tests and commit Token behavior**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers -v
```

Expected: all tests report `OK`.

Commit:

```powershell
git add rpa/util/ocr_providers.py tests/test_ocr_providers.py
git commit -m "feat(ocr): manage baidu access tokens"
```

---

### Task 5: Route Runtime and Standalone CLI Through the Selected Provider

**Files:**
- Modify: `rpa/runtime/ocr_anchor.py`
- Modify: `rpa/util/ocrutil.py`
- Modify: `tests/smoke_runtime.py`
- Modify: `tests/test_ocr_providers.py`

**Interfaces:**
- Consumes: `rpa.config.OCR_CONFIG` and `get_ocr_provider`.
- Produces:
  - Runtime backend selection with transport-only retry.
  - `ocrutil --backend wind|baidu`.
  - Offline `--result-json` support for Baidu via Task 2 parser.

- [ ] **Step 1: Replace the old retry test with failing Provider-aware tests**

In `tests/smoke_runtime.py`, replace the test that patches `oa.call_ocr_api` with:

```python
def test_ocr_fast_failure_retries_once() -> None:
    calls = {"n": 0}

    class FlakyProvider:
        def recognize(self, path):
            calls["n"] += 1
            if calls["n"] == 1:
                raise oa.OcrTransportError("connection reset")
            return []

    old = oa.get_ocr_provider
    oa.get_ocr_provider = lambda config, wind_url_override=None: FlakyProvider()
    try:
        items = oa.ocr_image_items("dummy.png")
    finally:
        oa.get_ocr_provider = old
    assert calls["n"] == 2 and items == [], (calls, items)


def test_ocr_business_failure_is_not_retried() -> None:
    calls = {"n": 0}

    class FailedProvider:
        def recognize(self, path):
            calls["n"] += 1
            raise oa.OcrServiceError("quota", code=17)

    old = oa.get_ocr_provider
    oa.get_ocr_provider = lambda config, wind_url_override=None: FailedProvider()
    try:
        try:
            oa.ocr_image_items("dummy.png")
        except oa.OcrServiceError:
            pass
        else:
            raise AssertionError("expected OcrServiceError")
    finally:
        oa.get_ocr_provider = old
    assert calls["n"] == 1, calls
```

Call both functions from `tests/smoke_runtime.py`'s `main()`.

- [ ] **Step 2: Run focused runtime tests and verify import/behavior failure**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.smoke_runtime.test_ocr_fast_failure_retries_once tests.smoke_runtime.test_ocr_business_failure_is_not_retried -v
```

Expected: failures because `ocr_anchor` does not expose Provider exceptions or use `get_ocr_provider`.

- [ ] **Step 3: Route `ocr_anchor` through the Provider**

In `rpa/runtime/ocr_anchor.py`, replace the `ocrutil` network imports with:

```python
from rpa.util.ocr_errors import (
    OcrServiceError,
    OcrTransportError,
)
from rpa.util.ocr_providers import (
    get_ocr_provider,
)
from rpa.util.ocrutil import OcrTextItem, match_score, normalize_text
```

Replace `ocr_image_items` with:

```python
def ocr_image_items(
    path,
    url: Optional[str] = None,
    timeout: Optional[float] = None,
) -> list[OcrTextItem]:
    """图片路径通过配置选中的 OCR Provider 转换为统一文本项。"""
    import time
    from dataclasses import replace
    from rpa import config

    selected = config.OCR_CONFIG
    if timeout is not None:
        selected = replace(selected, timeout_seconds=timeout)
    provider = get_ocr_provider(
        selected,
        wind_url_override=url,
    )
    for attempt in (1, 2):
        started = time.monotonic()
        try:
            return provider.recognize(path)
        except OcrTransportError:
            if attempt == 2 or time.monotonic() - started > 2.0:
                raise
            time.sleep(0.3)
    raise AssertionError("unreachable")
```

Update the module docstring to describe configurable Providers instead of direct Wind OCR.

- [ ] **Step 4: Run runtime smoke tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.smoke_runtime -v
```

Expected: both retry behaviors and all existing runtime tests report `OK`.

- [ ] **Step 5: Add failing CLI backend selection tests**

Add to `tests/test_ocr_providers.py`:

```python
def test_cli_parser_accepts_backend_override(self) -> None:
    from rpa.util.ocrutil import build_arg_parser

    args = build_arg_parser().parse_args(
        ["--image", "screen.png", "--backend", "baidu"]
    )
    self.assertEqual("baidu", args.backend)

def test_factory_rejects_wind_url_override_for_baidu(self) -> None:
    from rpa.util.ocr_providers import (
        OcrProviderError,
        get_ocr_provider,
    )

    get_ocr_provider.cache_clear()
    with self.assertRaisesRegex(OcrProviderError, "只适用于 Wind"):
        get_ocr_provider(
            baidu_config(),
            wind_url_override="http://override.test",
        )
```

- [ ] **Step 6: Run CLI tests and verify `--backend` is missing**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers.OcrProviderTests.test_cli_parser_accepts_backend_override tests.test_ocr_providers.OcrProviderTests.test_factory_rejects_wind_url_override_for_baidu -v
```

Expected: the parser test fails because `--backend` is unknown; the factory test passes.

- [ ] **Step 7: Add CLI backend selection without command-line secrets**

In `rpa/util/ocrutil.py`, add:

```python
parser.add_argument(
    "--backend",
    choices=("wind", "baidu"),
    help="Override the OCR backend selected by rpa_engine.json.",
)
```

Change `--timeout` to `default=None`, so omitting it uses `rpa_engine.json`. Keep `--url`, `--biz-model`, and `--param` for Wind compatibility. In `main`, use this flow:

```python
if args.result_json:
    result = load_ocr_result(args.result_json)
    items = extract_text_items(result)
else:
    from dataclasses import replace
    from rpa import config
    from rpa.util.ocr_providers import get_ocr_provider

    selected = config.OCR_CONFIG
    if args.backend:
        selected = replace(selected, backend=args.backend)
    if selected.backend == "wind" and (
        args.biz_model != "Text" or args.param
    ):
        result = call_ocr_api(
            args.image,
            args.url or selected.wind.url,
            biz_model=args.biz_model,
            timeout=(
                args.timeout
                if args.timeout is not None
                else selected.timeout_seconds
            ),
            param=args.param,
            app_id=selected.wind.app_id,
            biz_id=selected.wind.biz_id,
            app_link=selected.wind.app_link,
        )
        items = extract_text_items(result)
    else:
        if args.timeout is not None:
            selected = replace(
                selected,
                timeout_seconds=args.timeout,
            )
        items = get_ocr_provider(
            selected,
            wind_url_override=args.url or None,
        ).recognize(args.image)
```

Change the parser's `--url` default to `""`; the selected Wind configuration supplies the default. Do not add API Key or Secret Key arguments.

- [ ] **Step 8: Run all OCR and runtime tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_ocr_providers tests.smoke_image_ocr tests.smoke_runtime -v
```

Expected: all tests report `OK`.

- [ ] **Step 9: Commit runtime and CLI integration**

```powershell
git add rpa/runtime/ocr_anchor.py rpa/util/ocrutil.py tests/smoke_runtime.py tests/test_ocr_providers.py
git commit -m "feat(ocr): select configured provider"
```

---

### Task 6: Document Deployment and Run Complete Verification

**Files:**
- Modify: `README.md`
- Modify: `docs/PACKAGING.md`
- Modify: `tests/test_packaging_contract.py`
- Modify: `docs/superpowers/plans/2026-07-24-ocr-provider-backends.md`

**Interfaces:**
- Consumes: Final OCR configuration and runtime behavior.
- Produces: Deployment instructions, credential safety guidance, and full regression evidence.

- [ ] **Step 1: Write a failing documentation contract test**

Add to `PackagingContractTests`:

```python
def test_configurable_ocr_providers_are_documented(self) -> None:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs" / "PACKAGING.md").read_text(encoding="utf-8")
    for text in (readme, guide):
        self.assertIn('"backend": "wind"', text)
        self.assertIn('"backend": "baidu"', text)
        self.assertIn('"api_key": ""', text)
        self.assertIn('"secret_key": ""', text)
        self.assertIn("RPA_BAIDU_OCR_API_KEY", text)
        self.assertIn("RPA_BAIDU_OCR_SECRET_KEY", text)
        self.assertIn("10 天", text)
        self.assertIn("110", text)
        self.assertIn("111", text)
        self.assertIn("修改后重启", text)
        self.assertIn("不会自动回退", text)
```

- [ ] **Step 2: Run the documentation test and verify it fails**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_configurable_ocr_providers_are_documented -v
```

Expected: FAIL because Wind/Baidu configuration is not documented.

- [ ] **Step 3: Update README OCR configuration**

Replace the current short OCR environment-variable section with:

```markdown
OCR 后端在 `config/rpa_engine.json` 的 `ocr` 配置块中选择，默认使用现有 Wind 内部 OCR：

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

无法访问 Wind 内网 OCR 的目标机器可以改成 `"backend": "baidu"`，并在同一配置文件的 `baidu.api_key`、`baidu.secret_key` 中填写目标百度应用的凭据。仓库和示例配置保持空值，禁止提交真实密钥。配置修改后重启程序才会生效。

百度 Access Token 只在当前进程内缓存，最长复用 10 天；程序重启后的第一次调用重新获取。百度返回 Token 无效/过期错误码 `110` 或 `111` 时会刷新 Token 并重试原 OCR 一次。百度失败不会自动回退到 Wind。

也可以使用环境变量覆盖配置：

```powershell
$env:RPA_OCR_BACKEND = "baidu"
$env:RPA_BAIDU_OCR_API_KEY = "<目标机器的 API Key>"
$env:RPA_BAIDU_OCR_SECRET_KEY = "<目标机器的 Secret Key>"
$env:RPA_OCR_TIMEOUT = "15"
```
```

Keep the existing standalone utility examples and add:

```powershell
python -m rpa.util.ocrutil --image path\to\image.png --backend baidu --pretty
```

- [ ] **Step 4: Update packaging/deployment guidance**

In `docs/PACKAGING.md`, add the same JSON OCR block to the engine configuration section. In the troubleshooting section, replace the old `RPA_OCR_URL`-only item with:

```markdown
- OCR：检查 `config/rpa_engine.json` 的 `ocr.backend`。`wind` 检查内部 URL；`baidu` 必须填写 AK/SK 或设置 `RPA_BAIDU_OCR_API_KEY`、`RPA_BAIDU_OCR_SECRET_KEY`。配置修改后重启程序。百度 Token 在进程内最长缓存 10 天，错误码 `110`/`111` 会刷新并重试一次；百度失败不会自动回退 Wind。日志不得包含密钥、Token 或图片 Base64。
```

State that sending screenshots to Baidu is an external data transfer and deployment must confirm data compliance and costs.

- [ ] **Step 5: Run documentation and focused OCR tests**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_packaging_contract.PackagingContractTests.test_configurable_ocr_providers_are_documented tests.test_ocr_providers tests.smoke_image_ocr tests.smoke_runtime -v
```

Expected: all tests report `OK`.

- [ ] **Step 6: Perform security and repository checks**

Run this without printing credential values:

```powershell
git status --short
git diff --name-only
git diff --cached --name-only
git grep -n -E "百度ocr接口|API_KEY =|SECRET_KEY =" -- ':!百度ocr接口.txt'
```

Expected:

- `百度ocr接口.txt` remains untracked.
- No staged or tracked file contains copied real credentials.
- No build/release artifact appears.

- [ ] **Step 7: Run complete verification**

Run:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -p "test_*.py" -v
.\.venv\Scripts\python.exe -m compileall -q rpa tests
git diff --check
```

Run UTF-8/BOM verification:

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; paths=[Path('rpa/engine_config.py'),Path('rpa/config.py'),Path('rpa/util/ocrutil.py'),Path('rpa/util/ocr_providers.py'),Path('rpa/runtime/ocr_anchor.py'),Path('config/rpa_engine.json'),Path('config/rpa_engine.example.json'),Path('tests/test_portable_config.py'),Path('tests/test_ocr_providers.py'),Path('tests/smoke_image_ocr.py'),Path('tests/smoke_runtime.py'),Path('tests/test_packaging_contract.py'),Path('README.md'),Path('docs/PACKAGING.md'),Path('docs/superpowers/plans/2026-07-24-ocr-provider-backends.md')]; [(p.read_bytes().startswith(bytes([0xef,0xbb,0xbf])) and (_ for _ in ()).throw(AssertionError(f'BOM: {p}'))) or p.read_bytes().decode('utf-8') for p in paths]; print('UTF8_NO_BOM_OK')"
```

Expected: full unittest success, compileall success, silent `git diff --check`, and `UTF8_NO_BOM_OK`.

- [ ] **Step 8: Commit documentation and implementation plan**

Stage only the explicit files:

```powershell
git add README.md docs/PACKAGING.md tests/test_packaging_contract.py docs/superpowers/plans/2026-07-24-ocr-provider-backends.md
git commit -m "docs: describe configurable ocr providers"
```

Do not use `git add .`; do not stage `百度ocr接口.txt`.
