"""meme3d studio core: configurable image -> 3D print objects (v0.2).

Reuses low-level helpers from meme3d.py (meshing, STL writer, quantizer).
"""
from __future__ import annotations

import base64
import json
import math
import os
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import meme3d as M


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def hexcolor(rgb) -> str:
    return '#%02X%02X%02X' % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def parse_hex(h: str) -> Tuple[int, int, int]:
    h = h.strip().lstrip('#')
    if len(h) == 3:
        h = ''.join(c * 2 for c in h)
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def b64_encode(arr: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(arr, dtype='<i2').tobytes()).decode('ascii')


def b64_decode(s: str, shape) -> np.ndarray:
    raw = base64.b64decode(s)
    return np.frombuffer(raw, dtype='<i2').reshape(shape).astype(np.int16).copy()


def auto_cell(cfg) -> float:
    explicit = bool(cfg.get('cell_mm'))
    if explicit:
        base = float(cfg['cell_mm'])
    else:
        nozzle = float(cfg.get('nozzle_mm', 0.4) or 0.4)
        base = nozzle * 1.5
    # M2: smooth branch runs at a finer internal grid (1~4x refinement).
    # Only the 'auto' cell is refined; an explicit cell_mm is used as-is so that
    # the grid cell stored after processing (=grid.cell_mm) never gets refined twice.
    if cfg.get('geometry') == 'smooth' and not explicit:
        try:
            rf = float(cfg.get('smooth_refine', 1) or 1)
        except Exception:
            rf = 1.0
        rf = min(4.0, max(1.0, rf))
        base = base / rf
    return round(min(5.0, max(0.08, base)), 3)


# ---------------------------------------------------------------------------
# Bambu Studio presets (printer / filament metadatas)
# ---------------------------------------------------------------------------

_PROFILE_CANDIDATES = [
    os.environ.get('BAMBU_PROFILES_DIR'),
    r'C:\Program Files\Bambu Studio\resources\profiles',
    r'D:\Bambu Studio\resources\profiles',
]

_PREFERRED_FILAMENT_TYPES = [
    'PLA Basic', 'PLA Matte', 'PLA Translucent', 'PLA Silk', 'PLA-CF',
    'PETG Basic', 'PETG Translucent', 'PETG-CF', 'ABS', 'ASA', 'TPU 95A', 'PC', 'PA-CF',
]


def find_profiles_dir():
    for c in _PROFILE_CANDIDATES:
        if c and Path(c).is_dir():
            return str(c)
    return None


def _preset_library():
    try:
        from bambu3mf.presets import PresetLibrary
    except Exception:
        return None
    d = find_profiles_dir()
    if not d:
        return None
    try:
        return PresetLibrary(d)
    except Exception:
        return None


def get_presets():
    lib = _preset_library()
    printers, types = [], []
    if lib is not None:
        printers = sorted(m for m in lib._paths['machine']
                          if m.startswith('Bambu Lab') and 'template' not in m)
        all_fils = list(lib._paths.get('filament', {}).keys())
        for t in _PREFERRED_FILAMENT_TYPES:
            if any(n.startswith('Bambu ' + t + ' @') for n in all_fils):
                types.append(t)
    if not types:
        types = ['PLA Basic', 'PETG Basic', 'ABS', 'TPU 95A']
    return {'printers': printers, 'filament_types': types,
            'profiles_dir': find_profiles_dir()}


def _resolve_filament_preset(lib, printer, ftype):
    """Best-effort mapping of a filament type to an installed preset name."""
    if lib is None or not printer:
        return ''
    try:
        machine = lib.resolve('machine', printer)
    except Exception:
        return ''
    default = (machine.get('default_filament_profile') or [''])[0]
    suffix = default.split('@', 1)[1].strip() if '@' in default else ''
    names = list(lib._paths.get('filament', {}).keys())
    cands = [n for n in names if n.startswith('Bambu ' + ftype + ' @') or n.startswith('Bambu ' + ftype + ' ')]
    if suffix:
        exact = [n for n in cands if n.endswith('@' + suffix)]
        if exact:
            return exact[0]
    # fallback: same family keyword (first word of suffix, e.g. BBL A1)
    fam = suffix.split(' ')[:2]
    if fam:
        fam = ' '.join(fam)
        partial = [n for n in cands if fam and fam in n]
        if partial:
            return partial[0]
    return ''


def _printer_bed(lib, printer, default=256.0):
    if lib is None or not printer:
        return default
    try:
        machine = lib.resolve('machine', printer)
        corners = [[float(n) for n in c.split('x')] for c in machine['printable_area']]
        w = max(p[0] for p in corners) - min(p[0] for p in corners)
        h = max(p[1] for p in corners) - min(p[1] for p in corners)
        return min(w, h)
    except Exception:
        return default


def _bambu_app_version():
    """Match the installed Bambu Studio version so the 3MF opens without warnings."""
    import subprocess
    for exe in (r'D:\Bambu Studio\bambu-studio.exe', r'C:\Program Files\Bambu Studio\bambu-studio.exe'):
        if not os.path.exists(exe):
            continue
        try:
            out = subprocess.run(['powershell', '-NoProfile', '-Command',
                                  "(Get-Item '%s').VersionInfo.FileVersion" % exe],
                                 capture_output=True, text=True, timeout=8)
            ver = (out.stdout or '').strip().splitlines()
            ver = ver[-1].strip() if ver else ''
            if ver and ver[0].isdigit():
                parts = ver.split('.')
                if len(parts) >= 4:
                    return 'BambuStudio-' + '.'.join(parts[:4])
        except Exception:
            pass
    return None


# ---------------------------------------------------------------------------
# masks (consistent with build_mesh: row 0 = top, y up)
# ---------------------------------------------------------------------------

def _cell_centers(H, W, cell):
    xs = (np.arange(W) + 0.5) * cell
    ys = (H - (np.arange(H) + 0.5)) * cell
    return np.meshgrid(xs, ys)


def mask_rounded_rect(H, W, cell, x0, y0, x1, y1, r):
    X, Y = _cell_centers(H, W, cell)
    r = max(0.0, float(r))
    inside = (X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)
    if r > 0:
        cx0 = x0 + r
        cx1 = x1 - r
        cy0 = y0 + r
        cy1 = y1 - r
        in_corner = inside & (
            ((X < cx0) & (Y < cy0)) | ((X < cx0) & (Y > cy1)) |
            ((X > cx1) & (Y < cy0)) | ((X > cx1) & (Y > cy1)))
        # nearest rounded-centre for corner test
        qx = np.clip(X, cx0, cx1)
        qy = np.clip(Y, cy0, cy1)
        inside = np.where(in_corner, (X - qx) ** 2 + (Y - qy) ** 2 <= r * r, inside)
    return inside


def mask_circle(H, W, cell, cx, cy, r):
    X, Y = _cell_centers(H, W, cell)
    return (X - cx) ** 2 + (Y - cy) ** 2 <= r * r


# ---------------------------------------------------------------------------
# image processing
# ---------------------------------------------------------------------------

def load_image(data_or_path) -> Image.Image:
    im = Image.open(data_or_path).convert('RGBA')
    return im


