---
name: meme3d-studio
description: Turn photos or memes into multi-color 3D-printable fridge magnets, keychains and pendants with a local pixel-relief studio — Bambu Studio / OrcaSlicer 3MF with AMS filament colors, configurable hangers, magnet pockets with shrink + fit allowance and pause layers, high-resolution smooth mode, WebGL preview. Use when asked to convert an image into a 3D print, keychain, fridge magnet or pendant, to generate a printable 3MF/STL, or to edit a meme3d Studio project.
version: 0.3.6
license: MIT
compatibility: Python 3.10+; Windows recommended (Bambu Studio profiles), works without profiles in a generic fallback
---

# meme3d Studio

meme3d Studio converts one image into a **pixel-relief multi-color print**: keychain, pendant, or fridge magnet. It outputs a real Bambu project `.3mf` (filament colors, per-part extruders, printer preset, layer heights, magnet pause metadata), a mono `.stl`, a coordinate/pattern `.png` and a project `.json`. A local FastAPI web workbench provides canvas painting, overlays, history, palettes, presets, batch import, project reload and a draggable WebGL 3D preview.

The app lives in `scripts/` next to this file. Resolve every relative path against the skill directory. The same files are also at the repository root for direct human use.

## Quick start (local web workbench)

Requirements: Python 3.10+, pip. On Windows, having Bambu Studio installed gives live printer/filament presets (A1/A1 mini/P1S/X1C/H2D/P3C/H3C/X2D …); without profiles the app falls back to generic settings and defaults to A1.

```powershell
cd scripts
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
# opens http://127.0.0.1:8000  (add ?port=... support is not implemented; default 8000)
```

macOS/Linux: `.venv/bin/python -m pip install -r requirements.txt && .venv/bin/python app.py`.

If a server is already running on 8000, reuse `http://127.0.0.1:8000/api/health` instead of starting another. Keep the job in the background and verify `/api/health` returns `{"ok": true}` before telling the user to refresh.

## Headless Python API (for agents without a browser)

```python
import sys
from PIL import Image
import studio_core as S

img = Image.open("input.png").convert("RGBA")
cfg = {
    "form": "keychain",            # keychain | pendant | magnet
    "target_w_mm": 55, "nozzle_mm": 0.4, "colors": 4,
    "bg_mode": "remove", "shape": "silhouette",
    "geometry": "stepped",         # stepped | smooth (high-resolution flat colors)
    "base_mm": 2.4, "color_delta_mm": 0.6,
    "printer": "Bambu Lab A1 0.4 nozzle",  # "" for generic fallback
    "tab": {"enabled": True},      # hanger parameters: see collectConfig() in static/index.html
    "magnet": {"enabled": False},
}
res = S.process_image(img, cfg)                      # grid + palette + labels_b64 + warnings
labels = S.b64_decode(res["labels_b64"], (res["grid"]["H"], res["grid"]["W"]))
cfg2 = dict(cfg, cell_mm=res["grid"]["cell_mm"])      # ALWAYS pass back the produced cell_mm
files, warnings = S.export_item(labels, cfg2, res["palette"], name="my_keychain",
                                filament_types=["PLA Basic"] * len(res["palette"]))
for filename, data in files.items():
    open(filename, "wb").write(data)
```

For the complete set of field names, see `collectConfig()` in `scripts/static/index.html`; prefer the web UI or those defaults if unsure.

Useful parameters (defaults in `scripts/static/index.html`):

- `target_w_mm`, `cell_mm` (null = auto ≈ nozzle×1.5), `detail_boost` 1–4 (scales both grid and physical size; ×2 with 0.4 nozzle ≈ 0.2 nozzle detail at 2× size).
- `geometry`: `stepped` (each color raised by `color_delta_mm`) or `smooth` (all colors same height). With `cell_mm` empty, smooth uses `smooth_refine` 1–4 (default 2) to subdivide the auto cell. An explicit `cell_mm` is never refined twice.
- `colors` 2–4 normally, 2–32 with `multi_ams: true`; optional `transparent_base` adds a translucent slot 1.
- `tab`: enabled/side(top|bottom|left|right)/pos(0–1)/shape(rounded_rect|circle)/width_mm/depth_mm/radius_mm/overlap_mm/hole(round|none)/hole_d_mm.
- `magnet`: enabled, count (1–12), shape(circle|rect|rounded), d_mm/w_mm/h_mm/radius_mm, **thickness_mm** (actual magnet thickness), `clearance_mm` (in-plane per side), `depth_clearance_mm` (thickness allowance), `bottom_mm`, `top_mm` (null = auto), `align_layers`, `shrinkage_pct` (null = auto from filament), `positions` [[x,y],…] relative to canvas centre mm, `items` per-magnet overrides (shape/size/thickness/…), `insert_pauses`.
  - Effective pocket width = (magnet width + 2×clearance)/(1−shrink%). Pocket height model = (thickness + depth_clearance)/(1−shrink%). Auto top adds that height to bottom, rounded up to whole layer heights. Bottom > 0 makes a true internal cavity; bottom = 0 opens at the build plate.
  - Print pauses: computed from the pocket top: closure layer top_z = first layer top above pocket top; pause happens at start of that layer (= after the last layer before closure) — same top groups one pause. With `insert_pauses` true, `Metadata/custom_gcode_per_layer.xml` (type="1" PausePrint, M400 U1 etc.) is added to the 3MF.
