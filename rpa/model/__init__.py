"""数据模型层：recording.json 的契约。"""
from rpa.model.schema import (
    Session, Step, Target, WindowRef, ControlInfo, Locator,
    NameMatch, Param, Scroll, Env, TargetApp,
)

__all__ = [
    "Session", "Step", "Target", "WindowRef", "ControlInfo", "Locator",
    "NameMatch", "Param", "Scroll", "Env", "TargetApp",
]
