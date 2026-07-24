"""全局配置与路径。"""
from __future__ import annotations

import os
from pathlib import Path

from rpa.engine_config import EngineConfig


ENGINE_CONFIG = EngineConfig.load()
ROOT: Path = ENGINE_CONFIG.portable_root

# 产物目录
RECORDINGS_DIR: Path = ROOT / "recordings"
GENERATED_DIR: Path = ENGINE_CONFIG.generated_dir

# OCR 后端由 rpa_engine.json 选择，环境变量覆盖逻辑在 EngineConfig 中处理。
OCR_CONFIG = ENGINE_CONFIG.ocr
OCR_URL: str = OCR_CONFIG.wind.url
OCR_APP_ID: str = OCR_CONFIG.wind.app_id
OCR_BIZ_ID: str = OCR_CONFIG.wind.biz_id
OCR_APP_LINK: str = OCR_CONFIG.wind.app_link
OCR_TIMEOUT: float = OCR_CONFIG.timeout_seconds

# 跨 DPI 回放的 OCR 小字增强：当前窗口 DPI 低于录制 DPI（150% 录 → 100% 放）时，
# 截图先放大回录制字号再送 OCR——100% 缩放下 12px 小字漏识别是 OCR 锚点失效主因。
# RPA_OCR_UPSCALE=0 关闭；放大倍数封顶，防止整窗大图拖慢 OCR 服务
OCR_UPSCALE_ENABLED: bool = os.environ.get("RPA_OCR_UPSCALE", "1").strip().lower() \
    not in ("0", "false", "no", "off")
OCR_UPSCALE_MAX: float = float(os.environ.get("RPA_OCR_UPSCALE_MAX", "2.0"))

# 录制：点击点周边的 OCR 锚点截图区域（宽/高，像素）
ANCHOR_REGION_W: int = 340
ANCHOR_REGION_H: int = 150
# 录制：图像模板初始截图区域（宽/高，像素）；OCR 富化后会用文本行 bbox 精修
TEMPLATE_W: int = 120
TEMPLATE_H: int = 56

# 结束录制热键
STOP_HOTKEY: str = "ctrl+alt+k"

# 回放点击可视化：点击前在点击点闪烁反色圆环，人工核对是否点对了位置。
# 默认开启；关闭：环境变量 RPA_SHOW_CLICKS=0，或脚本里 Bot(show_clicks=False)
SHOW_CLICKS: bool = os.environ.get("RPA_SHOW_CLICKS", "1").strip().lower() \
    not in ("0", "false", "no", "off")

# 录制时相邻操作间隔超过该阈值则自动插入 wait 步骤（毫秒）
WAIT_THRESHOLD_MS: int = 800