def _grid_for(w0, h0, cfg, cell, form):
    target = float(cfg.get('target_w_mm', 70.0 if form == 'magnet' else (55.0 if form == 'keychain' else 40.0)))
    boost = float(cfg.get('detail_boost', 1) or 1)
    boost = min(4.0, max(1.0, boost))
    target = target * boost
    target = min(400.0, max(10.0, target))
    if form == 'magnet':
        margin = float(cfg.get('margin_mm', 2.0))
        img_w = max(2.0, target - 2 * margin)
        W = max(8, int(round(img_w / cell)))
        H = max(8, int(round(img_w * h0 / w0 / cell)))
    else:
        W = max(8, int(round(target / cell)))
        H = max(8, int(round(target * h0 / w0 / cell)))
    return W, H


def analyze_islands(labels: np.ndarray):
    """Connected components of label >= 0.  Returns list sorted by size desc."""
    from collections import deque
    mask = labels >= 0
    H, W = mask.shape
    seen = np.zeros_like(mask, bool)
    comps = []
    for y in range(H):
        for x in range(W):
            if mask[y, x] and not seen[y, x]:
                cells = []
                dq = deque([(y, x)])
                seen[y, x] = True
                while dq:
                    cy, cx = dq.popleft()
                    cells.append((cy, cx))
                    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < H and 0 <= nx < W and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True
                            dq.append((ny, nx))
                arr = np.array(cells, np.int32)
                comps.append(arr)
    comps.sort(key=lambda a: (-len(a), int(a[:, 0].min()), int(a[:, 1].min())))
    islands = []
    for i, arr in enumerate(comps, start=1):
        ys, xs = arr[:, 0], arr[:, 1]
        islands.append({
            'id': i, 'size': int(len(arr)),
            'bbox': [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())],
            'cells': (ys, xs),
        })
    return islands


def _island_map(labels, islands):
    H, W = labels.shape
    imap = np.zeros((H, W), np.int32)
    for isl in islands:
        ys, xs = isl['cells']
        imap[ys, xs] = isl['id']
    return imap


def _sample_pts(ys, xs, limit=500):
    n = len(ys)
    if n <= limit:
        return ys.astype(np.float64), xs.astype(np.float64)
    idx = np.linspace(0, n - 1, limit).astype(int)
    return ys[idx].astype(np.float64), xs[idx].astype(np.float64)


def _draw_bridge(labels, imap, arr_src_cells, dst_pts, radius_cells):
    if dst_pts[0].size == 0:
        return
    sy, sx = arr_src_cells
    sy_s, sx_s = _sample_pts(sy, sx)
    dst = np.stack(dst_pts, axis=1)  # (n,2) y,x
    # nearest pair brute force on samples
    d = (sy_s[:, None] - dst[None, :, 0]) ** 2 + (sx_s[:, None] - dst[None, :, 1]) ** 2
    i, j = np.unravel_index(int(d.argmin()), d.shape)
    y0, x0 = sy_s[i], sx_s[i]
    y1, x1 = dst[j, 0], dst[j, 1]
    H, W = labels.shape
    steps = int(max(abs(y1 - y0), abs(x1 - x0)) * 2) + 2
    rad = max(1, int(round(radius_cells)))
    offs = [(oy, ox) for oy in range(-rad, rad + 1) for ox in range(-rad, rad + 1)
            if oy * oy + ox * ox <= rad * rad]
    for k in range(steps + 1):
        t = k / max(1, steps)
        y = int(round(y0 + (y1 - y0) * t))
        x = int(round(x0 + (x1 - x0) * t))
        for oy, ox in offs:
            yy, xx = y + oy, x + ox
            if 0 <= yy < H and 0 <= xx < W and labels[yy, xx] < 0:
                labels[yy, xx] = 0
                imap[yy, xx] = 0


# ---------------------------------------------------------------------------
# process (image -> labels) for the web UI
# ---------------------------------------------------------------------------

def _dither_labels(target_rgb, mask, pal, fallback):
    """Experimental colour mixing: Floyd–Steinberg error diffusion onto the
    k-means palette.  Neighbouring cells alternate between available filament
    colours to approximate in-between tones (spatial dithering, not physical
    translucent stacking).  Pure Python loop; typical grids are small."""
    work = np.asarray(target_rgb, np.float32).copy()
    pal = np.asarray(pal, np.float32)
    out = fallback.copy()
    H, W = mask.shape
    for y in range(H):
        for x in range(W):
            if not mask[y, x]:
                continue
            old = work[y, x].copy()
            idx = int(((pal - old) ** 2).sum(axis=1).argmin())
            out[y, x] = idx
            err = old - pal[idx]
            if x + 1 < W and mask[y, x + 1]:
                work[y, x + 1] += err * (7.0 / 16.0)
            if y + 1 < H:
                if x > 0 and mask[y + 1, x - 1]:
                    work[y + 1, x - 1] += err * (3.0 / 16.0)
                if mask[y + 1, x]:
                    work[y + 1, x] += err * (5.0 / 16.0)
                if x + 1 < W and mask[y + 1, x + 1]:
                    work[y + 1, x + 1] += err * (1.0 / 16.0)
    return out


