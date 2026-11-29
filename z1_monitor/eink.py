from __future__ import annotations

from .displays import xteink_eink as _xteink_eink
from .displays.xteink_eink import *  # noqa: F401,F403

for _name, _val in vars(_xteink_eink).items():
    if not _name.startswith("__"):
        globals()[_name] = _val

__all__ = [name for name in vars(_xteink_eink) if not name.startswith("_")]
