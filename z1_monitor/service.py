from __future__ import annotations

from .core import service as _service
from .core.service import (  # noqa: F401
    MONITOR_SERVICE,
    MonitorService,
    _build_builtin_demo_nc,
    _build_secondary_demo_sd_nc,
    detect_lan_ip,
)

for _name, _val in vars(_service).items():
    if not _name.startswith("__"):
        globals()[_name] = _val

__all__ = [
    "MONITOR_SERVICE",
    "MonitorService",
    "detect_lan_ip",
]