def process_image(im: Image.Image, cfg: dict) -> dict:
    raw = np.array(im.convert('RGBA'))
    h0, w0 = raw.shape[:2]
    form = cfg.get('form', 'keychain')
    cell = auto_cell(cfg)
    W, H = _grid_for(w0, h0, cfg, cell, form)
    if W * H > MAX_PROCESS_CELLS:
        raise ValueError('网格过大（%d×%d=%d 格，上限 %d）。请降低平滑细化或细节增强倍率，或增大 cell_mm' % (
            W, H, W * H, MAX_PROCESS_CELLS))
    shape = cfg.get('shape', 'silhouette')
    bg_mode = cfg.get('bg_mode', 'remove')
    tol = float(cfg.get('bg_tolerance', 22))
    warnings = []
    if W * H > 200000:
        warnings.append('网格较大（%d×%d=%d 格）：处理/导出会明显变慢，3MF 文件可能几十到上百 MB' % (W, H, W * H))
    nozzle = float(cfg.get('nozzle_mm', 0.4) or 0.4)
    if cell < nozzle * 0.9:
        warnings.append('cell (%.2fmm) 小于喷嘴出线宽度 (%.2fmm)：细于线宽的色块可能被切片器合并；'
                        '建议改用 0.2 喷嘴，或调大「细节增强」倍率放大实物尺寸，或调大 cell_mm' % (cell, nozzle))

    if form == 'magnet' or shape == 'rect':
        rgb_hi = np.ascontiguousarray(raw[:, :, :3])
        alpha_hi = np.full(raw.shape[:2], 255, np.uint8)
        mask_cells = np.ones((H, W), bool)
        proc = None
    else:
        proc = M.flood_bg(im, tol=tol) if bg_mode == 'remove' else raw
        rgb_hi = np.ascontiguousarray(proc[:, :, :3])
        alpha_hi = np.ascontiguousarray(proc[:, :, 3])
        a_small = np.asarray(Image.fromarray(alpha_hi, 'L').resize((W, H), Image.BOX), np.float32) / 255.0
        mask_cells = a_small >= 0.35

    k = int(cfg.get('colors', 4))
    k = max(2, min(32, k))
    pal, labels, base = M.quantize_labels(rgb_hi, alpha_hi, mask_cells, (W, H), k)
    pal = np.clip(pal, 0, 255).astype(np.uint8)
    if cfg.get('dither'):
        try:
            target = np.asarray(Image.fromarray(rgb_hi, 'RGB').resize((W, H), Image.BOX), np.float32)
            labels = _dither_labels(target, mask_cells, pal.astype(np.float32), labels)
            warnings.append('实验性混色（抖动）：已用 Floyd–Steinberg 误差扩散混排可用耗材颜色近似过渡色；'
                            '小色块受喷嘴线宽影响，请切片预览确认。')
        except Exception as e:
            warnings.append('抖动混色失败（已退回普通量化）: %r' % (e,))

    # sticker border = dilate silhouette
    if form != 'magnet' and shape == 'silhouette' and cfg.get('border_mm', 0) > 0:
        r = int(round(float(cfg['border_mm']) / cell))
        if r > 0:
            mask = labels >= 0
            im_mask = Image.fromarray((mask * 255).astype(np.uint8), 'L')
            im_mask = im_mask.filter(ImageFilter.MaxFilter(2 * r + 1))
            dm = np.array(im_mask) > 127
            newc = dm & (labels < 0)
            labels[newc] = 0

    islands = analyze_islands(labels)
    imap = _island_map(labels, islands)
    plan = cfg.get('island_plan') or {}
    default_action = cfg.get('island_mode', 'keep') or 'keep'

    actions = {}
    for isl in islands:
        iid = isl['id']
        if iid == 1:
            act = 'keep'
        else:
            act = plan.get(str(iid), plan.get(iid, None))
            if act is None:
                act = default_action if default_action in ('keep', 'bridge', 'drop') else 'keep'
            if act not in ('keep', 'bridge', 'drop'):
                act = 'keep'
        actions[iid] = act

    # drop first
    for isl in islands:
        if actions[isl['id']] == 'drop':
            ys, xs = isl['cells']
            labels[ys, xs] = -1

    # bridges: connect each bridge island to the largest kept component (the main body)
    bridge_ids = [isl['id'] for isl in islands if actions[isl['id']] == 'bridge']
    if bridge_ids:
        rad = max(1.0, float(cfg.get('bridge_mm', 2.5)) / cell / 2.0)
        for isl in islands:
            if isl['id'] not in bridge_ids:
                continue
            comps = analyze_islands(labels)
            if not comps:
                break
            main = comps[0]
            mys, mxs = main['cells']
            idx = np.linspace(0, len(mys) - 1, min(len(mys), 600)).astype(int)
            dst = np.stack([mys[idx], mxs[idx]], axis=1)
            ys, xs = isl['cells']
            _draw_bridge(labels, imap, (ys, xs), (dst[:, 0], dst[:, 1]), rad)

    # rebuild islands list for display after actions (optional)
    islands_out = [{'id': i['id'], 'size': i['size'], 'bbox': i['bbox'], 'action': actions[i['id']]}
                   for i in islands]
    pal_hex = [hexcolor(c) for c in pal]
    return {
        'grid': {'W': W, 'H': H, 'cell_mm': cell},
        'palette': pal_hex,
        'labels_b64': b64_encode(labels.astype(np.int16)),
        'islands': islands_out,
        'warnings': warnings,
        'form': form, 'shape': shape,
    }


# ---------------------------------------------------------------------------
# geometry / export
# ---------------------------------------------------------------------------

def _build_tab_masks(Hc, Wc, cell, x0, x1, y0, y1, tab, warnings):
    """Returns (tab_mask, hole_mask).  Canvas mm coords: x right, y up."""
    side = tab.get('side', 'top')
    pos = float(tab.get('pos', 0.5))
    w = float(tab.get('width_mm', 14.0))
    depth = float(tab.get('depth_mm', 8.0))
    r = float(tab.get('radius_mm', 3.0))
    overlap = float(tab.get('overlap_mm', 2.0))
    shape = tab.get('shape', 'rounded_rect')
    hole_type = tab.get('hole', 'round')
    hole_d = float(tab.get('hole_d_mm', 4.5))
    pos = min(1.0, max(0.0, pos))

    Horizontal = side in ('top', 'bottom')
    if Horizontal:
        e0, e1 = x0, x1
        edge = y1 if side == 'top' else y0
        sign = 1.0 if side == 'top' else -1.0
    else:
        e0, e1 = y0, y1
        edge = x1 if side == 'right' else x0
        sign = 1.0 if side == 'right' else -1.0
    half = w / 2.0
    span = e1 - e0
    if span > w:
        center = e0 + half + pos * (span - w)
    else:
        center = (e0 + e1) / 2.0

    tm = np.zeros((Hc, Wc), bool)
    hm = np.zeros((Hc, Wc), bool)
    if shape == 'circle':
        rt = w / 2.0
        c_out = edge + sign * (depth - rt)
        if Horizontal:
            cx, cy = center, c_out
        else:
            cx, cy = c_out, center
        tm = mask_circle(Hc, Wc, cell, cx, cy, rt)
        hc = (cx, cy)
    else:
        if Horizontal:
            xa, xb = center - half, center + half
            if side == 'top':
                ya, yb = edge - overlap, edge + depth
            else:
                ya, yb = edge - depth, edge + overlap
        else:
            if side == 'right':
                xa, xb = edge - overlap, edge + depth
            else:
                xa, xb = edge - depth, edge + overlap
            ya, yb = center - half, center + half
        tm = mask_rounded_rect(Hc, Wc, cell, xa, ya, xb, yb, r)
        hc_out = edge + sign * (depth / 2.0)
        hc = (center, hc_out) if Horizontal else (hc_out, center)
    if hole_type != 'none' and hole_d > 0:
        if hole_d / 2.0 + 1.0 > depth / 2.0 + 0.01:
            warnings.append('挂耳孔可能离挂耳外缘太近（孔半径+1mm 超过 depth/2），建议加大挂耳深度')
        hm = mask_circle(Hc, Wc, cell, hc[0], hc[1], hole_d / 2.0)
    return tm, hm, hc


# Safety limits (raised in v0.3.3 so that e.g. 0.2 nozzle + smooth x2 + detail boost x2
# = 733x733 image cells (~537k) can be attempted).
MAX_PROCESS_CELLS = 800000
MAX_EXPORT_CELLS = 1200000

SHRINK_PCT = {
    'PLA Basic': 0.3, 'PLA Matte': 0.3, 'PLA Translucent': 0.3, 'PLA Silk': 0.3, 'PLA-CF': 0.2,
    'PETG Basic': 0.4, 'PETG Translucent': 0.4, 'PETG-CF': 0.2,
    'ABS': 0.7, 'ASA': 0.6, 'TPU 95A': 0.6, 'PC': 0.6, 'PA-CF': 0.3,
}


def _clamp_layer_height(v):
    try:
        h = float(v)
    except Exception:
        return None
    return min(0.24, max(0.04, h))


