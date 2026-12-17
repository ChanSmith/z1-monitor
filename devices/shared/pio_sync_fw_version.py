"""
PlatformIO pre-build hook: automatically syncs `.version_state.json` and
`src/fw_version_gen.h` via content SHA-256 before compiling any Z1 companion
ESP32 firmware (`xteink_firmware`, `esp32_touch_7`, `esp32_pendant`).

Loads `z1_monitor/core/firmware_version.py` directly via `importlib` so it
never imports `z1_monitor/__init__.py` (which depends on FastAPI, absent in
PlatformIO's embedded Python).
"""

import importlib.util
from pathlib import Path
import sys

Import("env")  # type: ignore  # noqa: F821

project_dir = Path(env.subst("$PROJECT_DIR")).resolve()  # type: ignore  # noqa: F821
repo_root = project_dir.parents[1]
mod_path = repo_root / "z1_monitor" / "core" / "firmware_version.py"

spec = importlib.util.spec_from_file_location("_z1_fw_version_pio", str(mod_path))
if spec is None or spec.loader is None:
    raise RuntimeError(f"Unable to load {mod_path}")
mod = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = mod
spec.loader.exec_module(mod)

result = mod.sync_firmware_version(project_dir, write_header=True, repo_root=repo_root)
ver = result["version"]
sha8 = result["content_sha256"][:8]
if result["bumped"]:
    print(f"[z1-fw-version] Auto-bumped {result['firmware']} {result['previous_version']} -> {ver} ({sha8})")
else:
    print(f"[z1-fw-version] {result['firmware']} v{ver} ({sha8})")
