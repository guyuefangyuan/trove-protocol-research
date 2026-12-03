#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
render_map_showcase.py — 从服务端真实生成的体素块/地牢/奇观渲染 3D 等距透视图、内部剖面图与 Orca 可视化展板

输出两部分成果:
  1. `Server/tools/map_previews/*.png`: 高清大图拼接展板（供直观审阅与存档）
  2. `%ORCA_CHAT_SCRATCH_DIR%/*.html`: 3 份交互式自包含 HTML 展板（< 500 KB），直接内嵌于对话展示
"""
from __future__ import annotations

import base64
import html
import io
import math
import os
import struct
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFont

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

os.environ.setdefault("TROVE_CUSTOM_DESIGNS", "1")
os.environ.setdefault("TROVE_COMP40_FORMAT", "461")

import world_designs as wd
import world_terrain as wt

PREVIEW_DIR = os.path.join(SERVER_DIR, "tools", "map_previews")
os.makedirs(PREVIEW_DIR, exist_ok=True)


# =========================================================================
# 1. Trove (mat, p2) -> RGBA & Emissive Classifier
# =========================================================================
_MAT_BASE_RGB: dict[int, tuple[int, int, int, float, bool]] = {
    # (r, g, b, alpha, is_glow)
    wt.MAT_DIRT:          (126, 92, 62, 1.0, False),
    wt.MAT_GRASS:         (78, 168, 74, 1.0, False),
    wt.MAT_STONE:         (122, 126, 134, 1.0, False),
    wt.MAT_WATER_DEEP:    (28, 88, 148, 0.88, False),
    wt.MAT_BEDROCK:       (34, 34, 42, 1.0, False),
    wt.MAT_WATER:         (48, 152, 224, 0.78, False),
    wt.MAT_CRYSTAL_STONE: (76, 232, 236, 0.96, True),
    wt.MAT_CRUST:         (66, 62, 72, 1.0, False),
    wt.MAT_GRASS_STONE:   (108, 142, 92, 1.0, False),
    wt.MAT_MOSS_PATH:     (112, 132, 94, 1.0, False),
    18:                   (156, 228, 250, 0.82, True),   # translucent ice/glass
    50:                   (118, 108, 102, 1.0, False),
    51:                   (106, 98, 92, 1.0, False),
    55:                   (86, 245, 224, 1.0, True),    # glowing crystal vein
    67:                   (128, 86, 52, 1.0, False),    # wood
    68:                   (34, 24, 52, 1.0, False),     # shadow obsidian
    104:                  (72, 62, 98, 0.98, False),    # shadow/geode crag
    150:                  (210, 226, 240, 1.0, False),
    159:                  (180, 92, 48, 1.0, True),
}

_GRASS_P2_RGB: dict[int, tuple[int, int, int]] = {
    0x00000002: (84, 174, 86),
    0x00000006: (178, 162, 82),
    0x00000009: (146, 86, 58),
    0x0000000A: (126, 176, 68),
    0x0000000E: (242, 146, 194),
    0x38000002: (68, 144, 104),
}


def voxel_to_rgb(mat: int, p2: int) -> tuple[int, int, int, bool]:
    """Decode Trove (mat, p2) into (R, G, B, is_emissive)."""
    if mat == wt.MAT_COLOR:
        hi = (p2 >> 24) & 0xFF
        r = (p2 >> 16) & 0xFF
        g = (p2 >> 8) & 0xFF
        b = p2 & 0xFF
        glow = hi in (0x30, 0x31, 0x38, 0x39, 0x3B)
        return r, g, b, glow
    if mat == wt.MAT_GRASS and p2 in _GRASS_P2_RGB:
        r, g, b = _GRASS_P2_RGB[p2]
        return r, g, b, False
    spec = _MAT_BASE_RGB.get(mat)
    if spec is not None:
        return spec[0], spec[1], spec[2], spec[4]
    h = ((mat * 73856093) ^ (p2 * 19349663)) & 0xFFFFFF
    return 90 + (h >> 16) % 100, 90 + (h >> 8) % 100, 90 + h % 100, False


# =========================================================================
# 2. Fast Vectorized Numpy Isometric 3D Voxel Renderer (with AO & Glow)
# =========================================================================
# Precompute a crisp 5x5-pixel shaded isometric cube kernel mask once:
# offsets relative to projected voxel top-center (dx_px, dy_px, face_id: 0=top, 1=left, 2=right)
_CUBE_OFFSETS_S4 = []
for _oy in range(-2, 4):
    for _ox in range(-3, 4):
        # Diamond top + vertical side faces giving crisp blocky Trove cube look
        if _oy <= 0 and abs(_ox) + abs(_oy + 1) * 1.4 <= 3.1:
            _CUBE_OFFSETS_S4.append((_ox, _oy, 0))
        elif _oy > 0 and -3 <= _ox <= 0 and _oy <= 3 + (_ox + 3) * 0.45:
            _CUBE_OFFSETS_S4.append((_ox, _oy, 1))
        elif _oy > 0 and 0 < _ox <= 3 and _oy <= 3 + (3 - _ox) * 0.45:
            _CUBE_OFFSETS_S4.append((_ox, _oy, 2))


def render_voxels_iso(
    vox_dict: dict[tuple[int, int, int], tuple[int, int]],
    *,
    cutaway: bool = False,
    markers: list[tuple[int, int, int, tuple[int, int, int]]] | None = None,
    bg_top: tuple[int, int, int] = (14, 18, 30),
    bg_bot: tuple[int, int, int] = (26, 34, 56),
    step_x: float = 2.6,
    step_z: float = 1.25,
    step_y: float = 2.8,
    max_width: int = 560,
    max_height: int = 440,
) -> Image.Image:
    """Render 3D voxel dict to an isometric shaded Image with directional lighting & ambient occlusion."""
    if not vox_dict:
        return Image.new("RGB", (320, 240), bg_top)

    coords = np.fromiter((v for k in vox_dict for v in k), dtype=np.int32).reshape(-1, 3)
    xs = coords[:, 0]
    ys = coords[:, 1]
    zs = coords[:, 2]

    # Cutaway mode removes front-nearest quadrant (+x > 1 and +z > 1 and above base crust) to expose interior rooms/stairs!
    if cutaway:
        keep_mask = ~((xs > 0) & (zs > 0) & (ys > int(np.min(ys)) + 1))
        xs = xs[keep_mask]
        ys = ys[keep_mask]
        zs = zs[keep_mask]
        keys_kept = [k for k, keep in zip(vox_dict.keys(), keep_mask) if keep]
    else:
        keys_kept = list(vox_dict.keys())

    if len(keys_kept) == 0:
        return Image.new("RGB", (320, 240), bg_top)

    occ = set(keys_kept)
    # Surface culling (huge speedup + cleaner AO calculation!)
    surf_keys = []
    surf_ao = []
    surf_top_open = []
    for k in keys_kept:
        x, y, z = k
        t_open = (x, y + 1, z) not in occ
        x_open = (x + 1, y, z) not in occ
        z_open = (x, y, z + 1) not in occ
        b_open = (x - 1, y, z) not in occ or (x, y, z - 1) not in occ or (x, y - 1, z) not in occ
        # Wait: +X and +Z are closest to viewer; keep any voxel exposed on top, +X, +Z, or back (for edges/cutaway)
        if not (t_open or x_open or z_open or b_open):
            continue
        # Local 3D neighbor AO count above/front
        ao_hits = 0
        if not t_open:
            ao_hits += 1
        for ox, oz in ((1, 0), (0, 1), (-1, 0), (0, -1)):
            if (x + ox, y + 1, z + oz) in occ:
                ao_hits += 1
        surf_keys.append(k)
        surf_ao.append(1.0 - min(0.38, ao_hits * 0.085))
        surf_top_open.append(t_open)

    s_coords = np.array(surf_keys, dtype=np.int32)
    sx_arr = s_coords[:, 0].astype(np.float32)
    sy_arr = s_coords[:, 1].astype(np.float32)
    sz_arr = s_coords[:, 2].astype(np.float32)
    ao_arr = np.array(surf_ao, dtype=np.float32)

    cols_rgb = np.empty((len(surf_keys), 3), dtype=np.float32)
    glow_arr = np.zeros(len(surf_keys), dtype=bool)
    cut_edge = np.zeros(len(surf_keys), dtype=bool)
    for i, k in enumerate(surf_keys):
        m, p2 = vox_dict[k]
        r, g, b, is_g = voxel_to_rgb(m, p2)
        cols_rgb[i] = (r, g, b)
        glow_arr[i] = is_g
        if cutaway and ((k[0] == 0 and k[2] >= 0) or (k[2] == 0 and k[0] >= 0)) and k[1] > int(np.min(ys)) + 1:
            cut_edge[i] = True

    # Project to 2D isometric coordinates:
    # Camera views from (+X, +Y, +Z) -> higher (x+z) = lower/closer, higher y = higher up (smaller row)
    u = (sx_arr - sz_arr) * step_x
    v = (sx_arr + sz_arr) * step_z - sy_arr * step_y

    min_u, max_u = float(u.min()), float(u.max())
    min_v, max_v = float(v.min()), float(v.max())
    pad = 20.0
    raw_w = max(64.0, (max_u - min_u) + pad * 2.0)
    raw_h = max(64.0, (max_v - min_v) + pad * 2.0)
    fit = min(1.0, max_width / raw_w, max_height / raw_h)
    w = max(120, int(round(raw_w * fit)))
    h = max(100, int(round(raw_h * fit)))

    pu = np.round((u - min_u + pad) * fit).astype(np.int32)
    pv = np.round((v - min_v + pad) * fit).astype(np.int32)

    # Sort back-to-front by painter's depth: smaller (x+z), then smaller y, then (x-z)
    # Wait: tie-breaking in iso: back-to-front means increasing (sx + sz + sy * 0.01) -> wait NO!
    # Look at exact iso painter's order from (+inf, +inf, +inf): larger x is closer, larger y is closer, larger z is closer!
    # So (x + y + z) strictly sorts front/back without ANY face overlap error!!
    order = np.argsort(sx_arr + sy_arr + sz_arr, kind="mergesort")
    pu = pu[order]
    pv = pv[order]
    cols_rgb = cols_rgb[order]
    ao_arr = ao_arr[order]
    glow_arr = glow_arr[order]
    cut_edge = cut_edge[order]
    y_norm = ((sy_arr[order] - float(sy_arr.min())) / max(1.0, float(sy_arr.max() - sy_arr.min()))).astype(np.float32)

    # Background vertical gradient
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None, None]
    canvas = (
        np.array(bg_top, dtype=np.float32)[None, None, :] * (1.0 - yy)
        + np.array(bg_bot, dtype=np.float32)[None, None, :] * yy
    )
    canvas = np.broadcast_to(canvas, (h, w, 3)).copy()

    # Height atmospheric lift + directional cube shading
    lift = (0.88 + 0.18 * y_norm)[:, None]
    shade_base = cols_rgb * (ao_arr[:, None] * lift)
    # Emissive glow boost
    if np.any(glow_arr):
        shade_base[glow_arr] = np.clip(cols_rgb[glow_arr] * 1.18 + 26.0, 0.0, 255.0)
    if np.any(cut_edge):
        # Subtle warm amber highlight along sliced cutaway cross-section plane
        shade_base[cut_edge] = np.clip(shade_base[cut_edge] * 0.90 + np.array([28.0, 22.0, 16.0]), 0.0, 255.0)

    c_top = np.clip(shade_base * 1.08, 0, 255).astype(np.uint8)
    c_left = np.clip(shade_base * 0.84, 0, 255).astype(np.uint8)
    c_right = np.clip(shade_base * 0.65, 0, 255).astype(np.uint8)

    # Stamp crisp pixel cube template depending on scale `fit`
    if fit >= 0.72:
        tpl = (
            (-1, -1, 0), (0, -1, 0), (1, -1, 0), (0, -2, 0),
            (-2, 0, 1), (-1, 0, 1), (0, 0, 0), (1, 0, 2), (2, 0, 2),
            (-2, 1, 1), (-1, 1, 1), (0, 1, 1), (1, 1, 2), (2, 1, 2),
            (-1, 2, 1), (0, 2, 2), (1, 2, 2),
        )
    else:
        tpl = (
            (0, -1, 0), (-1, 0, 1), (0, 0, 0), (1, 0, 2),
            (-1, 1, 1), (0, 1, 2), (1, 1, 2),
        )

    face_cols = (c_top, c_left, c_right)
    for ox_p, oy_p, fid in tpl:
        cx_p = pu + ox_p
        cy_p = pv + oy_p
        valid = (cx_p >= 0) & (cx_p < w) & (cy_p >= 0) & (cy_p < h)
        canvas[cy_p[valid], cx_p[valid]] = face_cols[fid][valid]

    # Subtle emissive halo bloom on glow voxels
    if np.any(glow_arr):
        g_u = pu[glow_arr]
        g_v = pv[glow_arr]
        g_c = np.clip(cols_rgb[glow_arr] * 0.32, 0, 90)
        for ox_g, oy_g in ((-3, 0), (3, 0), (0, -3), (0, 3), (-2, -2), (2, 2)):
            cx_g = g_u + ox_g
            cy_g = g_v + oy_g
            vg = (cx_g >= 0) & (cx_g < w) & (cy_g >= 0) & (cy_g < h)
            canvas[cy_g[vg], cx_g[vg]] = np.clip(canvas[cy_g[vg], cx_g[vg]] + g_c[vg], 0, 255)

    img = Image.fromarray(canvas.astype(np.uint8), "RGB")

    # Draw Boss / Mini-Boss / Guard / JumpPad beacon pins in Cutaway or Marker mode
    if markers:
        draw = ImageDraw.Draw(img)
        for mx, my, mz, mcol in markers:
            mu = int(round(((mx - mz) * step_x - min_u + pad) * fit))
            mv = int(round(((mx + mz) * step_z - my * step_y - min_v + pad) * fit))
            if 4 <= mu < w - 4 and 8 <= mv < h - 4:
                draw.line([(mu, mv - 14), (mu, mv)], fill=mcol, width=2)
                draw.ellipse([mu - 5, mv - 19, mu + 5, mv - 9], fill=mcol, outline=(255, 255, 255))
    return img


# =========================================================================
# 3. Extract Real Voxel Dicts from Generator Chunks & Structure Records
# =========================================================================
def buckets_to_vox_dict(rec: dict) -> dict[tuple[int, int, int], tuple[int, int]]:
    out: dict[tuple[int, int, int], tuple[int, int]] = {}
    for buck in (rec.get("vox_buckets") or {}).values():
        for dx, dy, dz, m, p2 in buck:
            if m != 0:
                out[(int(dx), int(dy), int(dz))] = (int(m), int(p2))
    return out


def build_old_matchbox_sample(biome: str = "jurassic", tier: int = 3) -> dict[tuple[int, int, int], tuple[int, int]]:
    """Reproduce the old _collect_modular_dungeon_voxels square matchbox for Before/After comparison."""
    gen = wt.ProceduralTerrainGenerator(biome=biome)
    dng = {
        "cx": 0, "cy": 97, "cz": 0,
        "rx": 22 if tier >= 3 else 15, "rz": 22 if tier >= 3 else 15,
        "entry_side": 0, "tier": tier, "biome": biome,
    }
    vox: dict[tuple[int, int, int], tuple[int, int]] = {}
    for cx in range(-32, 32, 16):
        for cz in range(-32, 32, 16):
            vl, cl, sc = [], set(), []
            gen._collect_modular_dungeon_voxels(cx, cz, dng, vl, cl, sc, set())
            for lx, wy, lz, m, p2 in vl:
                if m != 0:
                    vox[(cx + lx, wy - 97, cz + lz)] = (m, p2)
    return vox


def decode_kiwid_to_vox_and_top(
    gen: wt.ProceduralTerrainGenerator,
    cx_list: list[int],
    cz_list: list[int],
    y_floor_clip: int = 84,
) -> tuple[dict[tuple[int, int, int], tuple[int, int]], np.ndarray, np.ndarray]:
    """Run REAL generate_kiwid_v23 on chunk grid and return (surface_3d_voxels, top_y_grid, top_rgb_grid)."""
    cx0, cz0 = min(cx_list), min(cz_list)
    nx, nz = len(cx_list) * 16, len(cz_list) * 16
    top_y = np.zeros((nz, nx), dtype=np.int32)
    top_rgb = np.zeros((nz, nx, 3), dtype=np.uint8)
    vox_3d: dict[tuple[int, int, int], tuple[int, int]] = {}

    for iz_c, cz in enumerate(cz_list):
        for ix_c, cx in enumerate(cx_list):
            kd = gen.generate_kiwid_v23(cx, cz)
            pos = 25
            sub_p1 = [None] * 16
            sub_p2 = [None] * 16
            for si in range(16):
                idx_k = kd.find(b"kiwic", pos)
                if idx_k == -1:
                    break
                flag = struct.unpack_from("<I", kd, idx_k + 73)[0]
                arr_off = idx_k + 77
                if flag != 0:
                    p1 = struct.unpack_from("<4096H", kd, arr_off)
                    p2 = struct.unpack_from("<4096I", kd, arr_off + 0x2000)
                    sub_p1[si] = p1
                    sub_p2[si] = p2
                    pos = arr_off + 0x8000
                else:
                    pos = arr_off
            # Extract exposed blocks above y_floor_clip so huge solid bedrock isn't stored
            # Also track top height & color for 2D map
            col_top = [0] * 256
            col_top_m = [0] * 256
            col_top_p2 = [0] * 256
            for si in range(4, 16):
                p1 = sub_p1[si]
                p2 = sub_p2[si]
                if p1 is None:
                    continue
                y_base = si * 16
                for ly in range(16):
                    wy = y_base + ly
                    row = ly * 256
                    for i2 in range(256):
                        m = p1[row + i2]
                        if m not in (0, 5, 59):
                            col_top[i2] = wy
                            col_top_m[i2] = m
                            col_top_p2[i2] = p2[row + i2]
            for lz in range(16):
                wz = cz + lz
                gz = wz - cz0
                for lx in range(16):
                    wx = cx + lx
                    gx = wx - cx0
                    i2 = (lz << 4) + lx
                    ty = col_top[i2]
                    if ty <= 0:
                        continue
                    top_y[gz, gx] = ty
                    r, g, b, _ = voxel_to_rgb(col_top_m[i2], col_top_p2[i2])
                    top_rgb[gz, gx] = (r, g, b)
            # Sample surface shell & structures above (y_floor_clip - 2) for 3D iso landscape
            for si in range(max(0, y_floor_clip // 16), 16):
                p1 = sub_p1[si]
                p2 = sub_p2[si]
                if p1 is None:
                    continue
                y_base = si * 16
                for ly in range(16):
                    wy = y_base + ly
                    if wy < y_floor_clip:
                        continue
                    row = ly * 256
                    for i2 in range(256):
                        m = p1[row + i2]
                        if m in (0, 5, 59):
                            continue
                        lz, lx = i2 >> 4, i2 & 15
                        # Keep blocks near/above top or exposed above neighbors for clean 3D silhouette + overhangs
                        is_edge = (
                            lx == 0 or lx == 15 or lz == 0 or lz == 15
                            or ly == 15 or wy >= y_floor_clip
                        )
                        if is_edge:
                            # check air above or adjacent in subchunk to thin interior rock
                            up_air = (ly < 15 and p1[row + i2 + 256] == 0)
                            adj_air = (
                                (lx < 15 and p1[row + i2 + 1] == 0)
                                or (lz < 15 and p1[row + i2 + 16] == 0)
                                or (lx > 0 and p1[row + i2 - 1] == 0)
                                or (lz > 0 and p1[row + i2 - 16] == 0)
                            )
                            if up_air or adj_air or wy >= 115 or lx == 0 or lz == 0 or lx == 15 or lz == 15 or wy == y_floor_clip:
                                vox_3d[(cx + lx, wy, cz + lz)] = (m, p2[row + i2])

    return vox_3d, top_y, top_rgb


def render_topdown_map(top_y: np.ndarray, top_rgb: np.ndarray, sea_level: int = 90) -> Image.Image:
    """Render relief-shaded top-down biome elevation map."""
    h, w = top_y.shape
    dy = np.zeros_like(top_y, dtype=np.float32)
    dx = np.zeros_like(top_y, dtype=np.float32)
    dy[1:, :] = top_y[1:, :] - top_y[:-1, :]
    dx[:, 1:] = top_y[:, 1:] - top_y[:, :-1]
    shade = np.clip(1.0 + (dx + dy) * 0.055, 0.52, 1.32)
    rgb = top_rgb.astype(np.float32) * shade[:, :, None]
    # Void holes -> deep midnight sky
    void_m = (top_y <= 0)
    if np.any(void_m):
        rgb[void_m] = (14.0, 20.0, 38.0)
    # Sea contour tint
    if sea_level > 0:
        sea_m = (top_y > 0) & (top_y < sea_level)
        rgb[sea_m] = rgb[sea_m] * 0.72 + np.array([18.0, 48.0, 76.0]) * 0.28
    img = Image.fromarray(np.clip(rgb, 0, 255).astype(np.uint8), "RGB")
    return img.resize((w * 2, h * 2), Image.Resampling.NEAREST)


# =========================================================================
# 4. Encoding Helpers & Main Showcase Generator
# =========================================================================
def img_to_webp_b64(img: Image.Image, target_w: int = 380, quality: int = 80) -> str:
    if img.width > target_w:
        nh = max(60, int(round(img.height * (target_w / img.width))))
        img = img.resize((target_w, nh), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    img.save(buf, format="WEBP", quality=quality, method=6)
    return "data:image/webp;base64," + base64.b64encode(buf.getvalue()).decode("ascii")


def _load_cjk_font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for path in (
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        r"C:\Windows\Fonts\simsun.ttc",
    ):
        if os.path.isfile(path):
            try:
                return ImageFont.truetype(path, size=size)
            except Exception:
                pass
    return ImageFont.load_default()


def make_contact_sheet(panels: list[tuple[str, str, Image.Image]], cols: int = 4, cell_w: int = 430, cell_h: int = 340) -> Image.Image:
    rows = max(1, (len(panels) + cols - 1) // cols)
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), (12, 16, 26))
    draw = ImageDraw.Draw(sheet)
    f_title = _load_cjk_font(14)
    f_sub = _load_cjk_font(11)
    for idx, (title, sub, im) in enumerate(panels):
        r, c = divmod(idx, cols)
        x0, y0 = c * cell_w, r * cell_h
        draw.rectangle([x0 + 6, y0 + 6, x0 + cell_w - 6, y0 + cell_h - 6], fill=(20, 25, 40), outline=(52, 66, 98), width=2)
        fit = min((cell_w - 24) / im.width, (cell_h - 66) / im.height)
        im_r = im.resize((int(im.width * fit), int(im.height * fit)), Image.Resampling.LANCZOS)
        px = x0 + (cell_w - im_r.width) // 2
        py = y0 + 52 + ((cell_h - 60 - im_r.height) // 2)
        sheet.paste(im_r, (px, py))
        draw.text((x0 + 16, y0 + 12), title[:42], fill=(238, 244, 255), font=f_title)
        draw.text((x0 + 16, y0 + 31), sub[:52], fill=(148, 174, 214), font=f_sub)
    return sheet


def write_orca_html(filename: str, body_html: str) -> str | None:
    scratch = os.environ.get("ORCA_CHAT_SCRATCH_DIR", "").strip()
    if not scratch:
        return None
    os.makedirs(scratch, exist_ok=True)
    out_path = os.path.join(scratch, filename)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(body_html)
    sz = os.path.getsize(out_path)
    print(f"ORCA HTML {filename}: {sz / 1024.0:.1f} KB -> {out_path}")
    assert sz < 512 * 1024, f"{filename} exceeded 512 KB ({sz}B)!"
    return out_path


_BASE_HTML_CSS = """
:root { --local-glow: #38bdf8; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 14px 16px;
  font-family: var(--font-sans, system-ui, -apple-system, 'Segoe UI', sans-serif);
  background: var(--background, #0f172a);
  color: var(--foreground, #f1f5f9);
}
.hdr { display:flex; flex-wrap:wrap; justify-content:space-between; align-items:flex-end; gap:10px; border-bottom:1px solid var(--border, #334155); padding-bottom:10px; margin-bottom:14px; }
.hdr h1 { margin:0; font-size:18px; letter-spacing:0.2px; }
.hdr p { margin:3px 0 0; font-size:12px; color:var(--muted-foreground, #94a3b8); }
.pill { display:inline-block; padding:2px 8px; border-radius:999px; font-size:11px; font-weight:600; background:var(--secondary, #1e293b); color:var(--secondary-foreground, #e2e8f0); border:1px solid var(--border, #334155); margin-right:4px; }
.grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(260px, 1fr)); gap:12px; }
.card { background:var(--card, #1e293b); color:var(--card-foreground, #f8fafc); border:1px solid var(--border, #334155); border-radius:var(--radius, 10px); overflow:hidden; display:flex; flex-direction:column; }
.card-top { padding:10px 12px 6px; display:flex; justify-content:space-between; align-items:flex-start; gap:6px; }
.card-title { font-weight:700; font-size:13.5px; line-height:1.25; }
.card-sub { font-size:11px; color:var(--muted-foreground, #94a3b8); margin-top:2px; }
.imgbox { background:#0c111e; position:relative; display:flex; align-items:center; justify-content:center; padding:6px; min-height:190px; }
.imgbox img { max-width:100%; height:auto; border-radius:6px; display:block; }
.card-foot { padding:8px 12px 10px; font-size:11.5px; color:var(--muted-foreground, #94a3b8); border-top:1px solid var(--border, #334155); line-height:1.4; }
.tabs { display:flex; gap:4px; }
.btn { cursor:pointer; border:1px solid var(--border, #475569); background:var(--secondary, #1e293b); color:var(--secondary-foreground, #e2e8f0); border-radius:6px; font-size:11px; padding:3px 8px; }
.btn.active { background:var(--primary, #3b82f6); color:var(--primary-foreground, #ffffff); border-color:transparent; }
.ba-wrap { display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-bottom:14px; }
@media (max-width:600px) { .ba-wrap { grid-template-columns:1fr; } }
.ba-box { background:var(--card, #1e293b); border:1px solid var(--border, #334155); border-radius:var(--radius, 10px); padding:10px; text-align:center; }
.ba-box img { max-width:100%; border-radius:6px; background:#0c111e; }
"""


def main() -> None:
    structs = wt._get_world_structures()
    bundle = wd.build_all_custom_designs({
        "jump_pad": structs.get("jump_pad_scnt") or b"",
        "ladder": structs.get("ladder_scnt") or b"",
        "torches": structs.get("torches") or {},
        "deco": structs.get("deco") or {},
    })

    # Metadata ZH descriptions for each custom dungeon
    dng_meta = {
        "jurassic_rex_skull_sanctum_3star": ("侏罗纪 · 霸王龙化石头骨圣殿", "弯曲下颌拱门 + 巨型肋骨穹桥 + 金字塔顶Boss祭坛 + 地下琥珀密室"),
        "tundra_glacier_crown_3star":       ("永冻界 · 极光冰晶王冠堡垒", "6枚外斜透明冰棱 + 双层极光光环 + 螺旋阶梯 + 地下冰窟"),
        "neoncity_cyber_arcology_3star":    ("霓虹都市 · 赛博双塔云端天桥", "非对称钛金双塔 + 悬浮霓虹玻璃天桥 + 3道倾斜全息光环"),
        "faeforest_mooncap_citadel_3star":  ("妖精森林 · 月冠双菇圣殿", "扭曲古木主干 + 悬空螺旋木栈道 + 双层荧光菇伞露台"),
        "shadow_eclipse_cathedral_3star":   ("暗影竞技场 · 蚀月黑曜大教堂", "飞扶壁尖拱走廊 + 双尖钟塔 + 悬空破碎绯红日蚀环"),
        "drowned_coral_leviathan_3star":    ("淹没海域 · 珊瑚海怪沉船灯塔", "半沉木帆船船首 + 巨型珊瑚拱骨 + 海蓝灯塔顶层Boss厅"),
        "candoria_frosting_spire_3star":    ("糖果王国 · 三层奶油糖霜城堡", "垂坠奶油褶边 + 红白巨型拐杖糖拱门 + 螺旋威化天梯"),
        "candoria_cupcake_chalet_1star":    ("糖果王国 · 草莓纸杯蛋糕甜心屋", "威化褶皱杯座 + 漩涡草莓奶油圆顶 + 拐杖糖拱门"),
        "club_celestial_rotunda_3star":     ("公会领地 · 苍穹大理石柱廊圆亭", "双层白玉石柱 + 星光水池花园 + 镂空金肋星象穹顶"),
        "jurassic_amber_nest_1star":        ("侏罗纪 · 琥珀龙巢拱肋神坛", "玄武岩阶梯坛 + 6道弯曲化石肋骨穹顶 + 琥珀晶核"),
        "tundra_frost_runestone_1star":     ("永冻界 · 北境符文巨石阵", "8座内倾发光符文冰石 + 悬空极光环"),
        "neoncity_holo_relay_1star":        ("霓虹都市 · 三角全息信标塔", "斜撑金属巨臂悬托巨型发光八面体核心"),
        "faeforest_glowshroom_grotto_1star":("妖精森林 · 荧光灵树穹洞", "弯曲树根拱洞 + 倾斜荧光巨菇伞盖"),
        "dragonfire_obsidian_maw_1star":    ("巨龙之峰 · 黑曜龙颚祭坛", "对称双弯角黑曜岩拱 + 熔岩裂隙石桥"),
        "cursedvale_gothic_belfry_1star":   ("诅咒山谷 · 歪斜哥特幽灵钟塔", "4道飞扶壁 + 霓虹绿尖窗 + 扭曲女巫尖顶 + 地下墓穴"),
        "spires_cloud_pavilion_1star":      ("禁忌尖塔 · 东方凌云飞檐亭", "喀斯特石台 + 朱红八柱 + 双层翘角琉璃瓦飞檐"),
    }

    # --- 1. Render Old Matchbox vs New 3-Star Dungeons + Cutaways ---
    old_box_vox = build_old_matchbox_sample("highlands", 3)
    old_box_ext = render_voxels_iso(old_box_vox, cutaway=False, step_x=2.3, step_z=1.15, step_y=2.5)
    old_box_cut = render_voxels_iso(old_box_vox, cutaway=True, step_x=2.3, step_z=1.15, step_y=2.5)

    dng_3star_cards = []
    dng_1star_cards = []
    sheet_3s_panels = []
    sheet_1s_panels = []

    for rec in bundle["dungeons"]:
        did = rec["id"]
        vox = buckets_to_vox_dict(rec)
        markers = [(rec["boss_point"][0], rec["boss_point"][1] + 1, rec["boss_point"][2], (255, 70, 90))]
        for pt in rec["miniboss_points"]:
            markers.append((pt[0], pt[1] + 1, pt[2], (255, 196, 40)))
        for pt in rec["guard_points"]:
            markers.append((pt[0], pt[1] + 1, pt[2], (70, 220, 255)))
        ext_img = render_voxels_iso(vox, cutaway=False)
        cut_img = render_voxels_iso(vox, cutaway=True, markers=markers)
        title_zh, desc_zh = dng_meta.get(did, (did, ""))
        sz_str = f"{rec['rx']*2+1}×{rec['rz']*2+1}×{rec['dy_max']-rec['dy_min']+1}m · {len(vox)}体素"
        item = (did, title_zh, desc_zh, sz_str, rec, ext_img, cut_img)
        if int(rec["tier"]) >= 3:
            dng_3star_cards.append(item)
            sheet_3s_panels.append((f"{title_zh} [外观]", sz_str, ext_img))
            sheet_3s_panels.append((f"{title_zh} [剖面]", f"Boss+小Boss={1+len(rec['miniboss_points'])} · 地下{min(0,rec['dy_min'])}m", cut_img))
        else:
            dng_1star_cards.append(item)
            sheet_1s_panels.append((title_zh, sz_str, ext_img))

    # Save 3-star contact sheet & before/after PNGs
    sheet_3s = make_contact_sheet(sheet_3s_panels, cols=4, cell_w=420, cell_h=330)
    p_3s = os.path.join(PREVIEW_DIR, "01_dungeons_3star_iso_cutaway.png")
    sheet_3s.save(p_3s)
    print("Saved:", p_3s)

    # Render Landmarks & Spawn Sanctuaries
    lm_panels = []
    lm_html_cards = []
    lm_samples = [
        ("tundra", "tundra_glacier_cluster_grand", "永冻界 · 冰川晶簇奇观"),
        ("tundra", "tundra_aurora_obelisk_grand", "永冻界 · 极光方尖碑"),
        ("jurassic", "jurassic_dino_rib_arch_grand", "侏罗纪 · 巨兽肋骨拱门"),
        ("jurassic", "jurassic_giant_fern_grand", "侏罗纪 · 远古巨蕨棕榈"),
        ("drowned", "sea_coral_arch_grand", "淹没海域 · 珊瑚拱门尖塔"),
        ("drowned", "sea_shipwreck_mast_grand", "宝藏群岛 · 沉船断桅残骸"),
        ("candoria", "candoria_giant_lollipop_grand", "糖果王国 · 巨型波板糖"),
        ("candoria", "candoria_candycane_arch_grand", "糖果王国 · 双色拐杖糖拱"),
        ("dragonfire", "dragonfire_twin_horns_grand", "巨龙之峰 · 黑曜双角巨拱"),
        ("club", "club_sakura_archtree_grand", "公会领地 · 樱花拱树"),
        ("faeforest", "faeforest_twin_moonshroom_grand", "妖精森林 · 双生荧光巨菇"),
        ("cursedvale", "cursedvale_lantern_arch_grand", "诅咒山谷 · 幽灵灯笼枯木拱"),
    ]
    lm_lookup = {(bk, lm["name"]): lm for bk, lst in bundle["landmarks"].items() for lm in lst}
    for bk, nm, zh in lm_samples:
        rec = lm_lookup[(bk, nm)]
        vox = buckets_to_vox_dict(rec)
        im = render_voxels_iso(vox, cutaway=False, max_width=400, max_height=340)
        sub = f"[{bk}] · 高{rec['height']}m · {len(vox)}体素"
        lm_panels.append((zh, sub, im))
        lm_html_cards.append((zh, sub, im))

    spawn_samples = [
        ("spawn_spires", "禁忌尖塔 · 朱红琉璃牌楼广场"),
        ("spawn_jurassic", "侏罗纪 · 骨角图腾迎宾圣殿"),
        ("spawn_tundra", "永冻界 · 冰棱极光传送广场"),
        ("spawn_neoncity", "霓虹都市 · 全息霓虹跃迁站"),
        ("spawn_faeforest", "妖精森林 · 巨菇林荫神殿"),
        ("spawn_dragonfire", "巨龙之峰 · 黑曜龙角圣坛"),
        ("spawn_candoria", "糖果王国 · 糖霜彩虹门广场"),
        ("spawn_drowned", "淹没海域 · 珊瑚灯塔港广场"),
        ("spawn_cursedvale", "诅咒山谷 · 哥特幽灵拱门"),
        ("spawn_club", "公会领地 · 白玉天穹花园"),
    ]
    spawn_panels = []
    for ss_id, zh in spawn_samples:
        rec = bundle["spawns"][ss_id]
        vox = buckets_to_vox_dict(rec)
        im = render_voxels_iso(vox, cutaway=False, max_width=420, max_height=340)
        sub = f"{rec['rx']*2+1}×{rec['rz']*2+1}m · 中心平坦r=11m · {len(vox)}体素"
        spawn_panels.append((zh, sub, im))
        sheet_1s_panels.append((zh, sub, im))

    sheet_1s = make_contact_sheet(sheet_1s_panels + lm_panels, cols=4, cell_w=420, cell_h=330)
    p_1s = os.path.join(PREVIEW_DIR, "02_dungeons_1star_spawns_landmarks.png")
    sheet_1s.save(p_1s)
    print("Saved:", p_1s)

    # --- 2. Generate REAL 5x5-Chunk Multi-Biome World Panoramas via ProceduralTerrainGenerator ---
    world_specs = [
        ("jurassic",       "侏罗纪丛林 (37031)",     "原始苔原 + 霸王龙化石圣殿 + 琥珀石柱与巨蕨", 240, 90),
        ("tundra",         "永冻界 (37030)",         "雪山冰棱阶地 + 极光冰晶王冠 + 冰川奇观", 240, 90),
        ("neoncity",       "霓虹都市 (37024)",       "阶梯矩阵街区 + 赛博双塔天桥 + 全息光环", 240, 90),
        ("faeforest",      "妖精森林 (37025)",       "碧翠苔原 + 月冠双菇圣殿 + 荧光奇树", 240, 90),
        ("dragonfire",     "巨龙之峰 (37022)",       "火山群岛熔岩海 + 黑曜龙颚祭坛 + 龙角地标", 240, 84),
        ("cursedvale",     "诅咒山谷 (37026)",       "暮紫荒谷酸液潭 + 哥特幽灵钟塔 + 绿焰枯木拱", 280, 84),
        ("spires",         "禁忌尖塔 (37028)",       "悬空浮岛钟乳云桥 + 喀斯特飞檐亭 + 圣殿广场", 240, 68),
        ("shadow",         "暗影竞技场 (37011)",     "黑曜永夜渊峡 + 蚀月大教堂 + 暗影圣殿", 240, 84),
        ("drowned",        "淹没海域 (37002)",       "群岛碧海深渊 + 珊瑚沉船灯塔 + 热带奇观", 460, 84),
        ("candoria",       "糖果王国 (37023)",       "粉彩威化蛋糕台地 + 糖霜城堡 + 巨型波板糖", 240, 84),
        ("club",           "公会领地 (37014)",       "白玉圣殿高地 + 苍穹柱廊圆亭 + 樱花亭", 360, 86),
        ("highlands",      "主冒险大陆 (37021)",     "八生态六边形大陆无缝拼接 + 高原古堡与遗迹", 240, 84),
    ]
    world_panels = []
    world_html_cards = []
    for bk, zh_name, zh_desc, probe_r, y_clip in world_specs:
        gen = wt.ProceduralTerrainGenerator(biome=bk)
        # Prefer custom showcase dungeons native to this biome so each panorama shows its signature build
        dngs = gen.get_dungeon_sites_near(0.0, 0.0, radius=float(probe_r + 120))
        dngs.sort(key=lambda d: (
            0 if (d.get("template_id", "") in dng_meta and d.get("template_id", "").startswith(bk))
            else (1 if d.get("template_id", "") in dng_meta else (2 if d.get("template_id", "").startswith(bk) else 3)),
            abs(math.hypot(d["cx"], d["cz"]) - 140.0),
        ))
        if dngs:
            tcx, tcz = wt.snap_chunk(dngs[0]["cx"]), wt.snap_chunk(dngs[0]["cz"])
            dng_lbl = str(dngs[0].get("template_id", "captured"))
        else:
            tcx, tcz = 0, 0
            dng_lbl = f"spawn_{bk}"
        # Render 5x5 chunks centered at (tcx, tcz) using REAL generate_kiwid_v23!
        cx_list = [tcx + dx for dx in (-32, -16, 0, 16, 32)]
        cz_list = [tcz + dz for dz in (-32, -16, 0, 16, 32)]
        vox_w, top_y, top_rgb = decode_kiwid_to_vox_and_top(gen, cx_list, cz_list, y_floor_clip=y_clip)
        iso_im = render_voxels_iso(vox_w, cutaway=False, step_x=1.8, step_z=0.9, step_y=2.0, max_width=520, max_height=380)
        map_im = render_topdown_map(top_y, top_rgb, sea_level=gen.local_sea_level())
        valid_y = top_y[top_y > 0]
        yr_str = f"Y={int(valid_y.min())}..{int(valid_y.max())}" if len(valid_y) else "SkyVoid"
        sub = f"{yr_str} · 地标/副本={dng_lbl[:28]}"
        world_panels.append((zh_name, sub, iso_im))
        world_html_cards.append((bk, zh_name, zh_desc, dng_lbl, yr_str, iso_im, map_im))

    sheet_worlds = make_contact_sheet(world_panels, cols=4, cell_w=440, cell_h=340)
    p_wr = os.path.join(PREVIEW_DIR, "03_world_maps_panoramas.png")
    sheet_worlds.save(p_wr)
    print("Saved:", p_wr)

    # --- 3. Write 3 Self-Contained Interactive HTML Showcase Visuals in ORCA_CHAT_SCRATCH_DIR ---
    # HTML 1: 3-Star Grand Dungeons + Before/After Matchbox Comparison
    cards_h1 = []
    for idx, (did, zh, desc, sz_str, rec, ext_im, cut_im) in enumerate(dng_3star_cards):
        ext_uri = img_to_webp_b64(ext_im, target_w=340, quality=78)
        cut_uri = img_to_webp_b64(cut_im, target_w=340, quality=78)
        biomes_s = ", ".join(rec["biomes"])
        cards_h1.append(f"""
<div class="card">
  <div class="card-top">
    <div>
      <div class="card-title">{html.escape(zh)}</div>
      <div class="card-sub">{html.escape(did)} · {html.escape(sz_str)}</div>
    </div>
    <div class="tabs">
      <button class="btn active" onclick="sw('c1_{idx}','ext',this)">3D外观</button>
      <button class="btn" onclick="sw('c1_{idx}','cut',this)">内部剖面</button>
    </div>
  </div>
  <div class="imgbox">
    <img id="c1_{idx}" src="{ext_uri}" data-ext="{ext_uri}" data-cut="{cut_uri}" alt="{html.escape(zh)}"/>
  </div>
  <div class="card-foot">
    <span class="pill">3★ 团队副本</span><span class="pill">{html.escape(biomes_s)}</span><span class="pill">Boss×1 / 守卫×{len(rec['guard_points'])}</span><br/>
    {html.escape(desc)}
  </div>
</div>""")

    old_ext_uri = img_to_webp_b64(old_box_ext, target_w=280, quality=76)
    old_cut_uri = img_to_webp_b64(old_box_cut, target_w=280, quality=76)
    html1 = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>{_BASE_HTML_CSS}</style></head><body>
<div class="hdr">
  <div>
    <h1>新设计 3★ 主题大型副本（全非火柴盒立体结构 · 支持外观/剖面切换）</h1>
    <p>基于官服 461 抓包体素语法（0x28 不可破砖石 / 0x30-0x38 自发光核 / mat=18 透明冰晶 / 拱肋飞檐），校验每层地板与3格净空</p>
  </div>
  <div><span class="pill">8 座全新 3★ 地牢</span><span class="pill">耗时 {bundle['build_ms']:.0f}ms</span></div>
</div>
<div class="ba-wrap">
  <div class="ba-box">
    <div style="font-size:12px;font-weight:700;margin-bottom:6px;color:var(--destructive,#f87171)">旧版后备方案（火柴盒对比：外观与切面）</div>
    <div style="display:flex;gap:8px;justify-content:center;align-items:center">
      <img src="{old_ext_uri}" style="max-width:48%"/>
      <img src="{old_cut_uri}" style="max-width:48%"/>
    </div>
  </div>
  <div class="ba-box" style="display:flex;flex-direction:column;justify-content:center;text-align:left;padding:12px 16px">
    <div style="font-size:13px;font-weight:700;margin-bottom:6px;color:var(--local-glow,#38bdf8)">新建筑设计规范（彻底告别火柴盒）</div>
    <div style="font-size:12px;line-height:1.55;color:var(--muted-foreground,#94a3b8)">
      • <b>外轮廓层次</b>：抛物线/哥特尖拱肋、外斜透明冰棱、悬空破碎光环、上翘飞檐瓦角、半沉帆船残骸<br/>
      • <b>内部动线（剖面标点）</b>：<b style="color:#ff465a">● 红点 Boss</b> / <b style="color:#ffc428">● 金点小 Boss</b> / <b style="color:#46dcff">● 蓝点守卫</b> + 1格步升阶梯与跳板（JumpPad）贯通地下密室与顶层王座
    </div>
  </div>
</div>
<div class="grid">{"".join(cards_h1)}</div>
<script>
function sw(id, mode, btn){{
  var img = document.getElementById(id);
  img.src = img.getAttribute('data-' + mode);
  var bs = btn.parentNode.querySelectorAll('.btn');
  for(var i=0;i<bs.length;i++) bs[i].classList.remove('active');
  btn.classList.add('active');
}}
</script></body></html>"""
    write_orca_html("trove-dungeons-3star-showcase.html", html1)

    # HTML 2: 7 New 1-Star Lairs + Spawn Sanctuaries & Biome Landmarks
    cards_h2_1s = []
    for idx, (did, zh, desc, sz_str, rec, ext_im, cut_im) in enumerate(dng_1star_cards):
        ext_uri = img_to_webp_b64(ext_im, target_w=300, quality=76)
        cut_uri = img_to_webp_b64(cut_im, target_w=300, quality=76)
        cards_h2_1s.append(f"""
<div class="card">
  <div class="card-top">
    <div><div class="card-title">{html.escape(zh)}</div><div class="card-sub">{html.escape(sz_str)}</div></div>
    <div class="tabs">
      <button class="btn active" onclick="sw('l1_{idx}','ext',this)">外观</button>
      <button class="btn" onclick="sw('l1_{idx}','cut',this)">剖面</button>
    </div>
  </div>
  <div class="imgbox"><img id="l1_{idx}" src="{ext_uri}" data-ext="{ext_uri}" data-cut="{cut_uri}"/></div>
  <div class="card-foot"><span class="pill">1★ 哨所</span><span class="pill">{html.escape(', '.join(rec['biomes']))}</span> {html.escape(desc)}</div>
</div>""")

    cards_h2_extras = []
    for zh, sub, im in (spawn_panels[:6] + lm_html_cards[:6]):
        uri = img_to_webp_b64(im, target_w=270, quality=74)
        cards_h2_extras.append(f"""
<div class="card">
  <div class="card-top"><div><div class="card-title">{html.escape(zh)}</div><div class="card-sub">{html.escape(sub)}</div></div></div>
  <div class="imgbox" style="min-height:160px"><img src="{uri}"/></div>
</div>""")

    html2 = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>{_BASE_HTML_CSS}</style></head><body>
<div class="hdr">
  <div>
    <h1>新设计 1★ 生态特色副本 · 出生点圣殿 · 地表奇观</h1>
    <p>为之前缺失本土副本/奇观的世界（侏罗纪、永冻、霓虹、妖精、巨龙、诅咒、尖塔、淹没海域、糖果、公会）量身定制</p>
  </div>
  <div><span class="pill">7 座 1★ 副本</span><span class="pill">10 生态出生圣殿</span><span class="pill">31 处地表奇观</span></div>
</div>
<h2 style="font-size:14px;margin:6px 0 8px">1★ 生态标志性副本（7 座 · 点击切换外观/剖面）</h2>
<div class="grid">{"".join(cards_h2_1s)}</div>
<h2 style="font-size:14px;margin:16px 0 8px">生态专属出生点圣殿 & 巨型地表奇观节选</h2>
<div class="grid">{"".join(cards_h2_extras)}</div>
<script>
function sw(id, mode, btn){{
  var img = document.getElementById(id);
  img.src = img.getAttribute('data-' + mode);
  var bs = btn.parentNode.querySelectorAll('.btn');
  for(var i=0;i<bs.length;i++) bs[i].classList.remove('active');
  btn.classList.add('active');
}}
</script></body></html>"""
    write_orca_html("trove-dungeons-1star-landmarks.html", html2)

    # HTML 3: 12-World Ecosystem Maps Showcase (real kiwid v23 chunks!)
    cards_h3 = []
    for idx, (bk, zh_name, zh_desc, dng_lbl, yr_str, iso_im, map_im) in enumerate(world_html_cards):
        iso_uri = img_to_webp_b64(iso_im, target_w=320, quality=76)
        map_uri = img_to_webp_b64(map_im, target_w=240, quality=80)
        cards_h3.append(f"""
<div class="card">
  <div class="card-top">
    <div><div class="card-title">{html.escape(zh_name)}</div><div class="card-sub">{html.escape(yr_str)} · 嵌入 {html.escape(dng_lbl[:24])}</div></div>
    <div class="tabs">
      <button class="btn active" onclick="sw('w_{idx}','iso',this)">3D地形</button>
      <button class="btn" onclick="sw('w_{idx}','map',this)">俯视高度</button>
    </div>
  </div>
  <div class="imgbox"><img id="w_{idx}" src="{iso_uri}" data-iso="{iso_uri}" data-map="{map_uri}"/></div>
  <div class="card-foot"><span class="pill">{html.escape(bk)}</span> {html.escape(zh_desc)}</div>
</div>""")

    html3 = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>{_BASE_HTML_CSS}</style></head><body>
<div class="hdr">
  <div>
    <h1>12 大世界真实体素地形全览（由服务端 kiwid v23 实块直接渲染）</h1>
    <p>每个画面均真实运行 ProceduralTerrainGenerator.generate_kiwid_v23 生成 5×5 区块（80×80m），融合抓包地貌与新副本</p>
  </div>
  <div><span class="pill">真实 5×5 区块实测</span><span class="pill">浮空群岛 / 熔岩海 / 渊海 / 大陆</span></div>
</div>
<div class="grid">{"".join(cards_h3)}</div>
<script>
function sw(id, mode, btn){{
  var img = document.getElementById(id);
  img.src = img.getAttribute('data-' + mode);
  var bs = btn.parentNode.querySelectorAll('.btn');
  for(var i=0;i<bs.length;i++) bs[i].classList.remove('active');
  btn.classList.add('active');
}}
</script></body></html>"""
    write_orca_html("trove-world-maps-showcase.html", html3)


if __name__ == "__main__":
    main()
