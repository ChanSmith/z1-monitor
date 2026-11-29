#!/usr/bin/env python3
"""
Build the importable single-row KWGT widget preset (`z1_monitor_row.kwgt`).

A `.kwgt` file is a flat ZIP archive with `preset.json` at the root.
"""
from __future__ import annotations

import json
from pathlib import Path
import zipfile

OUT_DIR = Path(__file__).resolve().parent
KWGT_PATH = OUT_DIR / "z1_monitor_row.kwgt"

# Kustom expression helpers targeting GET http://<server>/api/monitor/summary
_URL = 'gv(server) + "/api/monitor/summary"'
_ST = f'wg({_URL}, json, .st)'
_M = f'wg({_URL}, json, .m)'
_PCT = f'wg({_URL}, json, .pct)'
_REM = f'wg({_URL}, json, .rem)'
_JOB = f'wg({_URL}, json, .job)'
_TC_WAIT = f'wg({_URL}, json, .tc_wait)'
_TC_HAS = f'wg({_URL}, json, .tc_has)'
_TC_ETA = f'wg({_URL}, json, .tc_eta)'
_TC_T = f'wg({_URL}, json, .tc_t)'

_SAFE_REM = f'if({_REM}="", 0, {_REM})'
_SAFE_TC_ETA = f'if({_TC_ETA}="", 0, {_TC_ETA})'

# Left column: Status + % (top) and Job Title (bottom)
EXPR_STATUS = (
    f'$if({_M}="", "OFFLINE",'
    f' if({_M}="false", "DISCONNECTED",'
    f' if({_TC_WAIT}="true", "TOOL SWAP!",'
    f' tc(up, {_ST}) + if({_PCT}!="", " · " + {_PCT} + "%", ""))))$'
)

EXPR_STATUS_COLOR = (
    f'$if({_M}="" | {_M}="false", gv(muted),'
    f' if({_TC_WAIT}="true", gv(alert),'
    f' if(tc(low, {_ST})="run", gv(ok), gv(accent))))$'
)

EXPR_JOB = (
    f'$if({_M}="", "Tap to open Z1 Monitor",'
    f' if({_JOB}!="", {_JOB}, "Makera Z1 CNC"))$'
)

# Right column: Next Tool Change (top) and Completion Time (bottom)
EXPR_TOOL_CHANGE = (
    f'$if({_M}="" | {_M}="false", "Check server IP in Globals",'
    f' if({_TC_WAIT}="true", "INSERT T" + {_TC_T} + " NOW",'
    f' if({_TC_HAS}="true",'
    f' "Swap T" + {_TC_T} + " @ " + df("h:mm a", dp("a" + {_SAFE_TC_ETA} + "s"))'
    f' + " (" + tf({_SAFE_TC_ETA} + "s", "h:mm:ss") + ")",'
    f' if({_SAFE_REM}>0, "Final Tool Active", "No active tool swap"))))$'
)

EXPR_TOOL_COLOR = (
    f'$if({_M}="" | {_M}="false", gv(muted),'
    f' if({_TC_WAIT}="true", gv(alert),'
    f' if({_TC_HAS}="true", gv(accent), gv(muted))))$'
)

EXPR_COMPLETION = (
    f'$if({_M}="" | {_M}="false", gv(server),'
    f' if({_SAFE_REM}>0,'
    f' "Done @ " + df("h:mm a", dp("a" + {_SAFE_REM} + "s"))'
    f' + " (" + tf({_SAFE_REM} + "s", "h:mm:ss") + ")",'
    f' "Idle · Ready"))$'
)