- `layer_height_mm` 0.04–0.24 (0.04 experimental), `first_layer_height_mm` null = same. Both are written to `project_settings.config` as strings and added to `different_settings_to_system[0]` so Bambu Studio actually applies them.
- `printer` selects an A1/A1 mini/P1S/X1C/H3C etc preset. `filament_types` list (aligned with palette slots) goes to `export_item`.
- `detail_boost`/`smooth_refine` change the grid; call `process_image` again after changing them. `export_item` needs `cfg2["cell_mm"] = res["grid"]["cell_mm"]`.

## Print realism / gotchas

- **Nozzle line width beats grid resolution.** 0.4 nozzle defaults: line_width 0.45 mm, top 0.40 mm; 0.2 nozzle: 0.22 mm. A `cell_mm` below the line width raises a warning: thin color regions may merge/disappear in slicing. High-res does not change line width. Print slice preview to confirm.
- **Bambu Studio AMS limits:** A1/A1 mini ≈4 colors, H3C ≈9; above a model's official limit Studio may say “3MF file configuration invalid” and approximate/reorder colors. OrcaSlicer reads the same 3MF correctly (verified for 9 colors on H3C). The UI shows an orange notice when exceeded. Non-official/expanded AMS: use OrcaSlicer or a printer preset that officially supports that slot count.
- **Huge grids allowed but slow:** limits are 800,000 image cells (`MAX_PROCESS_CELLS`) and 1,200,000 layout cells (`MAX_EXPORT_CELLS`). 0.2 nozzle + smooth ×2 + detail_boost ×2 (55 mm keychain, tab on) = 733×733 image grid / 845×845 layout → ~37 s export, 17.5 MB 3MF, 64 MB total ZIP output on an Intel N97. Warn the user; run export in background and wait for completion.
- **Magnet handle off-canvas bug fixed:** `mag_pos` is in absolute mm; `detail_boost`/`target_w_mm`/`form` changes rescale it on the next successful regenerate, and overlay sanitizes centres back inside the canvas.
- **Pauses + variable layer height:** pause events are computed from the chosen fixed layer height and first-layer height; true adaptive/“variable layer height” is generated inside the slicer and must be verified manually. `adaptive_layer_height` is forced to 0 in the exported project.
- **Printer profiles location:** Windows `C:\Program Files\Bambu Studio\resources\profiles` and `D:\Bambu Studio\resources\profiles` (also `BAMBU_PROFILES_DIR`). Live presets come from the local Bambu Studio install; this is not a redistribution of Bambu's profiles.
- **Presets / project reload:** the UI stores user presets in `presets_user.json` (not part of the skill). Export `.json` project contains labels, palette, filament types, transparent-base and config; “载入项目 JSON…” restores it without re-quantizing. A loaded project has no `image_id` → “重新生成” requires re-selecting the image.

## Web UI map (for guiding the user)

- Left: printer, form, target width, nozzle, cell, detail boost, layer height, geometry/smooth refine, background, outline, islands, thicknesses, tabs, magnet fields (thickness, planar clearance, depth clearance, shrink, bottom/top, per-magnet rows), multi-AMS/colors, user preset slots.
- Toolbar: file picker, overlay slider, grid, eraser, brush, undo, **导出 ZIP**, **批量导入…** (multi-select images → queue; blue waiting toast + green completion toast; click queue items to load), **3D 预览** (WebGL trackball: drag 360° around any axis, can see belly/back; wheel zoom; double-click reset), **载入项目 JSON…**.
- Canvas: left paint, right undo, middle flood fill, drag T (hanger) / M (magnet) handles.
- Bottom notices: orange AMS slot warning, blue magnet pause notice with top_z / pause_z.

## Files

- `scripts/static/index.html` — single-file UI and canvas/WebGL code.
- `scripts/app.py` — FastAPI (`/api/health`, `/api/presets`, `/api/userpresets`, `/api/process`, `/api/overlay`, `/api/export`, `/api/batch`).
- `scripts/studio_core.py` — quantization, layout/masks, cavity mesh generator, 3MF/STL/PNG/JSON export, pause metadata, layer-height patching.
- `scripts/meme3d.py` — legacy grid-relief CLI and reusable mesh helpers.
- `references/STUDIO.md` — full Chinese feature guide + changelog (latest v0.3.6).
- `references/M4_MODULAR_DESIGN.md` — design draft for removable backplate / stand / LED base (not implemented yet).
- Experimental color mixing: set `dither: true` for Floyd–Steinberg spatial dithering onto the existing palette (not translucent HueForge stacking; slice-preview small colors).
- Root README / `docs/` — public project documentation.

## Credits / license

Original project MIT © 2026 tuoyanzhengzhuanzhi and DeepSeek (AI co-author). Not affiliated with Bambu Lab, OrcaSlicer or DeepSeek. Always slice-preview before printing; magnet pause layers and AMS slot mapping are your responsibility to verify.
