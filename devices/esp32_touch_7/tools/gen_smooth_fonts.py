#!/usr/bin/env python3
"""
Generate 4-bit (16-level) anti-aliased TrueType font bitmaps in C++17
for devices/esp32_touch_7/src/smooth_fonts.h using Pillow / FreeType.

Defaults to the open-source Roboto + Roboto Mono (Apache-2.0) font pair so the
committed header is 100% freely redistributable.

End-user custom font selection:
  1. Interactive Font Browser & Live 7" CNC Display Preview (scans system fonts + file browse):
       python devices/esp32_touch_7/tools/gen_smooth_fonts.py --select
  2. CLI paths (saved to gitignored devices/esp32_touch_7/font_config.json):
       python devices/esp32_touch_7/tools/gen_smooth_fonts.py \\
           --ui-regular /path/to/MySans-Regular.ttf \\
           --ui-bold    /path/to/MySans-Bold.ttf \\
           --mono-bold  /path/to/MyMono-Bold.ttf --save-config
  3. Re-generate from saved font_config.json (also runs automatically on `pio run`):
       python devices/esp32_touch_7/tools/gen_smooth_fonts.py
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
import pathlib
import sys
import urllib.request
from typing import Dict, List, Optional, Tuple

from PIL import Image, ImageDraw, ImageFont

SCRIPT_DIR = pathlib.Path(__file__).resolve().parent
BOARD_DIR = SCRIPT_DIR.parent
OUT_HEADER = BOARD_DIR / "src" / "smooth_fonts.h"
FONT_CONFIG_PATH = BOARD_DIR / "font_config.json"
FONT_CACHE_DIR = SCRIPT_DIR / ".font_cache"

FIRST_CHAR = 0x20
LAST_CHAR = 0x7E

# Default open-source font pair (Apache-2.0, Google Fonts)
DEFAULT_FONT_URLS: Dict[str, str] = {
    "Roboto-Regular.ttf": "https://raw.githubusercontent.com/googlefonts/roboto-2/main/src/hinted/Roboto-Regular.ttf",
    "Roboto-Bold.ttf": "https://raw.githubusercontent.com/googlefonts/roboto-2/main/src/hinted/Roboto-Bold.ttf",
    "RobotoMono-Bold.ttf": "https://raw.githubusercontent.com/googlefonts/RobotoMono/main/fonts/ttf/RobotoMono-Bold.ttf",
}

# (c_name, slot_key, px_size, bold_flag, mono_flag, subset_chars_or_none)
FONT_SPECS: List[Tuple[str, str, int, bool, bool, Optional[str]]] = [
    ("kFontUiReg14", "ui_regular", 15, False, False, None),
    ("kFontUiReg17", "ui_regular", 18, False, False, None),
    ("kFontUiReg20", "ui_regular", 21, False, False, None),
    ("kFontUiBold14", "ui_bold", 15, True, False, None),
    ("kFontUiBold17", "ui_bold", 18, True, False, None),
    ("kFontUiBold20", "ui_bold", 21, True, False, None),
    ("kFontUiBold24", "ui_bold", 25, True, False, None),
    ("kFontUiBold30", "ui_bold", 31, True, False, None),
    ("kFontMonoBold26", "mono_bold", 26, True, True, None),
    ("kFontMonoBold36", "mono_bold", 38, True, True, None),
    ("kFontMonoBold52", "mono_bold", 54, True, True, " 0123456789%+-.:/ABCDEFGHIJKLMNOPQRSTUVWXYZ"),
    ("kFontMonoBold78", "mono_bold", 78, True, True, " 0123456789%+-.:/"),
]


@dataclass
class BakedGlyph:
    offset: int
    w: int
    h: int
    x_off: int
    y_off: int
    x_adv: int


def ensure_default_roboto_fonts() -> Dict[str, pathlib.Path]:
    """Download Roboto + Roboto Mono (Apache-2.0) into local gitignored .font_cache if missing."""
    FONT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    out: Dict[str, pathlib.Path] = {}
    slot_map = {
        "ui_regular": "Roboto-Regular.ttf",
        "ui_bold": "Roboto-Bold.ttf",
        "mono_bold": "RobotoMono-Bold.ttf",
    }
    for slot, fname in slot_map.items():
        dest = FONT_CACHE_DIR / fname
        if not dest.is_file() or dest.stat().st_size < 10_000:
            url = DEFAULT_FONT_URLS[fname]
            print(f"Downloading {fname} (Apache-2.0) from {url} ...")
            req = urllib.request.Request(url, headers={"User-Agent": "z1-monitor-font-gen"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                dest.write_bytes(resp.read())
        out[slot] = dest
    return out


def load_font_config() -> Dict[str, str]:
    if not FONT_CONFIG_PATH.is_file():
        return {}
    try:
        raw = json.loads(FONT_CONFIG_PATH.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {
                k: str(raw[k]).strip()
                for k in ("ui_regular", "ui_bold", "mono_bold")
                if raw.get(k)
            }
    except Exception as exc:
        print(f"Warning: could not parse {FONT_CONFIG_PATH}: {exc}", file=sys.stderr)
    return {}


def save_font_config(paths: Dict[str, pathlib.Path]) -> None:
    payload = {
        "ui_regular": str(paths["ui_regular"]),
        "ui_bold": str(paths["ui_bold"]),
        "mono_bold": str(paths["mono_bold"]),
    }
    FONT_CONFIG_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"Saved custom font selection -> {FONT_CONFIG_PATH}")


def resolve_font_paths(
    *,
    ui_regular: Optional[str] = None,
    ui_bold: Optional[str] = None,
    mono_bold: Optional[str] = None,
    use_default_preset: bool = False,
) -> Dict[str, pathlib.Path]:
    saved = {} if use_default_preset else load_font_config()
    chosen: Dict[str, Optional[str]] = {
        "ui_regular": ui_regular or saved.get("ui_regular"),
        "ui_bold": ui_bold or saved.get("ui_bold"),
        "mono_bold": mono_bold or saved.get("mono_bold"),
    }
    defaults: Optional[Dict[str, pathlib.Path]] = None
    resolved: Dict[str, pathlib.Path] = {}
    for slot in ("ui_regular", "ui_bold", "mono_bold"):
        raw = chosen[slot]
        if raw:
            p = pathlib.Path(raw).expanduser()
            if not p.is_file():
                raise FileNotFoundError(f"Configured {slot} font not found: {p}")
            resolved[slot] = p
        else:
            if defaults is None:
                defaults = ensure_default_roboto_fonts()
            resolved[slot] = defaults[slot]
    return resolved


def bake_font(
    ttf_path: pathlib.Path, px_size: int, subset: Optional[str]
) -> Tuple[int, int, int, List[BakedGlyph], bytearray]:
    font = ImageFont.truetype(str(ttf_path), px_size)
    ascent, descent = font.getmetrics()
    cap_bbox = font.getbbox("H", anchor="ls")
    cap_top = cap_bbox[1] if cap_bbox else -ascent
    cap_bot = cap_bbox[3] if cap_bbox else 0
    cap_h = max(1, cap_bot - cap_top)
    baseline_y = max(1, -cap_top)

    glyphs: List[BakedGlyph] = []
    bitmap_data = bytearray()

    for code in range(FIRST_CHAR, LAST_CHAR + 1):
        ch = chr(code)
        if subset is not None and ch not in subset:
            glyphs.append(BakedGlyph(0, 0, 0, 0, 0, 0))
            continue

        adv = int(round(font.getlength(ch)))
        if ch == " ":
            glyphs.append(BakedGlyph(0, 0, 0, 0, 0, max(3, adv)))
            continue

        bbox = font.getbbox(ch, anchor="ls")
        if not bbox:
            glyphs.append(BakedGlyph(0, 0, 0, 0, 0, max(3, adv)))
            continue

        x0, y0, x1, y1 = bbox
        gw = x1 - x0
        gh = y1 - y0
        if gw <= 0 or gh <= 0:
            glyphs.append(BakedGlyph(0, 0, 0, 0, 0, max(3, adv)))
            continue

        img = Image.new("L", (gw, gh), 0)
        draw = ImageDraw.Draw(img)
        draw.text((-x0, -y0), ch, fill=255, font=font, anchor="ls")
        raw = img.tobytes()

        offset = len(bitmap_data)
        n = len(raw)
        for i in range(0, n, 2):
            hi = (raw[i] + 8) >> 4
            if hi > 15:
                hi = 15
            if i + 1 < n:
                lo = (raw[i + 1] + 8) >> 4
                if lo > 15:
                    lo = 15
            else:
                lo = 0
            bitmap_data.append((hi << 4) | lo)

        y_off = baseline_y + y0
        glyphs.append(BakedGlyph(offset, gw, gh, x0, y_off, max(gw, adv)))

    return cap_h, ascent + descent, baseline_y, glyphs, bitmap_data


def generate_header(font_paths: Dict[str, pathlib.Path], out_path: pathlib.Path = OUT_HEADER) -> int:
    lines: List[str] = [
        "#pragma once",
        "// Auto-generated by devices/esp32_touch_7/tools/gen_smooth_fonts.py",
        "// 4-bit (16-level) FreeType anti-aliased TrueType font tables for RGB565 alpha blending.",
        f"// Fonts: ui_regular={font_paths['ui_regular'].name}, "
        f"ui_bold={font_paths['ui_bold'].name}, mono_bold={font_paths['mono_bold'].name}",
        "#include <stdint.h>",
        "#include <stddef.h>",
        "",
        "namespace smooth_fonts {",
        "",
        "struct Glyph {",
        "  uint32_t offset;",
        "  uint8_t w;",
        "  uint8_t h;",
        "  int8_t xOff;",
        "  int8_t yOff;",
        "  uint8_t xAdv;",
        "};",
        "",
        "struct FontFace {",
        "  uint8_t reqPx;",
        "  uint8_t capHeight;",
        "  uint8_t lineHeight;",
        "  bool bold;",
        "  bool mono;",
        "  uint8_t firstChar;",
        "  uint8_t lastChar;",
        "  const Glyph* glyphs;",
        "  const uint8_t* bitmap;",
        "};",
        "",
    ]

    total_bytes = 0
    face_names: List[str] = []

    for c_name, slot, px_size, is_bold, is_mono, subset in FONT_SPECS:
        ttf_path = font_paths[slot]
        cap_h, line_h, _base_y, glyphs, bmp = bake_font(ttf_path, px_size, subset)
        total_bytes += len(bmp) + len(glyphs) * 9
        face_names.append(c_name)

        lines.append(f"// {ttf_path.name} @ {px_size}px (capH={cap_h}, lineH={line_h}, {len(bmp)} B bitmap)")
        lines.append(f"static const uint8_t {c_name}_bmp[{max(1, len(bmp))}] = {{")
        if bmp:
            for row_start in range(0, len(bmp), 20):
                chunk = bmp[row_start : row_start + 20]
                lines.append("  " + ",".join(f"0x{b:02X}" for b in chunk) + ",")
        else:
            lines.append("  0x00,")
        lines.append("};")

        lines.append(f"static const Glyph {c_name}_glyphs[{len(glyphs)}] = {{")
        for g in glyphs:
            x_off_c = max(-128, min(127, g.x_off))
            y_off_c = max(-128, min(127, g.y_off))
            lines.append(f"  {{{g.offset}u, {g.w}, {g.h}, {x_off_c}, {y_off_c}, {g.x_adv}}},")
        lines.append("};")

        lines.append(
            f"static const FontFace {c_name} = {{{px_size}, {cap_h}, {line_h}, "
            f"{'true' if is_bold else 'false'}, {'true' if is_mono else 'false'}, "
            f"{FIRST_CHAR}, {LAST_CHAR}, {c_name}_glyphs, {c_name}_bmp}};"
        )
        lines.append("")

    lines.append(f"static const FontFace* const kAllFaces[{len(face_names)}] = {{")
    for name in face_names:
        lines.append(f"  &{name},")
    lines.append("};")
    lines.append("")
    lines.append("inline const FontFace& pickFace(uint8_t px, bool bold, bool mono) {")
    lines.append("  const FontFace* best = nullptr;")
    lines.append("  int bestDiff = 9999;")
    lines.append("  for (const FontFace* f : kAllFaces) {")
    lines.append("    if (f->mono != mono) continue;")
    lines.append("    if (!mono && f->bold != bold) continue;")
    lines.append("    int diff = static_cast<int>(f->reqPx) - static_cast<int>(px);")
    lines.append("    if (diff < 0) diff = -diff;")
    lines.append("    if (diff < bestDiff) {")
    lines.append("      bestDiff = diff;")
    lines.append("      best = f;")
    lines.append("    }")
    lines.append("  }")
    lines.append(f"  return best ? *best : {face_names[0]};")
    lines.append("}")
    lines.append("")
    lines.append("} // namespace smooth_fonts")
    lines.append("")

    out_path.write_text("\n".join(lines), encoding="utf-8")
    print(f"Generated {out_path} ({len(face_names)} faces, ~{total_bytes / 1024.0:.1f} KB flash)")
    return total_bytes


# ----------------------------------------------------------------------------
# Interactive System Font Browser & Live 7" CNC Display Preview GUI (--select)
# ----------------------------------------------------------------------------
def discover_system_fonts() -> List[Tuple[str, pathlib.Path]]:
    roots: List[pathlib.Path] = [FONT_CACHE_DIR]
    if sys.platform == "win32":
        win_dir = pathlib.Path(os.environ.get("WINDIR", r"C:\Windows"))
        roots.append(win_dir / "Fonts")
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            roots.append(pathlib.Path(local_app) / "Microsoft" / "Windows" / "Fonts")
    elif sys.platform == "darwin":
        roots.extend([
            pathlib.Path("/System/Library/Fonts"),
            pathlib.Path("/Library/Fonts"),
            pathlib.Path.home() / "Library" / "Fonts",
        ])
    else:
        roots.extend([
            pathlib.Path("/usr/share/fonts"),
            pathlib.Path("/usr/local/share/fonts"),
            pathlib.Path.home() / ".local" / "share" / "fonts",
        ])

    found: Dict[str, pathlib.Path] = {}
    for root in roots:
        if not root.is_dir():
            continue
        for ext in ("*.ttf", "*.otf"):
            for p in root.rglob(ext):
                try:
                    if not p.is_file() or p.stat().st_size < 4096:
                        continue
                    label = p.stem
                    if label not in found:
                        found[label] = p
                except OSError:
                    continue
    return sorted(found.items(), key=lambda item: item[0].lower())


def render_cnc_preview_image(font_paths: Dict[str, pathlib.Path]) -> Image.Image:
    w, h = 620, 340
    img = Image.new("RGB", (w, h), (12, 15, 20))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([10, 10, w - 10, h - 10], radius=12, fill=(20, 26, 36), outline=(51, 65, 85), width=2)

    fr15 = ImageFont.truetype(str(font_paths["ui_regular"]), 15)
    fb15 = ImageFont.truetype(str(font_paths["ui_bold"]), 15)
    fb21 = ImageFont.truetype(str(font_paths["ui_bold"]), 21)
    fb25 = ImageFont.truetype(str(font_paths["ui_bold"]), 25)
    fm26 = ImageFont.truetype(str(font_paths["mono_bold"]), 24)
    fm54 = ImageFont.truetype(str(font_paths["mono_bold"]), 54)

    draw.text((26, 24), "NEXT TOOL CHANGE IN", font=fb15, fill=(148, 163, 184))
    draw.text((26, 46), "12:34", font=fm54, fill=(248, 250, 252))
    draw.text((26, 114), "T2 - 0.5mm Tapered Ballnose", font=fb21, fill=(245, 158, 11))
    draw.text((26, 144), "Pass: 3D Relief Finishing  |  Feed 420 mm/min", font=fr15, fill=(203, 213, 225))

    draw.rounded_rectangle([24, 176, w - 24, 266], radius=10, fill=(15, 23, 42), outline=(45, 58, 78))
    draw.text((38, 186), "X", font=fb25, fill=(248, 113, 113))
    draw.text((70, 187), "+12.50", font=fm26, fill=(248, 250, 252))
    draw.text((240, 186), "Y", font=fb25, fill=(74, 222, 128))
    draw.text((272, 187), "-4.25", font=fm26, fill=(248, 250, 252))
    draw.text((435, 186), "Z", font=fb25, fill=(96, 165, 250))
    draw.text((467, 187), "+0.00", font=fm26, fill=(248, 250, 252))
    draw.text((38, 232), "Spindle: 12000 RPM  |  Feed Override: 100%", font=fr15, fill=(148, 163, 184))

    bw = (w - 64) // 3
    for bi, (lbl, bg, fg) in enumerate([
        ("HOLD", (217, 119, 6), (12, 15, 20)),
        ("ABORT", (153, 27, 27), (254, 226, 226)),
        ("JOG / MOVE", (3, 105, 161), (224, 242, 254)),
    ]):
        bx0 = 24 + bi * (bw + 8)
        draw.rounded_rectangle([bx0, 280, bx0 + bw, 320], radius=8, fill=bg)
        bb = draw.textbbox((0, 0), lbl, font=fb15)
        tw, th = bb[2] - bb[0], bb[3] - bb[1]
        draw.text((bx0 + (bw - tw) // 2, 280 + (40 - th) // 2 - 2), lbl, font=fb15, fill=fg)
    return img


def launch_interactive_font_browser() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox
    from PIL import ImageTk

    current = resolve_font_paths()
    all_fonts = discover_system_fonts()

    root = tk.Tk()
    root.title("Z1 Touch 7\" — Font Selector & Live Preview")
    root.configure(bg="#0c0f14")
    root.geometry("980x620")

    selected: Dict[str, pathlib.Path] = dict(current)
    active_slot = tk.StringVar(value="ui_regular")
    search_var = tk.StringVar(value="")
    status_var = tk.StringVar(value="Click any font on the left to preview it live on the 7\" CNC layout.")

    left = tk.Frame(root, bg="#141a24", padx=10, pady=10)
    left.pack(side=tk.LEFT, fill=tk.Y)

    right = tk.Frame(root, bg="#0c0f14", padx=12, pady=10)
    right.pack(side=tk.RIGHT, fill=tk.BOTH, expand=True)

    tk.Label(left, text="Target Font Slot:", fg="#e2e8f0", bg="#141a24", font=("sans-serif", 10, "bold")).pack(anchor="w")
    slot_frame = tk.Frame(left, bg="#141a24")
    slot_frame.pack(fill=tk.X, pady=(4, 8))
    for slot_key, label in (("ui_regular", "UI Regular"), ("ui_bold", "UI Bold"), ("mono_bold", "Mono DRO")):
        tk.Radiobutton(
            slot_frame,
            text=label,
            variable=active_slot,
            value=slot_key,
            fg="#f8fafc",
            bg="#141a24",
            selectcolor="#1e293b",
            activebackground="#141a24",
            activeforeground="#f59e0b",
        ).pack(side=tk.LEFT, padx=(0, 6))

    tk.Label(left, text="Filter installed fonts:", fg="#94a3b8", bg="#141a24").pack(anchor="w")
    search_entry = tk.Entry(left, textvariable=search_var, bg="#0f172a", fg="#f8fafc", insertbackground="#f8fafc")
    search_entry.pack(fill=tk.X, pady=(2, 6))

    list_frame = tk.Frame(left, bg="#141a24")
    list_frame.pack(fill=tk.BOTH, expand=True)
    scrollbar = tk.Scrollbar(list_frame)
    scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
    listbox = tk.Listbox(
        list_frame,
        width=34,
        bg="#0f172a",
        fg="#e2e8f0",
        selectbackground="#f59e0b",
        selectforeground="#0c0f14",
        yscrollcommand=scrollbar.set,
    )
    listbox.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
    scrollbar.config(command=listbox.yview)

    filtered_fonts: List[Tuple[str, pathlib.Path]] = []

    def refresh_list(*_args: object) -> None:
        q = search_var.get().strip().lower()
        filtered_fonts.clear()
        listbox.delete(0, tk.END)
        for name, p in all_fonts:
            if not q or q in name.lower():
                filtered_fonts.append((name, p))
                listbox.insert(tk.END, name)

    search_var.trace_add("write", refresh_list)
    refresh_list()

    preview_lbl = tk.Label(right, bg="#0c0f14")
    preview_lbl.pack(pady=(4, 10))
    info_lbl = tk.Label(right, text="", fg="#cbd5e1", bg="#0c0f14", justify=tk.LEFT, font=("monospace", 9))
    info_lbl.pack(anchor="w", pady=(0, 8))
    photo_holder: Dict[str, object] = {}

    def update_preview() -> None:
        try:
            pil_img = render_cnc_preview_image(selected)
            tk_img = ImageTk.PhotoImage(pil_img)
            photo_holder["img"] = tk_img
            preview_lbl.config(image=tk_img)
            info_lbl.config(
                text=(
                    f"UI Regular : {selected['ui_regular'].name}\n"
                    f"UI Bold    : {selected['ui_bold'].name}\n"
                    f"Mono DRO   : {selected['mono_bold'].name}"
                )
            )
        except Exception as exc:
            status_var.set(f"Preview error: {exc}")

    def on_select(_evt: object) -> None:
        sel = listbox.curselection()
        if not sel:
            return
        idx = sel[0]
        if 0 <= idx < len(filtered_fonts):
            name, path = filtered_fonts[idx]
            slot = active_slot.get()
            selected[slot] = path
            status_var.set(f"Previewing {slot} = {name}")
            update_preview()

    listbox.bind("<<ListboxSelect>>", on_select)

    def browse_file() -> None:
        chosen = filedialog.askopenfilename(
            title=f"Choose TrueType/OpenType font for {active_slot.get()}",
            filetypes=[("TrueType / OpenType Fonts", "*.ttf *.otf"), ("All files", "*.*")],
        )
        if chosen:
            selected[active_slot.get()] = pathlib.Path(chosen)
            status_var.set(f"Loaded custom file: {pathlib.Path(chosen).name}")
            update_preview()

    def reset_defaults() -> None:
        defs = ensure_default_roboto_fonts()
        selected.update(defs)
        status_var.set("Reset to default open-source Roboto + Roboto Mono (Apache-2.0)")
        update_preview()

    def save_and_generate() -> None:
        try:
            save_font_config(selected)
            generate_header(selected)
            status_var.set(f"Saved {FONT_CONFIG_PATH.name} and regenerated smooth_fonts.h!")
            messagebox.showinfo(
                "Fonts Updated",
                f"Saved custom fonts to:\n{FONT_CONFIG_PATH}\n\n"
                f"Regenerated:\n{OUT_HEADER}\n\n"
                "Run `pio run -t upload` to flash your new fonts!",
            )
        except Exception as exc:
            messagebox.showerror("Font Generation Failed", str(exc))

    btn_row = tk.Frame(right, bg="#0c0f14")
    btn_row.pack(fill=tk.X, pady=(6, 6))
    tk.Button(btn_row, text="Browse .ttf / .otf...", command=browse_file, bg="#1e293b", fg="#f8fafc", padx=10, pady=6).pack(side=tk.LEFT, padx=(0, 8))
    tk.Button(btn_row, text="Reset to Roboto Default", command=reset_defaults, bg="#1e293b", fg="#f8fafc", padx=10, pady=6).pack(side=tk.LEFT, padx=(0, 8))
    tk.Button(btn_row, text="Save & Generate for Next Build", command=save_and_generate, bg="#f59e0b", fg="#0c0f14", font=("sans-serif", 10, "bold"), padx=14, pady=6).pack(side=tk.RIGHT)

    tk.Label(right, textvariable=status_var, fg="#94a3b8", bg="#0c0f14").pack(anchor="w", pady=(4, 0))

    update_preview()
    root.mainloop()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate smooth_fonts.h for ESP32-S3 7\" Touch Display")
    parser.add_argument("--select", action="store_true", help="Open interactive system font browser with live CNC preview")
    parser.add_argument("--ui-regular", help="Path to UI regular .ttf/.otf font")
    parser.add_argument("--ui-bold", help="Path to UI bold .ttf/.otf font")
    parser.add_argument("--mono-bold", help="Path to monospace bold .ttf/.otf font")
    parser.add_argument("--preset-roboto", action="store_true", help="Ignore font_config.json and regenerate using default Roboto + Roboto Mono")
    parser.add_argument("--save-config", action="store_true", help="Write resolved font paths to devices/esp32_touch_7/font_config.json")
    args = parser.parse_args(argv)

    if args.select:
        return launch_interactive_font_browser()

    paths = resolve_font_paths(
        ui_regular=args.ui_regular,
        ui_bold=args.ui_bold,
        mono_bold=args.mono_bold,
        use_default_preset=args.preset_roboto,
    )
    if args.save_config:
        save_font_config(paths)
    generate_header(paths)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
