#!/usr/bin/env python3
"""meme3d: turn 2D meme images into printable STL / multicolor 3MF.

Forms:
  magnet   : rounded 70mm plate, 4-color layered relief on top, magnet recess on back
  keychain : silhouette cut-out with keyring tab + 4.5mm hole, 4-color relief
  pendant  : smaller silhouette with hanging tab + 3.2mm hole, 4-color relief

Color: STL cannot store per-pixel color. Multi-color output is a 3MF with one
separate object per color (base + raised color regions). Assign one filament per
object in OrcaSlicer/Bambu Studio. A single-color STL is also emitted.
"""
import argparse
import csv
import json
import math
import os
import sys
import zipfile
from collections import deque
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

# ----------------------------------------------------------------------------
# image preprocessing
# ----------------------------------------------------------------------------

def load_rgba(path):
    return Image.open(path).convert("RGBA")


def flood_bg(img_rgba, tol=22):
    """Remove background connected to the border (near-white). Returns RGBA uint8 array."""
    rgb = np.array(img_rgba.convert("RGB"), dtype=np.int16)
    h, w, _ = rgb.shape
    corners = np.concatenate([
        rgb[:6, :6].reshape(-1, 3), rgb[:6, -6:].reshape(-1, 3),
        rgb[-6:, :6].reshape(-1, 3), rgb[-6:, -6:].reshape(-1, 3)])
    bg = np.median(corners, axis=0)
    near = (np.abs(rgb - bg).sum(axis=2) < tol * 3)
    bgmask = np.zeros((h, w), bool)
    dq = deque()
    for x in range(w):
        for y in (0, h - 1):
            if near[y, x] and not bgmask[y, x]:
                bgmask[y, x] = True; dq.append((y, x))
    for y in range(h):
        for x in (0, w - 1):
            if near[y, x] and not bgmask[y, x]:
                bgmask[y, x] = True; dq.append((y, x))
    while dq:
        y, x = dq.popleft()
        for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            ny, nx = y + dy, x + dx
            if 0 <= ny < h and 0 <= nx < w and not bgmask[ny, nx] and near[ny, nx]:
                bgmask[ny, nx] = True; dq.append((ny, nx))
    alpha = np.where(bgmask, 0, 255).astype(np.uint8)
    a0 = np.array(img_rgba.convert("RGBA"))[:, :, 3]
    alpha = np.minimum(alpha, a0)
    out = np.dstack([rgb.astype(np.uint8), alpha])
    return out


def resample(arr, size_wh):
    """Resize RGBA float/uint8 array with high quality."""
    im = Image.fromarray(arr, "RGBA")
    return np.array(im.resize(size_wh, Image.LANCZOS))


# ----------------------------------------------------------------------------
# k-means palette + per-cell labels
# ----------------------------------------------------------------------------

def kmeans(pixels, k, iters=20, seed=7):
    p = pixels.astype(np.float32)
    n = p.shape[0]
    if n == 0:
        return np.zeros((k, 3), np.float32), np.zeros(0, np.int32)
    k = max(1, min(k, n))
    rng = np.random.default_rng(seed)
    # k-means++ style seeding
    centers = [p[rng.integers(n)]]
    for _ in range(1, k):
        d = np.min(((p[:, None, :] - np.array(centers)[None, :, :]) ** 2).sum(-1), axis=1)
        probs = d / max(d.sum(), 1e-9)
        centers.append(p[rng.choice(n, p=probs)])
    centers = np.array(centers, np.float32)
    for _ in range(iters):
        d = ((p[:, None, :] - centers[None, :, :]) ** 2).sum(-1)
        lab = d.argmin(1)
        for i in range(k):
            m = lab == i
            if m.any():
                centers[i] = p[m].mean(0)
    lab = ((p[:, None, :] - centers[None, :, :]) ** 2).sum(-1).argmin(1)
    return centers, lab


