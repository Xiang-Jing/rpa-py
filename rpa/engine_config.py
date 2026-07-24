from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rpa.portable import (
    detect_portable_root,
    materialize_config,
    resolve_portable_path,
)


class EngineConfigError(ValueError):
    """Stable error raised when the engine configuration is invalid."""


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


@dataclass(frozen=True)
class EngineConfig:
    portable_root: Path
    config_path: Path
    generated_dir: Path
    published_flows_dir: Path
    log_dir: Path
    log_retention_days: int
    ocr: OcrConfig = OcrConfig()

    @classmethod
    def load(
        cls,
        path: Path | None = None,
        portable_root: Path | None = None,
    ) -> "EngineConfig":
        root = (
            detect_portable_root()
            if portable_root is None
            else Path(portable_root).resolve()
        )
        config_path = root / "config" / "rpa_engine.json" if path is None else Path(path)
        if not config_path.is_absolute():
            config_path = root / config_path
        config_path = config_path.resolve()
        example_path = config_path.with_name(
            f"{config_path.stem}.example{config_path.suffix}"
        )
        try:
            materialize_config(config_path, example_path)
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise EngineConfigError(
                f"无法读取引擎配置文件 {config_path}: {exc}"
            ) from exc
        if not isinstance(raw, dict):
            raise EngineConfigError("引擎配置文件顶层必须是 JSON 对象")
        ocr = _load_ocr_config(raw.get("ocr", {}))

        try:
            generated_dir = resolve_portable_path(
                raw.get("generated_dir", "generated"), root, "generated_dir"
            )
            published_flows_dir = resolve_portable_path(
                raw.get("published_flows_dir", "flows"),
                root,
                "published_flows_dir",
            )
            log_dir = resolve_portable_path(
                raw.get("log_dir", "var/rpa_engine/logs"), root, "log_dir"
            )
        except ValueError as exc:
            raise EngineConfigError(str(exc)) from exc

        return cls(
            portable_root=root,
            config_path=config_path,
            generated_dir=generated_dir,
            published_flows_dir=published_flows_dir,
            log_dir=log_dir,
            log_retention_days=_positive_int(
                raw.get("log_retention_days", 15), "log_retention_days"
            ),
            ocr=ocr,
        )


def _positive_int(value: Any, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise EngineConfigError(f"{field} 必须是正整数")
    return value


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
