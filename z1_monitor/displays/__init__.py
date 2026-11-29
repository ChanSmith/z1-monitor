from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import inspect
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter

from ..core.service import MONITOR_SERVICE, MonitorService
from .crosspoint import (
    CROSSPOINT_PLUGIN_DIR,
    compute_crosspoint_plugin_content_sha256,
    create_crosspoint_router,
    sync_crosspoint_plugin_version,
)
from .touch_layout import (
    create_touch_layout_router,
    generate_cpp_layout_header,
)
from .xteink_eink import create_xteink_eink_router


@dataclass(frozen=True)
class DisplayAdapterSpec:
    """Declarative descriptor for a pluggable companion display sub-router."""

    id: str
    name: str
    description: str
    endpoints: Tuple[str, ...]
    router_factory: Callable[..., APIRouter]

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "endpoints": list(self.endpoints),
        }


DEFAULT_DISPLAY_ADAPTERS: Tuple[DisplayAdapterSpec, ...] = (
    DisplayAdapterSpec(
        id="xteink_eink",
        name="Xteink X4 / X4 Pro 6-Tab 1-Bit E-Ink",
        description=(
            "Server-rendered 800x480 1-bit MSB-first framebuffers (.bin and .png) "
            "across 6 interactive tabs plus WebSerial USB & MicroSD dual-boot installer "
            "for Xteink X4 / X4C / X4 Pro firmware."
        ),
        endpoints=(
            "/api/monitor/eink.bin",
            "/api/monitor/eink.png",
            "/api/monitor/xteink/firmware-info",
            "/api/monitor/xteink/firmware/{board}.bin",
            "/api/monitor/xteink/crosspoint-dualboot/{board}.bin",
            "/api/monitor/xteink/crosspoint-patch.diff",
            "/api/monitor/xteink/otadata.bin",
            "/api/monitor/xteink/sd-bundle.zip",
            "/api/monitor/xteink/usb-ports",
        ),
        router_factory=create_xteink_eink_router,
    ),
    DisplayAdapterSpec(
        id="crosspoint",
        name="CrossPoint Reader Sleep Screen & Plugin Hub",
        description=(
            "1-bit sleep screen bitmaps (.bmp/.png), live job catalog & detail HTML, "
            "zero-touch zip installer, and CrossPoint Plugin Hub v1 custom repository."
        ),
        endpoints=(
            "/api/monitor/sleep.bmp",
            "/api/monitor/sleep.png",
            "/api/monitor/crosspoint/catalog.json",
            "/api/monitor/crosspoint/detail",
            "/api/monitor/crosspoint/plugin.zip",
            "/api/monitor/crosspoint/hub/catalog.json",
        ),
        router_factory=create_crosspoint_router,
    ),
    DisplayAdapterSpec(
        id="touch_layout",
        name="Shared Resolution-Scalable Touch Layout",
        description=(
            "Single-source-of-truth 6-tab and CNC control layout geometry "
            "scaled proportionally for 800x480 and higher-resolution ESP32 touch displays."
        ),
        endpoints=("/api/monitor/touch-layout",),
        router_factory=create_touch_layout_router,
    ),
)


def mount_display_adapters(
    parent_router: APIRouter,
    service: Optional[MonitorService] = None,
    adapters: Optional[Sequence[DisplayAdapterSpec]] = None,
    plugin_dir: Optional[Path | str] = None,
    registry_out: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    """
    Mount companion display sub-routers onto `parent_router` and return
    their serialized metadata descriptors (exposed via `GET /api/monitor/displays`).
    """
    svc = service or MONITOR_SERVICE
    selected = tuple(DEFAULT_DISPLAY_ADAPTERS if adapters is None else adapters)
    mounted: List[Dict[str, Any]] = []
    for spec in selected:
        kwargs: Dict[str, Any] = {"service": svc}
        try:
            sig = inspect.signature(spec.router_factory)
            if "plugin_dir" in sig.parameters:
                kwargs["plugin_dir"] = plugin_dir
        except (TypeError, ValueError):
            pass
        sub_router = spec.router_factory(**kwargs)
        parent_router.include_router(sub_router)
        entry = spec.to_dict()
        mounted.append(entry)
        if registry_out is not None:
            registry_out.append(entry)
    return mounted


__all__ = [
    "CROSSPOINT_PLUGIN_DIR",
    "DEFAULT_DISPLAY_ADAPTERS",
    "DisplayAdapterSpec",
    "compute_crosspoint_plugin_content_sha256",
    "create_crosspoint_router",
    "create_touch_layout_router",
    "create_xteink_eink_router",
    "generate_cpp_layout_header",
    "mount_display_adapters",
    "sync_crosspoint_plugin_version",
]
