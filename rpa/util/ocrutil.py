#!/usr/bin/env python3
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib import request
from urllib.error import HTTPError, URLError

from rpa.util.ocr_errors import OcrServiceError, OcrTransportError


TEXT_KEYS = ("Text", "TextContent", "Content", "Value", "LineText", "RawText", "Words")
BBOX_KEYS = (
    "TextRegion",
    "TextBlockRegion",
    "TextBlockMask",
    "Position",
    "Pos",
    "Coord",
    "Coords",
    "Coordinate",
    "Coordinates",
    "Box",
    "BBox",
    "Rect",
    "Polygon",
    "Points",
)


@dataclass(frozen=True)
class OcrTextItem:
    text: str
    bbox: tuple[float, float, float, float]
    confidence: float | None = None

    @property
    def center(self) -> tuple[int, int]:
        x1, y1, x2, y2 = self.bbox
        return int((x1 + x2) / 2), int((y1 + y2) / 2)


@dataclass(frozen=True)
class OcrTextMatch:
    text: str
    bbox: tuple[float, float, float, float]
    center: tuple[int, int]
    score: int
    confidence: float | None = None


def call_ocr_api(
    image_path: str | Path,
    url: str,
    *,
    biz_model: str = "Text",
    timeout: float = 30,
    param: dict[str, Any] | str | None = None,
    app_id: str = "",
    biz_id: str = "",
    app_link: str = "",
    user_id: str = "",
) -> dict[str, Any]:
    image_path = Path(image_path)
    if not image_path.is_file():
        raise FileNotFoundError(f"image file not found: {image_path}")
    if not url:
        raise ValueError("OCR url is required")

    image_base64 = base64.b64encode(image_path.read_bytes()).decode("utf-8")
    payload: dict[str, Any] = {
        "Img": image_base64,
        "BizModel": biz_model,
    }
    if param:
        payload["Param"] = parse_json_value(param, {})

    headers = {
        "Content-Type": "application/json",
        "uuid": str(uuid.uuid4()),
    }
    if app_id:
        headers["X-App-Id"] = app_id
    if biz_id:
        headers["X-Biz-Id"] = biz_id
    if app_link:
        headers["X-App-Link"] = app_link
    if user_id:
        headers["X-User-Id"] = user_id

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = request.Request(url, data=data, headers=headers, method="POST")
    # OCR 服务在内网：直连、不走系统代理——公司代理会拦内网 IP（403 URL not allowed）
    opener = request.build_opener(request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise OcrTransportError(
            f"Wind OCR HTTP error: status={exc.code}, body={body[:500]}"
        ) from None
    except URLError as exc:
        raise OcrTransportError(
            f"Wind OCR request failed: {exc.reason}"
        ) from None

    try:
        result = json.loads(body)
    except json.JSONDecodeError as exc:
        raise OcrServiceError("Wind OCR returned invalid JSON") from exc
    if isinstance(result, dict) and result.get("Result") is False:
        message = result.get("ErrInfo") or result.get("ErrDetail")
        raise OcrServiceError(f"Wind OCR returned failure: {message}")
    return result


def parse_json_value(value: Any, default: Any = None) -> Any:
    if value in (None, ""):
        return default
    if not isinstance(value, str):
        return value
    return json.loads(value)


def normalize_text(value: str) -> str:
    return re.sub(r"\s+", "", value or "").lower()


# 确定/取消按钮带快捷键后缀，OCR 读法五花八门：确定(O)/确定(0)/确定（○）/取消(C)
_DLG_BTN_PAT = re.compile(r"^(确定|取消)[（(]?[0-9a-z○〇]?[)）]?$")
# OCR 有时把并排的两个按钮读成一行：'确定(O)取消(C)'
_DLG_BTN_ROW_PAT = re.compile(r"^确定[（(]?[0-9a-z○〇]?[)）]?取消[（(]?[0-9a-z○〇]?[)）]?$")


def dialog_button_text(value: str) -> str | None:
    """对话框按钮文字归一：'确定(O)'/'确定（○）'/'取消(C)' → '确定'/'取消'。
    判定确定/取消按钮一律走这里，禁止与 '确定' 精确比较——快捷键括号的
    OCR 变体曾让块收尾检测全部落空，生成的脚本丢掉确定点击。非按钮返回 None。"""
    m = _DLG_BTN_PAT.match(normalize_text(value))
    return m.group(1) if m else None


def is_dialog_button_row(value: str) -> bool:
    """并排的 确定/取消 被 OCR 合并成一行（'确定(O)取消(C)'）——它标记按钮行，
    但单凭文字分不清点的是哪个按钮（需再看点击偏移在行内的左右）。"""
    return bool(_DLG_BTN_ROW_PAT.match(normalize_text(value)))


def match_score(candidate: str, target: str) -> int:
    candidate_norm = normalize_text(candidate)
    target_norm = normalize_text(target)
    if not candidate_norm or not target_norm:
        return 0
    if candidate_norm == target_norm:
        return 1000
    if target_norm in candidate_norm:
        return 800 + min(len(target_norm), 199)
    if candidate_norm in target_norm:
        return 500 + min(len(candidate_norm), 199)
    return 0


def find_text_in_obj(obj: Any) -> str:
    if not isinstance(obj, dict):
        return ""
    texts = []
    for key, value in obj.items():
        if key in TEXT_KEYS and isinstance(value, (str, int, float)):
            texts.append(str(value))
    return " ".join(texts)


def bbox_from_value(value: Any) -> tuple[float, float, float, float] | None:
    if isinstance(value, dict):
        lower = {str(key).lower(): item for key, item in value.items()}
        if {"left", "top", "right", "bottom"} <= set(lower):
            return float(lower["left"]), float(lower["top"]), float(lower["right"]), float(lower["bottom"])
        if {"x", "y", "width", "height"} <= set(lower):
            x, y = float(lower["x"]), float(lower["y"])
            return x, y, x + float(lower["width"]), y + float(lower["height"])
        if {"x", "y", "w", "h"} <= set(lower):
            x, y = float(lower["x"]), float(lower["y"])
            return x, y, x + float(lower["w"]), y + float(lower["h"])

        points = []
        for item in value.values():
            if isinstance(item, list) and len(item) >= 2 and all(isinstance(coord, (int, float)) for coord in item[:2]):
                points.append((float(item[0]), float(item[1])))
        if points:
            return bbox_from_points(points)

    if isinstance(value, list):
        if len(value) >= 4 and all(isinstance(item, (int, float)) for item in value[:4]):
            x1, y1, x2, y2 = [float(item) for item in value[:4]]
            if x2 < x1 or y2 < y1:
                return None
            return x1, y1, x2, y2

        points = []
        for item in value:
            if isinstance(item, dict):
                lower = {str(key).lower(): field for key, field in item.items()}
                if "x" in lower and "y" in lower:
                    points.append((float(lower["x"]), float(lower["y"])))
            elif isinstance(item, list) and len(item) >= 2:
                points.append((float(item[0]), float(item[1])))
        if points:
            return bbox_from_points(points)

    return None


def bbox_from_points(points: list[tuple[float, float]]) -> tuple[float, float, float, float]:
    xs = [item[0] for item in points]
    ys = [item[1] for item in points]
    return min(xs), min(ys), max(xs), max(ys)


def find_bbox_in_obj(obj: Any) -> tuple[float, float, float, float] | None:
    if not isinstance(obj, dict):
        return None
    for key in BBOX_KEYS:
        if key in obj:
            bbox = bbox_from_value(obj[key])
            if bbox:
                return bbox
    for value in obj.values():
        bbox = bbox_from_value(value)
        if bbox:
            return bbox
    return None


def get_prediction_text_blocks(obj: Any) -> list[Any] | None:
    if isinstance(obj, dict):
        data = obj.get("Data")
        if isinstance(data, dict):
            prediction = data.get("Prediction")
            if isinstance(prediction, dict) and isinstance(prediction.get("TextBlocks"), list):
                return prediction["TextBlocks"]

        prediction = obj.get("Prediction")
        if isinstance(prediction, dict) and isinstance(prediction.get("TextBlocks"), list):
            return prediction["TextBlocks"]

        if isinstance(obj.get("TextBlocks"), list):
            return obj["TextBlocks"]

        if isinstance(obj.get("TextLines"), list):
            return [obj]

    if isinstance(obj, list) and any(isinstance(item, dict) and isinstance(item.get("TextLines"), list) for item in obj):
        return obj

    return None


def iter_text_line_items(text_blocks: list[Any]):
    for block in text_blocks:
        if not isinstance(block, dict):
            continue
        text_lines = block.get("TextLines")
        if not isinstance(text_lines, list):
            continue
        for line in text_lines:
            if not isinstance(line, dict):
                continue
            text = find_text_in_obj(line)
            bbox = bbox_from_value(line.get("TextRegion")) or find_bbox_in_obj(line)
            confidence = line.get("Confidence")
            if text and bbox:
                yield OcrTextItem(text=text, bbox=bbox, confidence=confidence if isinstance(confidence, (int, float)) else None)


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


def iter_ocr_items(obj: Any):
    baidu_words = get_baidu_words_result(obj)
    if baidu_words is not None:
        yield from iter_baidu_items(baidu_words)
        return

    text_blocks = get_prediction_text_blocks(obj)
    if text_blocks is not None:
        yield from iter_text_line_items(text_blocks)
        return

    if isinstance(obj, dict):
        text = find_text_in_obj(obj)
        bbox = find_bbox_in_obj(obj)
        if text and bbox:
            confidence = obj.get("Confidence")
            yield OcrTextItem(text=text, bbox=bbox, confidence=confidence if isinstance(confidence, (int, float)) else None)
        for value in obj.values():
            yield from iter_ocr_items(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from iter_ocr_items(item)


def extract_text_items(ocr_result: Any) -> list[OcrTextItem]:
    return list(iter_ocr_items(ocr_result))


def find_best_match(items: list[OcrTextItem], target: str) -> OcrTextMatch | None:
    candidates = []
    for item in items:
        score = match_score(item.text, target)
        if score <= 0:
            continue
        center_x, center_y = item.center
        candidates.append((score, center_y, center_x, item))
    if not candidates:
        return None

    score, _, _, item = sorted(candidates, key=lambda value: (-value[0], value[1], value[2]))[0]
    return OcrTextMatch(text=item.text, bbox=item.bbox, center=item.center, score=score, confidence=item.confidence)


def load_ocr_result(path: str | Path) -> Any:
    with Path(path).open("r", encoding="utf-8") as file:
        return json.load(file)


def dump_items(items: list[OcrTextItem]) -> list[dict[str, Any]]:
    return [asdict(item) for item in items]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Standalone utility for configured OCR providers.")
    parser.add_argument("--image", help="Image path to send to the OCR provider.")
    parser.add_argument("--result-json", help="Existing OCR result JSON path to parse instead of calling OCR.")
    parser.add_argument("--backend", choices=("wind", "baidu"), help="Override the configured OCR backend.")
    parser.add_argument("--url", default="", help="Override the Wind OCR/V2 URL.")
    parser.add_argument("--biz-model", default="Text", help="Wind OCR BizModel, default Text.")
    parser.add_argument("--timeout", type=float, default=None, help="Override the configured timeout in seconds.")
    parser.add_argument("--param", help="OCR Param JSON string.")
    parser.add_argument("--target", help="Find best matching text after OCR parsing.")
    parser.add_argument("--pretty", action="store_true", help="Pretty-print JSON output.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    if not args.image and not args.result_json:
        raise SystemExit("Provide --image or --result-json")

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
        if args.timeout is not None:
            selected = replace(selected, timeout_seconds=args.timeout)

        if selected.backend == "wind" and (
            args.biz_model != "Text" or args.param
        ):
            result = call_ocr_api(
                args.image,
                args.url or selected.wind.url,
                biz_model=args.biz_model,
                timeout=selected.timeout_seconds,
                param=args.param,
                app_id=selected.wind.app_id,
                biz_id=selected.wind.biz_id,
                app_link=selected.wind.app_link,
            )
            items = extract_text_items(result)
        else:
            provider = get_ocr_provider(
                selected,
                wind_url_override=args.url or None,
            )
            items = provider.recognize(args.image)

    output: dict[str, Any] = {"items": dump_items(items)}
    if args.target:
        match = find_best_match(items, args.target)
        output["match"] = asdict(match) if match else None

    indent = 2 if args.pretty else None
    print(json.dumps(output, ensure_ascii=False, indent=indent))
    return 0


if __name__ == "__main__":
    sys.exit(main())