def quantize_labels(rgb_hi, alpha_hi, mask_cells, target_wh, k, uniform=False):
    """K-means on high-res pixels then area-downsample to cell labels.

    mask_cells: bool (H,W) cell mask; target_wh=(W,H).
    Returns palette (k,3) uint8 (sorted light->dark), labels (H,W) int16 (-1 empty),
    base_index, visible histogram.
    """
    W, H = target_wh
    rgb_hi = np.ascontiguousarray(rgb_hi)
    alpha_hi = np.ascontiguousarray(alpha_hi)
    vis = alpha_hi > 127
    if not vis.any():
        vis = np.ones_like(vis)
    pix = rgb_hi[vis][::max(1, int(vis.sum() / 40000))]
    centers, _ = kmeans(pix, k)
    # order palette light -> dark
    lum = (0.299 * centers[:, 0] + 0.587 * centers[:, 1] + 0.114 * centers[:, 2])
    order = np.argsort(-lum)
    centers = centers[order]
    kk = centers.shape[0]

    # per-class float masks at high res (use nearest center for high-res labels)
    d = ((rgb_hi[vis][:, None, :].astype(np.float32) - centers[None, :, :]) ** 2).sum(-1)
    hi_labels_vis = d.argmin(1)
    hi_labels = np.full(alpha_hi.shape, -1, np.int16)
    hi_labels[vis] = hi_labels_vis

    cls_prob = np.zeros((kk, H, W), np.float32)
    for i in range(kk):
        m = (hi_labels == i).astype(np.float32)
        im = Image.fromarray((m * 255).astype(np.uint8), "L").resize((W, H), Image.BOX)
        cls_prob[i] = np.asarray(im, np.float32) / 255.0
    labels = cls_prob.argmax(0).astype(np.int16)
    # area coverage ~ alpha downsample
    cov = np.asarray(Image.fromarray((alpha_hi).astype(np.uint8), "L").resize((W, H), Image.BOX), np.float32) / 255.0
    labels[(~mask_cells) | (cov < 0.35)] = -1
    base = 0  # lightest = base
    # small non-base islands -> base
    for i in range(1, kk):
        cnt = int((labels == i).sum())
        if cnt < 25:
            labels[labels == i] = base
    pal = np.clip(centers, 0, 255).astype(np.uint8)
    return pal, labels, base


# ----------------------------------------------------------------------------
# mask helpers (mm coordinate grids)
# ----------------------------------------------------------------------------

def rounded_rect_mask(W, H, cell, x0, y0, x1, y1, r):
    """Mask of cells whose centre lies inside rounded rect (mm coords)."""
    xs = (np.arange(W) + 0.5) * cell
    ys = (np.arange(H) + 0.5) * cell
    X, Y = np.meshgrid(xs, ys)
    inside = (X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)
    # corner rounding
    for cx, cy in ((x0 + r, y0 + r), (x0 + r, y1 - r), (x1 - r, y0 + r), (x1 - r, y1 - r)):
        inner = inside & (((X < cx) if cx < (x0 + x1) / 2 else (X > cx)) &
                          ((Y < cy) if cy < (y0 + y1) / 2 else (Y > cy)))
        d2 = (X - cx) ** 2 + (Y - cy) ** 2
        inside = np.where(inner, d2 <= r * r, inside)
    return inside


def circle_mask(W, H, cell, cx, cy, r):
    xs = (np.arange(W) + 0.5) * cell
    ys = (np.arange(H) + 0.5) * cell
    X, Y = np.meshgrid(xs, ys)
    return (X - cx) ** 2 + (Y - cy) ** 2 <= r * r


def largest_component(mask):
    H, W = mask.shape
    seen = np.zeros_like(mask, bool)
    best = []
    for y in range(H):
        for x in range(W):
            if mask[y, x] and not seen[y, x]:
                comp = []
                dq = deque([(y, x)]); seen[y, x] = True
                while dq:
                    cy, cx = dq.popleft(); comp.append((cy, cx))
                    for dy, dx in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                        ny, nx = cy + dy, cx + dx
                        if 0 <= ny < H and 0 <= nx < W and mask[ny, nx] and not seen[ny, nx]:
                            seen[ny, nx] = True; dq.append((ny, nx))
                if len(comp) > len(best):
                    best = comp
    out = np.zeros_like(mask, bool)
    if best:
        ys, xs = zip(*best)
        out[list(ys), list(xs)] = True
    return out


# ----------------------------------------------------------------------------
# meshing
# ----------------------------------------------------------------------------

def quads_to_tris(q):
    if q.shape[0] == 0:
        return np.zeros((0, 3, 3), np.float32)
    t1 = q[:, [0, 1, 2]]
    t2 = q[:, [0, 2, 3]]
    return np.concatenate([t1, t2], axis=0).astype(np.float32)