def _layer_height_mm(cfg):
    h = _clamp_layer_height(cfg.get('layer_height_mm'))
    if h:
        return h
    lib = _preset_library()
    printer = (cfg.get('printer') or '').strip()
    if lib is not None and printer:
        try:
            settings = lib.project_settings(printer)
            return _clamp_layer_height(settings.get('layer_height', 0.2)) or 0.2
        except Exception:
            pass
    return 0.2


def _first_layer_height_mm(cfg, lh=None):
    lh = lh or _layer_height_mm(cfg)
    h = _clamp_layer_height(cfg.get('first_layer_height_mm'))
    return h if h else lh


def _magnet_shrink_pct(cfg):
    mag = cfg.get('magnet') or {}
    v = mag.get('shrinkage_pct')
    if v not in (None, ''):
        try:
            return min(5.0, max(0.0, float(v)))
        except Exception:
            pass
    t = cfg.get('base_filament_type') or ''
    return SHRINK_PCT.get(t, 0.4)


def _magnet_factor(cfg):
    s = _magnet_shrink_pct(cfg) / 100.0
    return 1.0 / (1.0 - s) if s < 0.5 else 1.0


def _magnet_effective_depths(cfg):
    """Model-space pocket depths (after magnet thickness + clearance + shrink compensation)."""
    mag = cfg.get('magnet') or {}
    count = max(1, min(12, int(mag.get('count', 1) or 1)))
    items = mag.get('items') or []
    factor = _magnet_factor(cfg)
    th_global = mag.get('thickness_mm')
    dc_global = mag.get('depth_clearance_mm', 0.2)
    legacy = mag.get('depth_mm', 1.2)
    out = []
    for i in range(count):
        it = items[i] if i < len(items) and isinstance(items[i], dict) else {}
        th = it.get('thickness_mm', th_global)
        if th not in (None, ''):
            dc = it.get('depth_clearance_mm', dc_global)
            try:
                base = float(th)
                dcl = float(dc) if dc not in (None, '') else 0.2
            except Exception:
                base, dcl = 1.0, 0.2
            out.append((base + dcl) * factor)
        else:
            dv = it.get('depth_mm', legacy)
            try:
                dv = float(dv)
            except Exception:
                dv = 1.2
            out.append(dv * factor)
    return out


def _max_magnet_depth(cfg):
    if not (cfg.get('magnet') or {}).get('enabled', True):
        return 0.0
    return max(_magnet_effective_depths(cfg))


def _pause_plans(cfg, depths):
    """Group pocket depths into pause layers. top_z is the closure layer's top;
    the pause happens at the start of that layer (= after the last layer before closure)."""
    if not depths:
        return []
    lh = _layer_height_mm(cfg)
    h1 = _first_layer_height_mm(cfg, lh)
    groups = {}
    for D in depths:
        start, top = 0.0, h1
        guard = 0
        while top <= D + 1e-9 and guard < 100000:
            start = top
            top = top + lh
            guard += 1
        key = round(top, 3)
        if key not in groups:
            groups[key] = {'top_z': key, 'pause_z': round(start, 3), 'depths': []}
        groups[key]['depths'].append(round(D, 3))
    return [groups[k] for k in sorted(groups)]


def _on_layer_boundary(cfg, z, tol=1e-4):
    if z <= tol:
        return True
    lh = _layer_height_mm(cfg)
    h1 = _first_layer_height_mm(cfg, lh)
    if z < h1 - tol:
        return False
    k = (z - h1) / lh
    return abs(k - round(k)) * lh <= tol * max(1.0, lh)


def _magnet_bottom_heights(cfg):
    mag = cfg.get('magnet') or {}
    count = max(1, min(12, int(mag.get('count', 1) or 1)))
    items = mag.get('items') or []
    gb = mag.get('bottom_mm', 0.0)
    out = []
    for i in range(count):
        it = items[i] if i < len(items) and isinstance(items[i], dict) else {}
        v = it.get('bottom_mm', gb)
        try:
            b = float(v) if v not in (None, '') else 0.0
        except Exception:
            b = 0.0
        out.append(max(0.0, b))
    return out


def _magnet_heights(cfg):
    """Return per-pocket bottom, top, effective height and required model height."""
    mag = cfg.get('magnet') or {}
    count = max(1, min(12, int(mag.get('count', 1) or 1)))
    items = mag.get('items') or []
    reqs = _magnet_effective_depths(cfg)[:count]
    bottoms = _magnet_bottom_heights(cfg)[:count]
    top_global = mag.get('top_mm')
    align = bool(mag.get('align_layers', True))
    lh = _layer_height_mm(cfg)
    tops = []
    for i in range(count):
        it = items[i] if i < len(items) and isinstance(items[i], dict) else {}
        b = bottoms[i]
        req = reqs[i] if i < len(reqs) else 1.2
        if align:
            try:
                req_round = max(lh, math.ceil(req / lh - 1e-9) * lh)
            except Exception:
                req_round = req
        else:
            req_round = req
        v = it.get('top_mm', top_global)
        top = None
        if v not in (None, ''):
            try:
                top = float(v)
            except Exception:
                top = None
        if top is None:
            top = b + req_round
        tops.append(max(0.0, top))
    heights = [max(0.0, tops[i] - bottoms[i]) for i in range(count)]
    return {'bottoms': bottoms, 'tops': tops, 'heights': heights, 'required': reqs}


def _machine_pause_gcode(lib, printer):
    if lib is not None and printer:
        try:
            m = lib.resolve('machine', printer)
            for k in ('machine_pause_gcode', 'pause_print_gcode'):
                if m.get(k):
                    return str(m[k])
        except Exception:
            pass
    return 'M400 U1'


def _xml_attr(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
            .replace('"', '&quot;'))


def _patch_layer_settings(mf, lh, h1):
    """Rewrite project_settings.config inside the 3MF with the chosen layer heights."""
    with zipfile.ZipFile(mf, 'r') as z:
        items = {n: z.read(n) for n in z.namelist()}
    key = 'Metadata/project_settings.config'
    if key in items:
        try:
            ps = json.loads(items[key].decode('utf-8'))
            # bambu3mf/Bambu Studio store these flat config values as strings
            ps['layer_height'] = str(lh)
            ps['initial_layer_print_height'] = str(h1)
            ps['adaptive_layer_height'] = '0'
            for k in ('min_layer_height', 'max_layer_height'):
                if k in ps and isinstance(ps[k], list) and ps[k]:
                    try:
                        vals = [float(x) for x in ps[k]]
                    except Exception:
                        continue
                    if k == 'min_layer_height' and lh < min(vals):
                        ps[k] = [str(lh)] * len(vals)
                    if k == 'max_layer_height' and lh > max(vals):
                        ps[k] = [str(lh)] * len(vals)
            # Bambu Studio re-applies the system preset named by print_settings_id, then
            # overlays the process keys listed in different_settings_to_system[0].
            # Without these entries the embedded layer_height is ignored on project load.
            diff = ps.get('different_settings_to_system')
            if not isinstance(diff, list) or len(diff) < 3:
                diff = ['', '', '']
            diff = list(diff)
            changed = ['layer_height', 'initial_layer_print_height', 'adaptive_layer_height',
                       'min_layer_height', 'max_layer_height']
            existing = [x for x in str(diff[0] or '').split(';') if x]
            for k in changed:
                if k not in existing:
                    existing.append(k)
            diff[0] = ';'.join(existing)
            ps['different_settings_to_system'] = diff
            items[key] = json.dumps(ps, ensure_ascii=False).encode('utf-8')
        except Exception:
            pass
    with zipfile.ZipFile(mf, 'w', zipfile.ZIP_DEFLATED) as z:
        for n, d in items.items():
            z.writestr(n, d)