def build_preset_dict() -> dict:
    return {
        "preset_info": {
            "version": 13,
            "title": "Makera Z1 Monitor (Single Row)",
            "description": (
                "Single-row Makera Z1 CNC status, next tool-change countdown/time, "
                "and job completion time powered by z1-monitor (/api/monitor/summary)."
            ),
            "author": "z1-monitor",
            "target": "KWGT",
            "width": 720,
            "height": 180,
        },
        "preset_root": {
            "internal_type": "RootLayerModule",
            "internal_title": "Root",
            "config_scale_value": 100.0,
            "globals_list": {
                "server": {
                    "index": 1,
                    "type": "TEXT",
                    "title": "Z1 Monitor URL",
                    "description": "Server base URL (e.g. http://192.168.1.100:8421)",
                    "value": "http://192.168.1.100:8421",
                },
                "bg": {
                    "index": 2,
                    "type": "COLOR",
                    "title": "Card Background",
                    "value": "#EE0C0F14",
                },
                "accent": {
                    "index": 3,
                    "type": "COLOR",
                    "title": "Amber Accent",
                    "value": "#FFF59E0B",
                },
                "ok": {
                    "index": 4,
                    "type": "COLOR",
                    "title": "Running Green",
                    "value": "#FF10B981",
                },
                "alert": {
                    "index": 5,
                    "type": "COLOR",
                    "title": "Tool Swap Red",
                    "value": "#FFEF4444",
                },
                "muted": {
                    "index": 6,
                    "type": "COLOR",
                    "title": "Muted Text",
                    "value": "#FF94A3B8",
                },
            },
            "internal_events": [
                {
                    "type": "SINGLE_TAP",
                    "action": "OPEN_LINK",
                    "url": "$gv(server)$/monitor",
                }
            ],
            "viewgroup_items": [
                {
                    "internal_type": "OverlapLayerModule",
                    "internal_title": "Single Row Card",
                    "position_anchor": "CENTER",
                    "viewgroup_items": [
                        {
                            "internal_type": "ShapeModule",
                            "internal_title": "Card Background",
                            "shape_type": "RECT",
                            "shape_width": 700.0,
                            "shape_height": 156.0,
                            "shape_corners": 28.0,
                            "paint_color": "$gv(bg)$",
                            "paint_stroke": 2.0,
                            "paint_stroke_color": "#3394A3B8",
                        },
                        {
                            "internal_type": "StackLayerModule",
                            "internal_title": "Row Content",
                            "position_anchor": "CENTER",
                            "stack_orientation": "HORIZONTAL_CENTER",
                            "stack_margin": 20.0,
                            "viewgroup_items": [
                                {
                                    "internal_type": "StackLayerModule",
                                    "internal_title": "Left: State & Job",
                                    "stack_orientation": "VERTICAL_LEFT",
                                    "stack_margin": 6.0,
                                    "position_padding_left": 24.0,
                                    "viewgroup_items": [
                                        {
                                            "internal_type": "TextModule",
                                            "internal_title": "Machine State",
                                            "text_expression": EXPR_STATUS,
                                            "text_size": 24.0,
                                            "text_type": "FIXED_WIDTH",
                                            "text_width": 250.0,
                                            "text_lines": 1,
                                            "paint_color": EXPR_STATUS_COLOR,
                                        },
                                        {
                                            "internal_type": "TextModule",
                                            "internal_title": "Job Title",
                                            "text_expression": EXPR_JOB,
                                            "text_size": 20.0,
                                            "text_type": "FIXED_WIDTH",
                                            "text_width": 250.0,
                                            "text_lines": 1,
                                            "paint_color": "#FFF1F5F9",
                                        },
                                    ],
                                },
                                {
                                    "internal_type": "StackLayerModule",
                                    "internal_title": "Right: Tool Swap & Finish",
                                    "stack_orientation": "VERTICAL_RIGHT",
                                    "stack_margin": 6.0,
                                    "position_padding_right": 24.0,
                                    "viewgroup_items": [
                                        {
                                            "internal_type": "TextModule",
                                            "internal_title": "Next Tool Change",
                                            "text_expression": EXPR_TOOL_CHANGE,
                                            "text_size": 22.0,
                                            "text_align": "RIGHT",
                                            "text_type": "FIXED_WIDTH",
                                            "text_width": 390.0,
                                            "text_lines": 1,
                                            "paint_color": EXPR_TOOL_COLOR,
                                        },
                                        {
                                            "internal_type": "TextModule",
                                            "internal_title": "Completion Time",
                                            "text_expression": EXPR_COMPLETION,
                                            "text_size": 20.0,
                                            "text_align": "RIGHT",
                                            "text_type": "FIXED_WIDTH",
                                            "text_width": 390.0,
                                            "text_lines": 1,
                                            "paint_color": "#FFE2E8F0",
                                        },
                                    ],
                                },
                            ],
                        },
                    ],
                }
            ],
        },
    }


def write_kwgt(out_path: Path = KWGT_PATH) -> Path:
    preset = build_preset_dict()
    preset_bytes = (json.dumps(preset, indent=2) + "\n").encode("utf-8")
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("preset.json", preset_bytes)
    return out_path


if __name__ == "__main__":
    written = write_kwgt()
    print(f"Wrote {written} ({written.stat().st_size} bytes)")