def build_mesh(mask, zt, zb, cell):
    """Return (verts float32 (V,3), tris int32 (T,3)) for a 2.5D solid.

    mask (H,W) bool; zt scalar or (H,W) top heights; zb scalar or (H,W) bottom.
    """
    H, W = mask.shape
    zt_arr = np.full((H, W), float(zt)) if np.isscalar(zt) else np.asarray(zt, np.float32)
    zb_arr = np.full((H, W), float(zb)) if np.isscalar(zb) else np.asarray(zb, np.float32)
    pieces = []

    # top faces (normal +Z): A bottom-left, B bottom-right, C top-right, D top-left
    ii, jj = np.nonzero(mask)
    if ii.size:
        X0 = jj * cell; X1 = X0 + cell
        Y0 = (H - ii - 1) * cell; Y1 = Y0 + cell
        z = zt_arr[ii, jj]
        q = np.stack([
            np.stack([X0, Y0, z], 1), np.stack([X1, Y0, z], 1),
            np.stack([X1, Y1, z], 1), np.stack([X0, Y1, z], 1)], axis=1)
        pieces.append(quads_to_tris(q))
        # bottom faces (reverse)
        z = zb_arr[ii, jj]
        q = np.stack([
            np.stack([X0, Y0, z], 1), np.stack([X0, Y1, z], 1),
            np.stack([X1, Y1, z], 1), np.stack([X1, Y0, z], 1)], axis=1)
        pieces.append(quads_to_tris(q))

    # outer walls -----------------------------------------------------------
    def wall(cells_mask, nx, ny, side):
        i2, j2 = np.nonzero(cells_mask)
        if i2.size == 0:
            return
        X0 = j2 * cell; X1 = X0 + cell
        Y0 = (H - i2 - 1) * cell; Y1 = Y0 + cell
        z0 = zb_arr[i2, j2]; z1 = zt_arr[i2, j2]
        if side == '-x':
            q = np.stack([np.stack([X0, Y0, z0], 1), np.stack([X0, Y0, z1], 1),
                          np.stack([X0, Y1, z1], 1), np.stack([X0, Y1, z0], 1)], axis=1)
        elif side == '+x':
            q = np.stack([np.stack([X1, Y0, z0], 1), np.stack([X1, Y1, z0], 1),
                          np.stack([X1, Y1, z1], 1), np.stack([X1, Y0, z1], 1)], axis=1)
        elif side == '-y':
            q = np.stack([np.stack([X0, Y0, z0], 1), np.stack([X1, Y0, z0], 1),
                          np.stack([X1, Y0, z1], 1), np.stack([X0, Y0, z1], 1)], axis=1)
        else:  # '+y'
            q = np.stack([np.stack([X0, Y1, z0], 1), np.stack([X0, Y1, z1], 1),
                          np.stack([X1, Y1, z1], 1), np.stack([X1, Y1, z0], 1)], axis=1)
        pieces.append(quads_to_tris(q))

    left_n = np.zeros_like(mask); left_n[:, 1:] = mask[:, :-1]
    right_n = np.zeros_like(mask); right_n[:, :-1] = mask[:, 1:]
    up_n = np.zeros_like(mask); up_n[1:, :] = mask[:-1, :]     # row i-1
    down_n = np.zeros_like(mask); down_n[:-1, :] = mask[1:, :]  # row i+1
    wall(mask & ~left_n, 0, 0, '-x')
    wall(mask & ~right_n, 0, 0, '+x')
    wall(mask & ~down_n, 0, 0, '-y')   # boundary at Y0: neighbor row i+1 empty
    wall(mask & ~up_n, 0, 0, '+y')     # boundary at Y1: neighbor row i-1 empty

    # internal steps on the bottom (zb differs between filled neighbours) -----
    # horizontal neighbours (edge at x = (j+1)*cell)
    both = mask[:, :-1] & mask[:, 1:]
    diff = both & (zb_arr[:, :-1] != zb_arr[:, 1:])
    ii, jj = np.nonzero(diff)
    if ii.size:
        x = (jj + 1) * cell
        Y0 = (H - ii - 1) * cell; Y1 = Y0 + cell
        za = zb_arr[ii, jj]; zc = zb_arr[ii, jj + 1]
        zmin = np.minimum(za, zc); zmax = np.maximum(za, zc)
        # if left (j) lower -> face +X, else face -X
        q = np.empty((ii.size, 4, 3), np.float32)
        fplus = za < zc
        q[fplus] = np.stack([
            np.stack([x[fplus], Y0[fplus], zmin[fplus]], 1), np.stack([x[fplus], Y1[fplus], zmin[fplus]], 1),
            np.stack([x[fplus], Y1[fplus], zmax[fplus]], 1), np.stack([x[fplus], Y0[fplus], zmax[fplus]], 1)], axis=1)
        fminus = ~fplus
        q[fminus] = np.stack([
            np.stack([x[fminus], Y0[fminus], zmin[fminus]], 1), np.stack([x[fminus], Y0[fminus], zmax[fminus]], 1),
            np.stack([x[fminus], Y1[fminus], zmax[fminus]], 1), np.stack([x[fminus], Y1[fminus], zmin[fminus]], 1)], axis=1)
        pieces.append(quads_to_tris(q))
    # vertical neighbours (edge at y = (H-i-1)*cell between row i and i+1)
    both = mask[:-1, :] & mask[1:, :]
    diff = both & (zb_arr[:-1, :] != zb_arr[1:, :])
    ii, jj = np.nonzero(diff)
    if ii.size:
        y = (H - ii - 1) * cell
        X0 = jj * cell; X1 = X0 + cell
        za = zb_arr[ii, jj]      # above
        zc = zb_arr[ii + 1, jj]  # below
        zmin = np.minimum(za, zc); zmax = np.maximum(za, zc)
        q = np.empty((ii.size, 4, 3), np.float32)
        # above deeper (za > zc): wall faces +Y (belongs to below cell)
        fplus = za > zc
        q[fplus] = np.stack([
            np.stack([X0[fplus], y[fplus], zmin[fplus]], 1), np.stack([X0[fplus], y[fplus], zmax[fplus]], 1),
            np.stack([X1[fplus], y[fplus], zmax[fplus]], 1), np.stack([X1[fplus], y[fplus], zmin[fplus]], 1)], axis=1)
        fminus = ~fplus
        q[fminus] = np.stack([
            np.stack([X0[fminus], y[fminus], zmin[fminus]], 1), np.stack([X1[fminus], y[fminus], zmin[fminus]], 1),
            np.stack([X1[fminus], y[fminus], zmax[fminus]], 1), np.stack([X0[fminus], y[fminus], zmax[fminus]], 1)], axis=1)
        pieces.append(quads_to_tris(q))

    if not pieces:
        return np.zeros((0, 3), np.float32), np.zeros((0, 3), np.int32)
    tris = np.concatenate(pieces, axis=0)

    # dedupe vertices
    flat = tris.reshape(-1, 3)
    key = np.round(flat, 4)
    uniq, inv = np.unique(key, axis=0, return_inverse=True)
    tris_idx = inv.reshape(-1, 3).astype(np.int32)
    verts = uniq.astype(np.float32)

    # make outward orientation consistent (positive signed volume)
    v0 = verts[tris_idx[:, 0]].astype(np.float64)
    v1 = verts[tris_idx[:, 1]].astype(np.float64)
    v2 = verts[tris_idx[:, 2]].astype(np.float64)
    vol = np.einsum('ij,ij->i', v0, np.cross(v1, v2)).sum() / 6.0
    if vol < 0:
        tris_idx = tris_idx[:, [0, 2, 1]]
    return verts, tris_idx


