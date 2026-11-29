"""PlatformIO pre-build hook: auto-regenerate src/smooth_fonts.h if font_config.json changed."""
import pathlib
import subprocess
import sys

Import("env")  # type: ignore[name-defined]  # noqa: F821

project_dir = pathlib.Path(env["PROJECT_DIR"])  # type: ignore[name-defined]  # noqa: F821
cfg_path = project_dir / "font_config.json"
hdr_path = project_dir / "src" / "smooth_fonts.h"
gen_script = project_dir / "tools" / "gen_smooth_fonts.py"

if cfg_path.is_file() and gen_script.is_file():
    needs_regen = (not hdr_path.is_file()) or (cfg_path.stat().st_mtime > hdr_path.stat().st_mtime)
    if needs_regen:
        print("[z1-fonts] Detected updated font_config.json — regenerating src/smooth_fonts.h...")
        res = subprocess.run([sys.executable, str(gen_script)], cwd=str(project_dir))
        if res.returncode != 0:
            print("[z1-fonts] Warning: font regeneration failed; using existing src/smooth_fonts.h")
