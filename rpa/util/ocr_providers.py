from __future__ import annotations

import base64
import json
import math
import re
import threading
import time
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
TOKEN_CACHE_SECONDS = 10 * 24 * 60 * 60
TOKEN_SAFETY_SECONDS = 5 * 60
TOKEN_ERROR_CODES = {110, 111}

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
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if not config.baidu.api_key or not config.baidu.secret_key:
            raise OcrAuthenticationError(
                "百度 OCR 配置缺少 API Key 或 Secret Key"
            )
        self._config = config
        self._post_form = post_form or _post_form
        self._monotonic = monotonic
        self._token: str | None = None
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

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

        token = self._get_token()
        result = self._request_ocr(token, image_value)
        if _error_code(result) in TOKEN_ERROR_CODES:
            token = self._refresh_rejected_token(token)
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

    def _get_token(self) -> str:
        now = self._monotonic()
        if self._token and now < self._token_expires_at:
            return self._token
        with self._token_lock:
            now = self._monotonic()
            if self._token and now < self._token_expires_at:
                return self._token
            return self._fetch_token(now)

    def _fetch_token(self, now: float) -> str:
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

    def _refresh_rejected_token(self, rejected_token: str) -> str:
        with self._token_lock:
            if self._token and self._token != rejected_token:
                return self._token
            self._token = None
            self._token_expires_at = 0.0
            return self._fetch_token(self._monotonic())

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
        raise OcrProviderError("url override 只适用于 Wind OCR 后端")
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
            rf"\1<redacted>",
            result,
        )
    return result