def mesh_volume(verts, tris):
    v0 = verts[tris[:, 0]].astype(np.float64)
    v1 = verts[tris[:, 1]].astype(np.float64)
    v2 = verts[tris[:, 2]].astype(np.float64)
    return float(np.einsum('ij,ij->i', v0, np.cross(v1, v2)).sum() / 6.0)


# ----------------------------------------------------------------------------
# writers
# ----------------------------------------------------------------------------

def write_stl(path, verts, tris):
    v = verts.astype(np.float32)
    t = tris.astype(np.int32)
    n = np.cross(v[t[:, 1]] - v[t[:, 0]], v[t[:, 2]] - v[t[:, 0]])
    ln = np.linalg.norm(n, axis=1, keepdims=True)
    ln[ln == 0] = 1
    n = n / ln
    with open(path, 'wb') as f:
        f.write(b'meme3d'.ljust(80, b' '))
        f.write(np.uint32(t.shape[0]).tobytes())
        rec = np.zeros(t.shape[0], dtype=[('n', '<f4', 3), ('v', '<f4', (3, 3)), ('a', '<u2')])
        rec['n'] = n
        rec['v'] = np.stack([v[t[:, 0]], v[t[:, 1]], v[t[:, 2]]], axis=1)
        rec['a'] = 0
        f.write(rec.tobytes())