def _pause_xml(pause_tops, gcode, mode):
    rows = ''.join('<layer top_z="%.3f" type="1" extruder="1" color="" extra="" gcode="%s"/>'
                   % (z, _xml_attr(gcode)) for z in pause_tops)
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<custom_gcodes_per_layer>\n<plate>\n<plate_info id="1"/>\n'
            + rows +
            '\n<mode value="%s"/>\n</plate>\n</custom_gcodes_per_layer>\n' % _xml_attr(mode))


def _build_solid_with_cavities(mask, base_mm, pocket_mask, bottom_arr, top_arr, cell):
    """Watertight 2.5D solid whose pocket cells have an internal void [bottom, top]."""
    H, W = mask.shape

    def intervals(i, j):
        if i < 0 or i >= H or j < 0 or j >= W or not mask[i, j]:
            return []
        if pocket_mask is not None and pocket_mask[i, j]:
            b = float(np.clip(bottom_arr[i, j], 0.0, base_mm))
            t = float(np.clip(top_arr[i, j], 0.0, base_mm))
            if t <= b + 1e-5:
                return [(0.0, base_mm)]
            iv = []
            if b > 1e-5:
                iv.append((0.0, b))
            if base_mm - t > 1e-5:
                iv.append((t, base_mm))
            return iv
        return [(0.0, base_mm)]

    quads = []
    for i, j in zip(*np.nonzero(mask)):
        X0 = j * cell; X1 = X0 + cell
        Y0 = (H - i - 1) * cell; Y1 = Y0 + cell
        own = intervals(i, j)
        for (z0, z1) in own:
            quads.append([(X0, Y0, z1), (X1, Y0, z1), (X1, Y1, z1), (X0, Y1, z1)])
            quads.append([(X0, Y0, z0), (X0, Y1, z0), (X1, Y1, z0), (X1, Y0, z0)])
        for ni, nj, side in ((i, j + 1, '+x'), (i, j - 1, '-x'), (i + 1, j, '-y'), (i - 1, j, '+y')):
            nb = intervals(ni, nj)
            for (a, b) in own:
                rem = [(a, b)]
                for (u, v) in nb:
                    nxt = []
                    for (s, e) in rem:
                        if v <= s + 1e-6 or u >= e - 1e-6:
                            nxt.append((s, e))
                        else:
                            if u > s + 1e-6:
                                nxt.append((s, min(u, e)))
                            if v < e - 1e-6:
                                nxt.append((max(v, s), e))
                    rem = nxt
                    if not rem:
                        break
                for (z0, z1) in rem:
                    if z1 - z0 <= 1e-5:
                        continue
                    if side == '-x':
                        q = [(X0, Y0, z0), (X0, Y0, z1), (X0, Y1, z1), (X0, Y1, z0)]
                    elif side == '+x':
                        q = [(X1, Y0, z0), (X1, Y1, z0), (X1, Y1, z1), (X1, Y0, z1)]
                    elif side == '-y':
                        q = [(X0, Y0, z0), (X1, Y0, z0), (X1, Y0, z1), (X0, Y0, z1)]
                    else:
                        q = [(X0, Y1, z0), (X0, Y1, z1), (X1, Y1, z1), (X1, Y1, z0)]
                    quads.append(q)
    if not quads:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.int32)
    tris = M.quads_to_tris(np.asarray(quads, np.float32))
    flat = tris.reshape(-1, 3)
    key = np.round(flat, 4)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    tris_idx = inv.reshape(-1, 3).astype(np.int32)
    verts = uniq.astype(np.float32)
    v0 = verts[tris_idx[:, 0]].astype(np.float64)
    v1 = verts[tris_idx[:, 1]].astype(np.float64)
    v2 = verts[tris_idx[:, 2]].astype(np.float64)
    vol = np.einsum('ij,ij->i', v0, np.cross(v1, v2)).sum() / 6.0
    if vol < 0:
        tris_idx = tris_idx[:, [0, 2, 1]]
    return verts, tris_idx


