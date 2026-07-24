"""屏幕截图（mss + Pillow）。

- grab()：抓整个虚拟桌面（含多屏），返回 Frame（图像 + 原点偏移）。
- save_full()：存全图。
- save_crop()：按屏幕坐标 bbox 裁小图存盘，返回裁剪区**实际**的屏幕矩形
  (l, t, r, b)——bbox 越界会被夹到屏幕内，实际矩形可能小于请求值；中心/偏移
  必须按它算，不能按请求尺寸推（真实 bug：屏幕边缘点击的模板中心按请求尺寸
  推算 → 落盘偏移错位，回放命中模板后点偏）。失败返回 None。
  require_texture=True 时对平坦无纹理小图（纯色背景）拒存——这种模板回放时会到处误匹配。

注意：mss 实例有线程亲和性——必须在使用它的线程里创建（即 Worker 线程）。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

import mss
from PIL import Image

# 灰度标准差低于该值视为"平坦无纹理"（经验值：纯色/渐变背景 <3，真实控件 >10）
_TEXTURE_STDDEV_MIN = 6.0


@dataclass
class Frame:
    image: "Image.Image"
    offset: Tuple[int, int]   # 虚拟桌面左上角在屏幕坐标系中的 (left, top)，多屏可能为负


def has_texture(img: "Image.Image") -> bool:
    from PIL import ImageStat
    try:
        std = ImageStat.Stat(img.convert("L")).stddev[0]
    except Exception:
        return True                      # 判不出来不拦
    return std >= _TEXTURE_STDDEV_MIN


class ScreenGrabber:
    def __init__(self):
        self._sct = mss.mss()

    def grab(self) -> Frame:
        mon = self._sct.monitors[0]                    # [0] = 所有显示器拼成的虚拟桌面
        raw = self._sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
        return Frame(image=img, offset=(mon["left"], mon["top"]))

    @staticmethod
    def save_full(frame: Frame, path) -> None:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        frame.image.save(path)

    @staticmethod
    def save_crop(frame: Frame, bbox: Tuple[int, int, int, int], path,
                  require_texture: bool = False
                  ) -> Optional[Tuple[int, int, int, int]]:
        l, t, r, b = bbox
        ox, oy = frame.offset
        l, t, r, b = l - ox, t - oy, r - ox, b - oy       # 屏幕坐标 → 图像坐标
        w, h = frame.image.size
        l = max(0, min(l, w)); r = max(0, min(r, w))
        t = max(0, min(t, h)); b = max(0, min(b, h))
        if r - l < 2 or b - t < 2:
            return None
        img = frame.image.crop((l, t, r, b))
        if require_texture and not has_texture(img):
            return None
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        img.save(path)
        return (l + ox, t + oy, r + ox, b + oy)           # 实际裁剪区的屏幕矩形

    def close(self) -> None:
        try:
            self._sct.close()
        except Exception:
            pass