def _xml_escape(s):
    return (s.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
             .replace('"', '&quot;'))


def write_3mf(path, objects):
    """objects: list of (name, verts, tris)."""
    cont = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>'
            '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Target="/3D/3dmodel.model" Id="rel0" '
            'Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>'
            '</Relationships>')
    parts = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<model unit="millimeter" xml:lang="en-US" '
             'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">',
             '<resources>']
    for oid, (name, v, t) in enumerate(objects, start=1):
        parts.append('<object id="%d" type="model" name="%s"><mesh><vertices>' % (oid, _xml_escape(name)))
        parts.extend('<vertex x="%.4f" y="%.4f" z="%.4f"/>' % (float(a), float(b), float(c))
                     for a, b, c in v)
        parts.append('</vertices><triangles>')
        parts.extend('<triangle v1="%d" v2="%d" v3="%d"/>' % (int(a), int(b), int(c))
                     for a, b, c in t)
        parts.append('</triangles></mesh></object>')
    parts.append('</resources><build>')
    parts.extend('<item objectid="%d"/>' % i for i in range(1, len(objects) + 1))
    parts.append('</build></model>')
    model = ''.join(parts)
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED) as z:
        z.writestr('[Content_Types].xml', cont)
        z.writestr('_rels/.rels', rels)
        z.writestr('3D/3dmodel.model', model)


# ----------------------------------------------------------------------------
# per-item generation
# ----------------------------------------------------------------------------

FORMS = {
    'magnet':   dict(img_w=70.0, cell=0.62, plate=True, rounded_r=4.0,
                     t_base=2.2, relief=0.6, pocket_r=10.0, pocket_depth=1.2),
    'keychain': dict(img_w=55.0, cell=0.55, plate=False, tab_halfw=7.0,
                     tab_ext=6.0, tab_overlap=2.0, tab_r=3.0, hole_r=2.25, hole_cy=3.0,
                     t_base=2.0, relief=0.6),
    'pendant':  dict(img_w=40.0, cell=0.50, plate=False, tab_halfw=4.5,
                     tab_ext=5.0, tab_overlap=2.0, tab_r=2.5, hole_r=1.6, hole_cy=2.2,
                     t_base=2.0, relief=0.6),
}


def hexcolor(rgb):
    return '%02X%02X%02X' % (int(rgb[0]), int(rgb[1]), int(rgb[2]))