def _magnet_masks(Hc, Wc, cell, cfg, warnings):
    mag = cfg.get('magnet', {}) or {}
    empty = np.zeros((Hc, Wc), bool)
    z0 = np.zeros((Hc, Wc), np.float32)
    if not mag.get('enabled', True):
        return empty, z0, z0.copy(), [], []
    clearance = float(mag.get('clearance_mm', 0.2))
    factor = _magnet_factor(cfg)
    heights = _magnet_heights(cfg)
    bottoms = heights['bottoms']; tops = heights['tops']; reqs = heights['required']
    base_mm = float(cfg.get('base_mm', 2.0) or 2.0)
    pocket_mask = np.zeros((Hc, Wc), bool)
    cav_bottom = np.zeros((Hc, Wc), np.float32)
    cav_top = np.zeros((Hc, Wc), np.float32)
    shape = mag.get('shape', 'circle')
    count = max(1, min(12, int(mag.get('count', 1) or 1)))
    items = mag.get('items') or []
    positions_cfg = mag.get('positions') or []
    plate_w = Wc * cell
    plate_h = Hc * cell
    cx0, cy0 = plate_w / 2.0, plate_h / 2.0
    # auto layout for `count`, then explicit positions override the first entries
    if count <= 1:
        auto_pts = [(cx0, cy0)]
    else:
        cols = int(math.ceil(math.sqrt(count)))
        rows = int(math.ceil(count / cols))
        sp_x = plate_w * 0.55 / max(1, cols - 1) if cols > 1 else 0
        sp_y = plate_h * 0.55 / max(1, rows - 1) if rows > 1 else 0
        auto_pts = []
        for i in range(count):
            c = i % cols
            rr = i // cols
            auto_pts.append((cx0 + (c - (cols - 1) / 2.0) * sp_x,
                             cy0 + (rr - (rows - 1) / 2.0) * sp_y))
    pts = list(auto_pts)
    for i, p in enumerate(positions_cfg[:count]):
        if isinstance(p, str):
            a, b = p.split(',')
            rel = (float(a), float(b))
        elif isinstance(p, dict):
            rel = (float(p.get('x', 0)), float(p.get('y', 0)))
        else:
            rel = (float(p[0]), float(p[1]))
        pts[i] = (rel[0] + cx0, rel[1] + cy0)
    masks = []

    def _f(it, key, default):
        if not isinstance(it, dict):
            return default
        v = it.get(key)
        if v is None or v == '':
            return default
        try:
            return float(v)
        except Exception:
            return default

    for idx, (px, py) in enumerate(pts):
        it = items[idx] if idx < len(items) and isinstance(items[idx], dict) else {}
        shp = it.get('shape') or shape
        clr = _f(it, 'clearance_mm', clearance)
        if shp == 'circle':
            d = _f(it, 'd_mm', float(mag.get('d_mm', 20.0)))
            m = mask_circle(Hc, Wc, cell, px, py, (d / 2.0 + clr) * factor)
        elif shp == 'rect':
            ww = _f(it, 'w_mm', float(mag.get('w_mm', 20.0)))
            hh = _f(it, 'h_mm', float(mag.get('h_mm', 10.0)))
            hw = (ww / 2.0 + clr) * factor
            hh2 = (hh / 2.0 + clr) * factor
            m = mask_rounded_rect(Hc, Wc, cell, px - hw, py - hh2, px + hw, py + hh2, 0.0)
        else:
            ww = _f(it, 'w_mm', float(mag.get('w_mm', 20.0)))
            hh = _f(it, 'h_mm', float(mag.get('h_mm', 10.0)))
            rr = _f(it, 'radius_mm', float(mag.get('radius_mm', 2.0)))
            hw = (ww / 2.0 + clr) * factor
            hh2 = (hh / 2.0 + clr) * factor
            m = mask_rounded_rect(Hc, Wc, cell, px - hw, py - hh2, px + hw, py + hh2, rr * factor)
        masks.append(m)
        b_i = max(0.0, min(float(bottoms[idx]), base_mm))
        t_i = max(0.0, min(float(tops[idx]), base_mm))
        req_i = float(reqs[idx]) if idx < len(reqs) else 0.0
        if t_i <= b_i + 1e-4:
            warnings.append('磁铁槽 #%d：槽顶高度必须大于槽底高度（已忽略该槽）' % (idx + 1))
            continue
        if t_i - b_i + 1e-6 < req_i * 0.995:
            warnings.append('磁铁槽 #%d 高度不足：%.2f < 磁铁厚度+余量（含冷缩补偿）%.2f mm，磁铁可能放不下/继续打印有撞喷头风险' % (idx + 1, t_i - b_i, req_i))
        if t_i >= base_mm - 1e-6:
            warnings.append('磁铁槽 #%d 槽顶已达到/超过底板顶面（变成开放槽，打印完无法封口）' % (idx + 1))
        elif base_mm - t_i < 0.6 - 1e-4:
            warnings.append('磁铁槽 #%d 顶部剩余壁厚 %.2f mm < 0.6mm，建议加大 base_mm 或降低槽顶/磁铁厚度' % (idx + 1, base_mm - t_i))
        if not _on_layer_boundary(cfg, b_i):
            warnings.append('磁铁槽 #%d 槽底 %.2fmm 不在当前层高边界上，建议调整槽底/槽顶到层高整数倍' % (idx + 1, b_i))
        if not _on_layer_boundary(cfg, t_i):
            warnings.append('磁铁槽 #%d 槽顶 %.2fmm 不在当前层高边界上，暂停层可能错位，建议调整到层高整数倍' % (idx + 1, t_i))
        pocket_mask |= m
        cav_bottom[m] = b_i
        cav_top[m] = t_i
    return pocket_mask, cav_bottom, cav_top, masks, pts


def _layout_for_export(labels: np.ndarray, cfg: dict, palette_hex: list, warnings: list):
    """Build canvas labels, mask, cavity arrays and cell.  Returns dict."""
    form = cfg.get('form', 'keychain')
    cell = auto_cell(cfg)
    labels = labels.astype(np.int16)
    H_i, W_i = labels.shape
    base_mm = float(cfg.get('base_mm', 2.0))
    label_canvas = None
    extras = {'pad': 0, 'tab_mask': np.zeros((1, 1), bool), 'hole_mask': np.zeros((1, 1), bool),
              'magnet_masks': [], 'magnet_centers': [], 'tab_anchor': None,
              'pocket_mask': None, 'cav_bottom': None, 'cav_top': None}

    if form == 'magnet':
        margin = float(cfg.get('margin_mm', 2.0))
        mp = int(math.ceil(margin / cell))
        Wc, Hc = W_i + 2 * mp, H_i + 2 * mp
        r = float(cfg.get('plate_radius_mm', 4.0))
        plate = mask_rounded_rect(Hc, Wc, cell, 0, 0, Wc * cell, Hc * cell, r)
        lc = np.full((Hc, Wc), -1, np.int16)
        lc[mp:mp + H_i, mp:mp + W_i] = labels
        lc[plate & (lc < 0)] = 0
        pm, cb, ct, mag_masks, mag_centers = _magnet_masks(Hc, Wc, cell, cfg, warnings)
        extras.update({'pad': mp, 'magnet_masks': mag_masks, 'magnet_centers': mag_centers,
                       'pocket_mask': pm, 'cav_bottom': cb, 'cav_top': ct})
        if mag_masks:
            # warn if any pocket is not fully inside the plate
            for m in mag_masks:
                if (m & ~plate).any():
                    warnings.append('磁铁槽超出底板范围，请减小磁铁尺寸/数量或加大底板')
        mask = plate
        labels_final = lc
    else:
        tab_cfg = dict(cfg.get('tab') or {})
        defs = {'keychain': dict(width_mm=14, depth_mm=8, radius_mm=3, overlap_mm=2, hole_d_mm=4.5),
                'pendant': dict(width_mm=9, depth_mm=6, radius_mm=2.5, overlap_mm=2, hole_d_mm=3.2)}.get(form, {})
        for k, v in defs.items():
            tab_cfg.setdefault(k, v)
        tab_enabled = bool(tab_cfg.get('enabled', True))
        pad = 0
        if tab_enabled:
            pad = int(math.ceil(float(tab_cfg.get('depth_mm', 8)) / cell)) + 2
        Wc, Hc = W_i + 2 * pad, H_i + 2 * pad
        lc = np.full((Hc, Wc), -1, np.int16)
        lc[pad:pad + H_i, pad:pad + W_i] = labels
        x0, x1 = pad * cell, (pad + W_i) * cell
        y0, y1 = pad * cell, (pad + H_i) * cell
        mask = lc >= 0
        tm = np.zeros((Hc, Wc), bool)
        hm = np.zeros((Hc, Wc), bool)
        hc = None
        if tab_enabled:
            tm, hm, hc = _build_tab_masks(Hc, Wc, cell, x0, x1, y0, y1, tab_cfg, warnings)
            extras.update({'tab_mask': tm, 'hole_mask': hm, 'tab_anchor': hc})
            # tab gets base color
            lc[tm & (lc < 0)] = 0
            mask = (mask | tm) & ~hm
            lc[hm] = -1
        if (cfg.get('magnet') or {}).get('enabled'):
            pm, cb, ct, mag_masks, mag_centers = _magnet_masks(Hc, Wc, cell, cfg, warnings)
            for m in mag_masks:
                if (m & ~(lc >= 0)).any():
                    warnings.append('磁铁槽超出主体范围，请调整磁铁尺寸/位置')
            extras.update({'magnet_masks': mag_masks, 'magnet_centers': mag_centers,
                           'pocket_mask': pm, 'cav_bottom': cb, 'cav_top': ct})
        labels_final = lc
        mask = labels_final >= 0
        extras['pad'] = pad

    # any mask cell without a label -> base
    labels_final[mask & (labels_final < 0)] = 0
    pad = extras['pad']
    out = {'cell': cell, 'Wc': Wc, 'Hc': Hc, 'labels': labels_final,
           'mask': mask, 'base_mm': base_mm, 'form': form,
           'img_bbox_mm': [pad * cell, (pad + W_i) * cell, pad * cell, (pad + H_i) * cell],
           'canvas_mm': [Wc * cell, Hc * cell]}
    out.update(extras)
    return out


