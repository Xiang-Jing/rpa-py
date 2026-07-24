"""回放运行时。

被生成脚本调用；LocatorEngine 多级定位（无 UIA）：
  1. OCR 文本锚点（rpa.util.ocrutil 直连 OCR/V2；同文本多处命中按录制位置消歧）
  2. 图像模板匹配（OpenCV 多尺度，含 DPI 比例提示；同款模板按录制位置消歧）
  3. 相对坐标（相对录制参照窗口矩形的归一化比例）
  4. 绝对坐标（按 当前/录制 分辨率比例缩放）
"""
from rpa.runtime.bot import Bot

__all__ = ["Bot"]