def build_form(rgba_hi, form, outdir, stem, k=4, cell=None):
    cfg = FORMS[form]
    cell = cell or cfg['cell']
    h0, w0 = rgba_hi.shape[:2]
    img_w = cfg['img_w']
    Wi = max(8, int(round(img_w / cell)))
    Hi = max(8, int(round(img_w * h0 / w0 / cell)))
    rgb_hi = np.ascontiguousarray(rgba_hi[:, :, :3].astype(np.uint8))
    alpha_hi = np.ascontiguousarray(rgba_hi[:, :, 3].astype(np.uint8))

    if cfg['plate']:
        H = Hi; W = Wi
        plate = rounded_rect_mask(W, H, cell, 0, 0, W * cell, H * cell, cfg['rounded_r'])
        mask_cells = plate
        img_alpha_cells = np.ones((H, W), bool)
        tab_mask = None
        hole_mask = None
        sil_top = None
        img_rgba = resample(np.dstack([rgb_hi, alpha_hi]), (W, H))
        pal, labels, base = quantize_labels(img_rgba[:, :, :3], img_rgba[:, :, 3], mask_cells, (W, H), k)
    else:
        extra = int(math.ceil(cfg['tab_ext'] / cell))
        W = Wi; H = Hi + extra
        # place resized image at bottom rows [extra..H)
        img_rgba = resample(np.dstack([rgb_hi, alpha_hi]), (W, Hi))
        alpha_small = img_rgba[:, :, 3]
        img_mask_small = alpha_small > 127
        img_mask = np.zeros((H, W), bool); img_mask[extra:, :] = img_mask_small
        sil_top = Hi * cell
        cx = W * cell / 2.0
        hw = cfg['tab_halfw']
        tab = rounded_rect_mask(W, H, cell,
                                cx - hw, sil_top - cfg['tab_overlap'],
                                cx + hw, sil_top + cfg['tab_ext'], cfg['tab_r'])
        hole = circle_mask(W, H, cell, cx, sil_top + cfg['hole_cy'], cfg['hole_r'])
        mask_cells = (img_mask | tab) & ~hole
        tab_mask = tab & ~img_mask
        # quantize: image area
        img_area = np.zeros((H, W), bool); img_area[extra:, :] = img_mask_small
        pal, labels, base = quantize_labels(np.asarray(img_rgba)[:, :, :3] if False else
                                            (lambda a: a)(np.zeros((1, 1, 3), np.uint8)),
                                            alpha_small, img_area, (W, Hi), k) if False else (None, None, 0)
        # do quantization at high res but placed into the larger label grid
        img_rgb = rgb_hi
        img_alpha = alpha_hi
        vis = img_alpha > 127
        pix = img_rgb[vis][::max(1, int(vis.sum() / 40000))]
        centers, _ = kmeans(pix, k)
        lum = 0.299 * centers[:, 0] + 0.587 * centers[:, 1] + 0.114 * centers[:, 2]
        centers = centers[np.argsort(-lum)]
        kk = centers.shape[0]
        d = ((img_rgb[vis][:, None, :].astype(np.float32) - centers[None, :, :]) ** 2).sum(-1)
        hl = np.full(img_alpha.shape, -1, np.int16); hl[vis] = d.argmin(1)
        cls_prob = np.zeros((kk, H, W), np.float32)
        for i in range(kk):
            m = (hl == i).astype(np.float32)
            im = Image.fromarray((m * 255).astype(np.uint8), "L").resize((W, Hi), Image.BOX)
            cls_prob[i, extra:, :] = np.asarray(im, np.float32) / 255.0
        labels = cls_prob.argmax(0).astype(np.int16)
        cov = np.zeros((H, W), np.float32)
        cov[extra:, :] = np.asarray(Image.fromarray(img_alpha, "L").resize((W, Hi), Image.BOX), np.float32) / 255.0
        labels[(~img_area) | (cov < 0.35)] = -1
        # tab cells -> base color
        labels[tab_mask & (labels < 0)] = 0
        base = 0
        for i in range(1, kk):
            if int((labels == i).sum()) < 25:
                labels[labels == i] = base
        pal = np.clip(centers, 0, 255).astype(np.uint8)

    # label -1 inside mask (should not happen) -> base
    labels[mask_cells & (labels < 0)] = base
    # ---- geometry ----
    t_base = cfg['t_base']; relief = cfg['relief']
    if cfg['plate']:
        zb_base = np.zeros((H, W), np.float32)
        if cfg.get('pocket_r'):
            pocket = circle_mask(W, H, cell, W * cell / 2, H * cell / 2, cfg['pocket_r'])
            zb_base[pocket] = cfg['pocket_depth']
        zb_base[~mask_cells] = 0
    else:
        zb_base = np.zeros((H, W), np.float32)

    # base solid
    v_base, t_base_idx = build_mesh(mask_cells, t_base, zb_base, cell)
    objects = [('base_%s' % hexcolor(pal[base]), v_base, t_base_idx)]
    parts_info = []
    for ci in range(pal.shape[0]):
        if ci == base:
            continue
        m = (labels == ci) & mask_cells
        if not m.any():
            continue
        v, t = build_mesh(m, t_base + relief, t_base - 0.2, cell)
        objects.append(('color%d_%s' % (ci + 1, hexcolor(pal[ci])), v, t))
        parts_info.append({'object': 'color%d_%s' % (ci + 1, hexcolor(pal[ci])),
                           'hex': '#' + hexcolor(pal[ci]),
                           'triangles': int(t.shape[0]),
                           'area_cells': int(m.sum())})
    # mono STL (flat silhouette/plate, same thickness as base, no relief)
    v_mono, t_mono = build_mesh(mask_cells, t_base, zb_base, cell)
    mono_path = os.path.join(outdir, '%s_%s_mono.stl' % (stem, form))
    write_stl(mono_path, v_mono, t_mono)
    # multicolor 3MF
    mf_path = os.path.join(outdir, '%s_%s_multicolor.3mf' % (stem, form))
    write_3mf(mf_path, objects)

    # palette info
    palette = [{'index': i, 'hex': '#' + hexcolor(pal[i]), 'rgb': [int(x) for x in pal[i]],
                'cells': int((labels == i).sum())} for i in range(pal.shape[0])]
    info = {'stem': stem, 'form': form, 'file_3mf': mf_path, 'file_stl': mono_path,
            'size_mm': [round(W * cell, 2), round(H * cell, 2)],
            'base_color': '#' + hexcolor(pal[base]), 'palette': palette,
            'color_objects': parts_info,
            'volume_mm3': round(mesh_volume(v_base, t_base_idx), 1)}
    # preview
    prev = render_preview(rgba_hi, pal, labels, mask_cells, info)
    pv_path = os.path.join(outdir, '%s_%s_preview.png' % (stem, form))
    Image.fromarray(prev).save(pv_path)
    info['file_preview'] = pv_path
    return info


