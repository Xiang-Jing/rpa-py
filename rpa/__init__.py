"""rpa —— Windows 桌面端「录制 + 回放」自动化工具。

设计文档：docs/DESIGN.md
分层：recorder（录制）→ model（数据契约）→ generator（脚本生成）→ runtime（回放）。
"""

from rpa.version import read_version


__version__ = read_version().version
