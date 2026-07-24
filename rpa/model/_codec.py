"""极简 dataclass ↔ dict 编解码：递归、宽容（未知字段保留到 .extra）。

为什么不用 pydantic：核心层（数据模型 + 生成器）保持**零三方依赖**，可在任意
环境直接运行/测试；pydantic 仅 ocr-provider.py 使用。宽容加载意味着 recording.json
格式演进时，旧/新字段都不会让解析失败。
"""
from __future__ import annotations

import dataclasses
import typing
from typing import Any, Union, get_args, get_origin

_NoneType = type(None)


def _convert(value: Any, tp: Any) -> Any:
    """按字段声明类型 tp 递归转换 JSON 值。"""
    if value is None:
        return None
    origin = get_origin(tp)
    if origin is Union:                       # Optional[X] / Union[...]
        non_none = [a for a in get_args(tp) if a is not _NoneType]
        if len(non_none) == 1:                # 最常见：Optional[X] → 按 X 递归
            return _convert(value, non_none[0])
        for arg in non_none:                  # 多类型 Union：挑匹配的 dataclass
            if dataclasses.is_dataclass(arg) and isinstance(value, dict):
                return from_dict(arg, value)
        return value
    if origin is list:
        item_tp = (get_args(tp) or (Any,))[0]
        return [_convert(v, item_tp) for v in value]
    if origin is tuple:
        args = get_args(tp)
        if not args:
            return tuple(value)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(_convert(v, args[0]) for v in value)
        return tuple(_convert(v, a) for v, a in zip(value, args))
    if dataclasses.is_dataclass(tp) and isinstance(value, dict):
        return from_dict(tp, value)
    return value                              # 原始类型 / Literal / Any


def from_dict(cls: type, data: Any) -> Any:
    if not isinstance(data, dict):
        return data
    hints = typing.get_type_hints(cls)
    known = {f.name for f in dataclasses.fields(cls)}
    kwargs: dict[str, Any] = {}
    extra: dict[str, Any] = {}
    for key, val in data.items():
        if key in known:
            kwargs[key] = _convert(val, hints.get(key, Any))
        else:
            extra[key] = val
    obj = cls(**kwargs)
    if extra:
        obj.extra = extra                     # 动态附挂，原样保留未知字段
    return obj


def to_dict(obj: Any) -> Any:
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        out: dict[str, Any] = {}
        for f in dataclasses.fields(obj):
            val = getattr(obj, f.name)
            if val is None:
                continue
            if isinstance(val, list) and not val:   # 空列表不输出，JSON 更干净
                continue
            out[f.name] = to_dict(val)
        extra = getattr(obj, "extra", None)
        if extra:
            out.update(extra)
        return out
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    return obj