def compute_overlay(labels: np.ndarray, cfg: dict):
    """Layout/mask preview data for the web UI (tab, hole, magnet pockets)."""
    warnings: list = []
    layout = _layout_for_export(labels, cfg, [], warnings)
    Hc, Wc = layout['labels'].shape
    def m_b64(m):
        if m is None or m.shape != (Hc, Wc):
            m = np.zeros((Hc, Wc), bool)
        return base64.b64encode((m.astype(np.uint8) * 255).tobytes()).decode('ascii')
    mags = layout.get('magnet_masks') or []
    mag_union = np.zeros((Hc, Wc), bool)
    for m in mags:
        mag_union |= m
    mag_cfg = cfg.get('magnet') or {}
    lh = _layer_height_mm(cfg)
    h1 = _first_layer_height_mm(cfg, lh)
    depths = []
    bottoms = []
    tops = []
    pause_plans = []
    if mag_cfg.get('enabled') and mags:
        hh = _magnet_heights(cfg)
        n = len(mags)
        depths = hh['heights'][:n]
        bottoms = hh['bottoms'][:n]
        tops = hh['tops'][:n]
        pause_plans = _pause_plans(cfg, tops)
    pause_tops = [p['top_z'] for p in pause_plans]
    return {
        'cell': layout['cell'], 'W': Wc, 'H': Hc, 'pad': layout['pad'],
        'labels_b64': b64_encode(layout['labels'].astype(np.int16)),
        'tab_mask_b64': m_b64(layout.get('tab_mask')),
        'hole_mask_b64': m_b64(layout.get('hole_mask')),
        'magnet_mask_b64': m_b64(mag_union),
        'image_bbox_mm': layout['img_bbox_mm'],
        'canvas_mm': layout['canvas_mm'],
        'tab_anchor_mm': list(layout['tab_anchor']) if layout.get('tab_anchor') else None,
        'magnet_centers_mm': [list(p) for p in layout.get('magnet_centers', [])],
        'layer_height_mm': lh,
        'first_layer_height_mm': h1,
        'shrink_pct': _magnet_shrink_pct(cfg),
        'magnet_depths_mm': depths,
        'magnet_heights_mm': depths,
        'magnet_bottoms_mm': bottoms,
        'magnet_tops_mm': tops,
        'pause_tops_mm': pause_tops,
        'pause_plans': pause_plans,
        'warnings': warnings,
    }


def export_item(labels: np.ndarray, cfg: dict, palette_hex: list, name: str = 'meme',
                filament_types=None, disabled_indices=None, transparent_base=False):
    """Build all deliverables. Returns dict(filename -> bytes), warnings list."""
    warnings: list = []
    palette_hex = list(palette_hex)
    k = len(palette_hex)
    if filament_types is None:
        filament_types = ['PLA Basic'] * k
    filament_types = list(filament_types) + ['PLA Basic'] * max(0, k - len(filament_types))
    disabled = sorted({int(i) for i in (disabled_indices or []) if 0 <= int(i) < k})
    if disabled:
        active = [i for i in range(k) if i not in disabled]
        if not active:
            raise ValueError('所有颜色槽都被禁用，至少保留一个颜色')
        new_labels = labels.copy()
        for di in disabled:
            c0 = parse_hex(palette_hex[di])
            best, bd = active[0], 1e18
            for ai in active:
                ca = parse_hex(palette_hex[ai])
                d = sum((c0[j] - ca[j]) ** 2 for j in range(3))
                if d < bd:
                    bd, best = d, ai
            new_labels[labels == di] = best
            warnings.append('颜色槽 %d (%s) 为空，已重映射到颜色槽 %d (%s)' % (
                di + 1, palette_hex[di], best + 1, palette_hex[best]))
        labels = new_labels
        palette_hex = [palette_hex[i] for i in active]
        filament_types = [filament_types[i] for i in active]
        k = len(palette_hex)

    geo_mode = cfg.get('geometry', 'stepped')
    color_delta = float(cfg.get('color_delta_mm', 0.6))

    profiles = find_profiles_dir()
    lib = _preset_library()
    printer = (cfg.get('printer') or '').strip()
    if printer and (lib is None or printer not in lib._paths.get('machine', {})):
        warnings.append('未找到打印机预设 %r，改按默认热床参数' % printer)
        printer = ''
    bed = _printer_bed(lib, printer, default=float(cfg.get('bed_mm', 256.0)))

    layout = _layout_for_export(labels, cfg, palette_hex, warnings)
    cell = layout['cell']; Wc = layout['Wc']; Hc = layout['Hc']
    if Wc * Hc > MAX_EXPORT_CELLS:
        raise ValueError('网格过大（含挂耳/边距后 %d×%d=%d 格，上限 %d）。请降低平滑细化或细节增强倍率，或增大 cell_mm' % (
            Wc, Hc, Wc * Hc, MAX_EXPORT_CELLS))
    labels_final = layout['labels']; mask = layout['mask']
    base_mm = layout['base_mm']

    footprint_w = Wc * cell + 10.0
    footprint_h = Hc * cell + 10.0
    if footprint_w > bed or footprint_h > bed:
        raise ValueError(f'模型尺寸 {Wc*cell:.1f}×{Hc*cell:.1f}mm 超出热床 {bed:.0f}mm（含边距）')

    pm = layout.get('pocket_mask')
    if pm is not None and pm.any():
        base_verts, base_tris = _build_solid_with_cavities(
            mask, base_mm, pm, layout.get('cav_bottom'), layout.get('cav_top'), cell)
    else:
        base_verts, base_tris = M.build_mesh(mask, base_mm, np.zeros(mask.shape, np.float32), cell)
    if base_tris.shape[0] == 0:
        raise ValueError('没有可打印的区域（标签为空）')

    shift = 1 if transparent_base else 0
    parts = []  # (name, verts, tris, extruder)
    parts.append(('base', base_verts, base_tris, 1))
    color_indices = range(k) if geo_mode == 'smooth' else range(1, k)
    for ci in color_indices:
        m = (labels_final == ci) & mask
        if not m.any():
            continue
        v, t = M.build_mesh(m, base_mm + color_delta, base_mm - 0.2, cell)
        if t.shape[0]:
            parts.append(('color%d_%s' % (ci + 1, palette_hex[ci].lstrip('#')), v, t, ci + 1 + shift))

    files = {}
    pause_tops = []
    pause_plans = []
    with tempfile.TemporaryDirectory(prefix='meme3d_') as td:
        td = Path(td)
        part_paths = []
        for nm, v, t, ex in parts:
            p = td / (nm + '.stl')
            M.write_stl(str(p), v, t)
            part_paths.append((str(p), ex))
        # mono STL
        mono_p = td / (name + '_mono.stl')
        M.write_stl(str(mono_p), base_verts, base_tris)
        files[name + '_mono.stl'] = mono_p.read_bytes()

        # 3MF with Bambu metadata (filaments + per-part extruder + printer preset)
        try:
            from bambu3mf import BambuProject
            filaments_meta = []
            if transparent_base:
                sid = _resolve_filament_preset(lib, printer, 'PLA Translucent') or \
                      _resolve_filament_preset(lib, printer, 'PLA Basic')
                filaments_meta.append({'colour': cfg.get('transparent_colour') or '#F2F2F2',
                                       'type': 'PLA', 'settings_id': sid})
            for i, h in enumerate(palette_hex):
                tname = filament_types[i] if i < len(filament_types) else 'PLA Basic'
                sid = _resolve_filament_preset(lib, printer, tname)
                if printer and not sid:
                    warnings.append('耗材类型 %s 在 %s 下未找到预设，将使用默认耗材预设' % (tname, printer))
                filaments_meta.append({'colour': h, 'type': tname.split(' ')[0], 'settings_id': sid})
            kwargs = dict(filaments=filaments_meta, bed_size=(bed, bed),
                          description='meme3d studio %s' % geo_mode)
            if printer:
                kwargs['printer_settings_id'] = printer
                if profiles:
                    kwargs['profiles_dir'] = profiles
            proj = BambuProject(**kwargs)
            plate = proj.add_plate(name=name)
            plate.add_stl_group(part_paths, position=(5.0, 5.0))
            mf = td / (name + '.3mf')
            proj.save(str(mf))
            # patch chosen layer heights into the embedded project settings
            try:
                _patch_layer_settings(mf, _layer_height_mm(cfg), _first_layer_height_mm(cfg))
            except Exception as e:
                warnings.append('写入层高设置失败: %r' % (e,))
            # optional print pauses for magnet pockets (Bambu/Orca metadata)
            try:
                mag_cfg = cfg.get('magnet') or {}
                if (mag_cfg.get('enabled') and layout.get('magnet_masks')
                        and bool(cfg.get('insert_pauses', True))):
                    tops = _magnet_heights(cfg)['tops'][:len(layout['magnet_masks'])]
                    pause_plans = _pause_plans(cfg, tops)
                    pause_tops = [p['top_z'] for p in pause_plans]
                    if pause_tops:
                        pause_gcode = _machine_pause_gcode(lib, printer)
                        mode = 'SingleExtruder' if len(filaments_meta) <= 1 else 'MultiAsSingle'
                        xml = _pause_xml(pause_tops, pause_gcode, mode)
                        with zipfile.ZipFile(mf, 'a', zipfile.ZIP_DEFLATED) as z:
                            z.writestr('Metadata/custom_gcode_per_layer.xml', xml)
            except Exception as e:
                warnings.append('写入暂停标记失败: %r' % (e,))
            files[name + '.3mf'] = mf.read_bytes()
        except Exception as e:
            warnings.append('3MF/Bambu 元数据生成失败，退回通用 3MF: %r' % (e,))
            objs = [(nm, v, t) for nm, v, t, ex in parts]
            mf = td / (name + '.3mf')
            M.write_3mf(str(mf), objs)
            files[name + '.3mf'] = mf.read_bytes()

    # pattern PNG with coordinates
    files[name + '_pattern.png'] = pattern_png(labels_final, palette_hex, mask)
    # preview (simple color map) same as pattern is enough; keep preview separate optional
    # project JSON
    cfg2 = dict(cfg)
    proj_info = {
        'name': name, 'geometry': geo_mode, 'cell_mm': cell,
        'grid': {'W': Wc, 'H': Hc},
        'palette': palette_hex, 'labels_b64': b64_encode(labels_final.astype(np.int16)),
        'filament_types': list(filament_types), 'transparent_base': bool(transparent_base),
        'pause_tops_mm': pause_tops,
        'pause_plans': pause_plans,
        'layer_height_mm': _layer_height_mm(cfg),
        'first_layer_height_mm': _first_layer_height_mm(cfg),
        'config': cfg2, 'warnings': warnings,
    }
    files[name + '.json'] = json.dumps(proj_info, ensure_ascii=False, indent=1).encode('utf-8')
    return files, warnings


