# meme3d Studio

Turn a photo or meme into a **multi-color 3D-printable fridge magnet, keychain or pendant** — locally, on your own PC.

This DSH bundle adds the `meme3d-studio` skill to DeepSeek Harness. It does **not** include a web UI in the DSH sidebar: the skill teaches the agent when to use meme3d Studio, how to start its local FastAPI workbench, and how to call the Python API headlessly. The workbench itself is a single-page Canvas app served at `http://127.0.0.1:8000`.

![meme3d Studio demo pattern](https://raw.githubusercontent.com/tuoyanzhengzhuanzhi/meme3d-studio/main/assets/demo_pattern.png)

## What the skill covers

- **Pixel-relief pipeline:** background removal, k-means palette (2–32 colors), configurable hang tab with hole, magnet pockets, island keep/bridge/drop, palette painting/eraser, undo, overlay and grid.
- **Two 3D branches:** stepped relief (`color_delta_mm` per color), or flat high-resolution smooth mode (`smooth_refine` ×1–×4). An optional **detail boost** ×1–×4 scales grid + physical size (0.4 nozzle ×2 ≈ 0.2 nozzle detail at 2× size).
- **Bambu Studio / OrcaSlicer 3MF:** real multi-color project with per-part extruders, printer + filament presets read from your local Bambu Studio install, chosen layer height (0.04–0.24 mm) and first-layer height written to `project_settings.config` **and** `different_settings_to_system` so the slicer applies them. A mono STL, coordinate pattern PNG and project JSON are exported alongside.
- **Magnet engineering:** per-magnet shapes/sizes/thickness; pocket size adds planar clearance; pocket height adds thickness clearance; all compensated by filament shrinkage (auto table: PLA 0.3%, PETG 0.4%, ABS 0.7%, ASA 0.6%, … or manual %); choose bottom/top heights (true internal cavity when bottom > 0), layer rounding, cavity walls and under-side mesh.
- **Print pauses:** `Metadata/custom_gcode_per_layer.xml` PausePrint events at the closure layer start — after the last layer before the pocket is closed; groups by equal top height; uses the probe's `machine_pause_gcode` (default `M400 U1`).
- **Safety notices:** orange AMS limit hint (A1/A1 mini = 4 colors, H3C = 9 colors; above that Bambu Studio may reject or recolor; OrcaSlicer is recommended for multi-AMS/modded AMS); blue magnet pause notice with top_z/pause_z; line-width vs `cell_mm` warning and large-grid warning.
- **Workflow tools:** user presets (server-side `presets_user.json`), **batch import** with queue + waiting/completion toasts (then export a queue ZIP), **project JSON reload**, and a **WebGL 3D preview** that you can drag around X/Y/Z freely (trackball, underside included) with wheel zoom and double-click reset.

## How to use it

1. Install this bundle from the plugin market index (Discover) or the Git repository. The skill appears in the DSH skill catalog as `meme3d-studio`.
2. Ask e.g. “把这张表情包做成 0.4 喷嘴的 55mm 彩色钥匙扣，导出一个 3MF” and attach the image path. The agent loads the skill and uses the studio.
3. Or start the workbench manually:
   ```powershell
   cd packages/dsh-meme3d-studio  # for the skill copy: skills/meme3d-studio/scripts
   ```
   The full quick-start commands, Python API example and parameter reference are inside `SKILL.md` (also bundled at the repo's `skills/meme3d-studio/SKILL.md`).

## Requirements / limits

- Python 3.10+ with pip. Windows recommended; Bambu Studio installed for live machine/process/filament presets (the app falls back to generic settings otherwise).
- Not affiliated with Bambu Lab, OrcaSlicer, or DeepSeek. Always slice-preview; AMS slot mapping, magnet fit, pause positions and shrinkage are print-shop responsibilities.
- DSH compatibility: tested with DSH 0.3.x (`engines.dsh >=0.3.0-rc.1`). Requires the `skills` service (present in the standard DSH profile).
- Very large grids are allowed (800k image cells / 1.2M layout cells) but can take ~tens of seconds and produce large files.

## Source

GitHub: <https://github.com/tuoyanzhengzhuanzhi/meme3d-studio> · MIT © 2026 tuoyanzhengzhuanzhi and DeepSeek (AI co-author)