def render_preview(rgba_hi, pal, labels, mask, info):
    H, W = labels.shape
    tile = 512
    im_out = Image.new('RGB', (tile + 190, tile), (240, 240, 240))
    # quantized color picture
    q = np.zeros((H, W, 3), np.uint8)
    q[:] = 255
    valid = labels >= 0
    q[valid] = pal[labels[valid]]
    q[~mask] = 255
    im1 = Image.fromarray(q).resize((tile, int(tile * H / W)), Image.NEAREST)
    canvas = Image.new('RGB', (tile + 190, max(tile, im1.height)), (240, 240, 240))
    canvas.paste(im1, (0, max(0, (tile - im1.height) // 2)))
    d = ImageDraw.Draw(canvas)
    y = 12
    d.text((tile + 12, y), '%s / %s' % (info['stem'], info['form']), fill=(20, 20, 20)); y += 22
    d.text((tile + 12, y), 'size %.1f x %.1f mm' % tuple(info['size_mm']), fill=(20, 20, 20)); y += 26
    for p in info['palette']:
        rgb = tuple(p['rgb'])
        d.rectangle([tile + 12, y, tile + 44, y + 26], fill=rgb, outline=(0, 0, 0))
        role = 'base' if p['hex'] == info['base_color'] else 'color%d' % (p['index'] + 1)
        d.text((tile + 52, y + 6), '%s %s (%d cells)' % (role, p['hex'], p['cells']), fill=(20, 20, 20))
        y += 32
    d.text((tile + 12, y + 6), 'assign 1 filament per object', fill=(60, 60, 60))
    return np.array(canvas)


# ----------------------------------------------------------------------------
# main
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--input', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--forms', default='magnet,keychain,pendant')
    ap.add_argument('--colors', type=int, default=4)
    ap.add_argument('--cell', type=float, default=None)
    ap.add_argument('--limit', type=int, default=0)
    ap.add_argument('--name', default=None)
    ap.add_argument('--bg-remove', action='store_true', default=True)
    args = ap.parse_args()
    forms = [f.strip() for f in args.forms.split(',') if f.strip()]
    src = Path(args.input)
    out = Path(args.out); out.mkdir(parents=True, exist_ok=True)
    files = sorted([p for p in src.iterdir() if p.suffix.lower() in ('.jpg', '.jpeg', '.png', '.webp')])
    if args.limit:
        files = files[:args.limit]
    rows = []
    for p in files:
        stem = args.name or p.stem
        raw_img = load_rgba(p)
        raw = np.array(raw_img)
        rgba = flood_bg(raw_img) if args.bg_remove else raw
        item_dir = out / stem
        item_dir.mkdir(parents=True, exist_ok=True)
        for form in forms:
            try:
                # magnet keeps the original white background as the base plate colour
                src_rgba = raw if form == 'magnet' else rgba
                info = build_form(src_rgba, form, str(item_dir), stem, k=args.colors, cell=args.cell)
                rows.append({'image': p.name, 'form': form, 'stem': stem,
                             'size_mm': '%sx%s' % tuple(info['size_mm']),
                             'base_color': info['base_color'],
                             'objects': ';'.join(o['object'] for o in info['color_objects']),
                             'file_3mf': os.path.relpath(info['file_3mf'], out),
                             'file_stl': os.path.relpath(info['file_stl'], out),
                             'file_preview': os.path.relpath(info['file_preview'], out)})
                print('OK', p.name, form, info['size_mm'], flush=True)
            except Exception as e:
                print('ERR', p.name, form, repr(e), flush=True)
                import traceback; traceback.print_exc()
    csv_path = out / 'index.csv'
    if rows:
        with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
            w.writeheader(); w.writerows(rows)
    print('DONE', len(rows), flush=True)


if __name__ == '__main__':
    main()