# ---------------------------------------------------------------------------
# pattern PNG
# ---------------------------------------------------------------------------

def pattern_png(labels: np.ndarray, palette_hex: list, mask: np.ndarray) -> bytes:
    H, W = labels.shape
    max_side = 1500
    label_band = 26
    cell_px = max(3, min(14, max(1, (max_side - 110) // max(W, H))))
    img_w = W * cell_px
    img_h = H * cell_px
    legend_w = 210
    margin_l = 34
    margin_t = 30
    out = Image.new('RGB', (margin_l + img_w + legend_w, margin_t + img_h + 10), (255, 255, 255))
    d = ImageDraw.Draw(out)
    # cells
    for y in range(H):
        for x in range(W):
            lb = int(labels[y, x])
            if lb < 0:
                col = (245, 245, 245) if not mask[y, x] else (255, 255, 255)
            else:
                col = parse_hex(palette_hex[min(lb, len(palette_hex) - 1)])
            x0 = margin_l + x * cell_px
            y0 = margin_t + y * cell_px
            d.rectangle([x0, y0, x0 + cell_px - 1, y0 + cell_px - 1], fill=col)
    # grid lines
    if cell_px >= 5:
        line_col = (180, 180, 180)
        for x in range(W + 1):
            xx = margin_l + x * cell_px
            d.line([xx, margin_t, xx, margin_t + img_h], fill=line_col)
        for y in range(H + 1):
            yy = margin_t + y * cell_px
            d.line([margin_l, yy, margin_l + img_w, yy], fill=line_col)
    else:
        for x in range(0, W + 1, 5):
            xx = margin_l + x * cell_px
            d.line([xx, margin_t, xx, margin_t + img_h], fill=(200, 200, 200))
        for y in range(0, H + 1, 5):
            yy = margin_t + y * cell_px
            d.line([margin_l, yy, margin_l + img_w, yy], fill=(200, 200, 200))
    # coordinates every 5 (or every cell when small)
    step = 1 if max(W, H) <= 40 else 5
    for x in range(0, W, step):
        d.text((margin_l + x * cell_px + 1, 8), str(x + 1), fill=(40, 40, 40))
    for y in range(0, H, step):
        d.text((6, margin_t + y * cell_px + 1), str(y + 1), fill=(40, 40, 40))
    # legend
    lx = margin_l + img_w + 12
    d.text((lx, 8), 'Palette (index: filament slot)', fill=(20, 20, 20))
    yy = 30
    counts = []
    for i, hx in enumerate(palette_hex):
        cnt = int((labels == i).sum())
        counts.append(cnt)
        d.rectangle([lx, yy, lx + 22, yy + 20], fill=parse_hex(hx), outline=(0, 0, 0))
        d.text((lx + 30, yy + 4), '%d  %s  %d cells' % (i + 1, hx.upper(), cnt), fill=(20, 20, 20))
        yy += 26
    d.text((lx, yy + 8), 'grid: %d x %d cells' % (W, H), fill=(60, 60, 60))
    buf = __import__('io').BytesIO()
    out.save(buf, format='PNG')
    return buf.getvalue()
