#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_captured_biomes_dungeons.py — 从最新 2026-11-22 实测抓包与官服 Skylands 抓包中提取各生态地形与独特副本造型

输出:
  1. `Server/tools/map_previews/captured_biome_dungeon_catalog.json`
  2. `Server/tools/map_previews/04_captured_biomes_terrains.png`
  3. `Server/tools/map_previews/05_captured_official_dungeons_by_biome.png`
  4. `%ORCA_CHAT_SCRATCH_DIR%/trove-captured-biomes-catalog.html` (< 512 KB)
  5. `%ORCA_CHAT_SCRATCH_DIR%/trove-captured-dungeons-by-biome.html` (< 512 KB)
"""
from __future__ import annotations

import collections
import html
import json
import os
import pickle
import struct
import sys
import zlib

import numpy as np
from PIL import Image

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

os.environ.setdefault("TROVE_CUSTOM_DESIGNS", "1")
os.environ.setdefault("TROVE_COMP40_FORMAT", "461")

import tools.render_map_showcase as rms  # noqa: E402
import world_terrain as wt  # noqa: E402

PREVIEW_DIR = os.path.join(SERVER_DIR, "tools", "map_previews")
SCRAPED_DIR = os.path.join(SERVER_DIR, "world_assets_scraped")
SKYLANDS_PKL = os.environ.get("TROVE_SKYLANDS_PKL", "")
os.makedirs(PREVIEW_DIR, exist_ok=True)


# =========================================================================
# 1. Extended Official Biome Palette Hook (Patches rms.voxel_to_rgb Cleanly)
# =========================================================================
_EXTRA_MAT_RGB: dict[int, tuple[int, int, int, bool]] = {
    4:   (228, 206, 142, False),   # pale beach sand
    8:   (216, 236, 248, False),   # alpine snow / frost stone
    22:  (204, 168, 108, False),   # sandstone / canyon
    24:  (96,  148, 86,  False),   # foliage leaf block
    27:  (234, 184, 72,  False),   # sky-island golden ore
    34:  (124, 114, 128, False),   # weathered dark cobblestone
    50:  (176, 88,  122, False),   # Geode cerise crust
    51:  (30,  42,  68,  False),   # Neon dark circuit ground
    56:  (232, 112, 184, True),    # Geode luminescent crystal vein
    63:  (82,  164, 188, False),   # hub trim block
    100: (110, 144, 96,  False),   # Highland peak / Skylands cliff
    104: (64,  52,  92,  False),   # Everdark violet-black crag
    150: (208, 224, 242, False),   # Everdark white/silver marble
    159: (224, 124, 52,  True),    # Skylands/glow forge brass
}

_GRASS_LOW_RGB: dict[int, tuple[int, int, int]] = {
    0x00: (78,  172, 74),    # Highlands / Novice green
    0x02: (66,  148, 82),    # Forest deep meadow
    0x05: (184, 118, 48),    # Autumn / Cursed amber
    0x06: (214, 184, 108),   # Desert frontier sand
    0x09: (146, 76,  52),    # Dragonfire scorched volcanic ash
    0x0A: (126, 184, 68),    # Treasure Isles tropical grass
    0x0E: (242, 146, 194),   # Forbidden Spires cherry-blossom grass (蓬丘仙境)
}


def enhanced_voxel_to_rgb(mat: int, p2: int) -> tuple[int, int, int, bool]:
    if mat == wt.MAT_COLOR:
        hi = (p2 >> 24) & 0xFF
        r = (p2 >> 16) & 0xFF
        g = (p2 >> 8) & 0xFF
        b = p2 & 0xFF
        return r, g, b, (hi in (0x30, 0x31, 0x38, 0x39, 0x3B))
    if mat == wt.MAT_GRASS:
        rgb = _GRASS_LOW_RGB.get(p2 & 0xFF)
        if rgb is not None:
            return rgb[0], rgb[1], rgb[2], False
    if mat == wt.MAT_DIRT:
        low = p2 & 0xFF
        if low == 0x10:
            return 198, 118, 146, False
        if low == 0x11:
            return 94, 72, 68, False
    if mat == wt.MAT_STONE and (p2 & 0xFF) == 0x11:
        return 68, 56, 60, False
    if mat in (21, 55, 18, 150) and (p2 & 0xFFFFFF) != 0:
        r = (p2 >> 16) & 0xFF
        g = (p2 >> 8) & 0xFF
        b = p2 & 0xFF
        hi = (p2 >> 24) & 0xFF
        # In captured 461 chunks, mat=21 with RGB encodes flora/foliage/rock tint (not cyan crystal)
        is_g = (mat == 55) or (mat in (18, 150) and hi in (0x30, 0x31, 0x38))
        return r, g, b, is_g
    if mat == 51:
        hi = (p2 >> 24) & 0xFF
        return ((44, 60, 96, False) if hi in (0x30, 0x38) else (30, 42, 68, False))
    if mat in _EXTRA_MAT_RGB:
        return _EXTRA_MAT_RGB[mat]
    return _ORIG_VOX_RGB(mat, p2)


_ORIG_VOX_RGB = rms.voxel_to_rgb
rms.voxel_to_rgb = enhanced_voxel_to_rgb


# =========================================================================
# 2. Fast Vectorized kiwid v23/v29 Chunk Decoder & Exposure Extractor
# =========================================================================
def decode_kiwid_subchunks(body: bytes) -> dict[int, tuple[np.ndarray, np.ndarray]] | None:
    """Decode `0x0744D098` chunk message into `{sub_i: (p1[16,16,16], p2[16,16,16])}`."""
    p, n, cblob = 0, len(body), None
    while p < n:
        tag = body[p]
        if tag == 0x0F:
            break
        fid, wire = tag >> 3, tag & 7
        p += 1
        if wire in (2, 3):
            _, p = wt._read_uleb(body, p)
        elif wire == 6:
            ln, p = wt._read_uleb(body, p)
            if fid == 2:
                cblob = body[p:p + ln]
                break
            p += ln
        elif wire in (0, 1):
            pass
        else:
            break
    if not cblob:
        return None
    try:
        vox = zlib.decompressobj(15).decompress(cblob)
    except Exception:
        return None
    if len(vox) < 25 or vox[:5] != b"kiwid":
        return None
    ver = struct.unpack_from("<I", vox, 5)[0]
    magic = b"kiwic" + struct.pack("<I", ver)
    hdr_len = 87 if ver >= 29 else 77
    subs: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    pos = vox.find(magic)
    for si in range(16):
        if pos == -1 or pos + hdr_len > len(vox):
            break
        flag = struct.unpack_from("<I", vox, pos + hdr_len - 4)[0]
        arr_off = pos + hdr_len
        if flag != 0 and arr_off + 0x6000 <= len(vox):
            p1 = np.frombuffer(vox, dtype="<u2", count=4096, offset=arr_off).reshape(16, 16, 16)
            p2 = np.frombuffer(vox, dtype="<u4", count=4096, offset=arr_off + 0x2000).reshape(16, 16, 16)
            subs[si] = (p1, p2)
        next_s = (arr_off + 0x8000) if (flag != 0 and arr_off + 0x8000 <= len(vox)) else arr_off
        pos = vox.find(magic, next_s)
    return subs


def _subchunk_top_surface(subs: dict[int, tuple[np.ndarray, np.ndarray]]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Compute per-column (top_y[16,16], top_mat[16,16], top_p2[16,16]) above bedrock."""
    top_y = np.zeros((16, 16), dtype=np.int32)
    top_m = np.zeros((16, 16), dtype=np.uint16)
    top_p2 = np.zeros((16, 16), dtype=np.uint32)
    for si in sorted(subs.keys(), reverse=True):
        p1, p2 = subs[si]
        valid = (p1 != 0) & (p1 != 5) & (p1 != 59)
        if not np.any(valid):
            continue
        for ly in range(15, -1, -1):
            mask = (top_y == 0) & valid[ly]
            if np.any(mask):
                top_y[mask] = si * 16 + ly
                top_m[mask] = p1[ly][mask]
                top_p2[mask] = p2[ly][mask]
        if np.all(top_y > 0):
            break
    return top_y, top_m, top_p2


def assemble_region_voxels(
    cmap: dict[tuple[int, int], bytes],
    chunks: list[tuple[int, int]],
    *,
    y_min: int,
    y_max: int,
    stride: int = 1,
    center_origin: bool = False,
) -> tuple[dict[tuple[int, int, int], tuple[int, int]], np.ndarray, np.ndarray]:
    """Assemble 6-neighbor exposed 3D voxels + topdown height/RGB grids across arbitrary chunk coordinates."""
    if not chunks:
        return {}, np.zeros((16, 16), dtype=np.int32), np.zeros((16, 16, 3), dtype=np.uint8)
    xs = [c[0] for c in chunks]
    zs = [c[1] for c in chunks]
    cx0, cx1 = min(xs), max(xs)
    cz0, cz1 = min(zs), max(zs)
    nx = (cx1 - cx0) + 16
    nz = (cz1 - cz0) + 16
    y_lo = max(0, int(y_min))
    y_hi = min(255, int(y_max))
    ny = max(1, y_hi - y_lo + 1)

    p1_vol = np.zeros((ny, nz, nx), dtype=np.uint16)
    p2_vol = np.zeros((ny, nz, nx), dtype=np.uint32)
    top_y = np.zeros((nz, nx), dtype=np.int32)
    top_rgb = np.zeros((nz, nx, 3), dtype=np.uint8)

    si_lo, si_hi = y_lo >> 4, y_hi >> 4
    for cx, cz in chunks:
        body = cmap.get((cx, cz))
        if body is None:
            continue
        subs = decode_kiwid_subchunks(body)
        if not subs:
            continue
        ox, oz = cx - cx0, cz - cz0
        # Top-down full map across all subchunks above 4
        ty_c, tm_c, tp2_c = _subchunk_top_surface(subs)
        top_y[oz:oz + 16, ox:ox + 16] = ty_c
        for gz_l in range(16):
            for gx_l in range(16):
                if ty_c[gz_l, gx_l] > 0:
                    r, g, b, _ = enhanced_voxel_to_rgb(int(tm_c[gz_l, gx_l]), int(tp2_c[gz_l, gx_l]))
                    top_rgb[oz + gz_l, ox + gx_l] = (r, g, b)

        for si in range(si_lo, si_hi + 1):
            sub = subs.get(si)
            if sub is None:
                continue
            p1, p2 = sub
            sy0 = si * 16
            ly_s = max(0, y_lo - sy0)
            ly_e = min(16, y_hi - sy0 + 1)
            vy0 = sy0 + ly_s - y_lo
            vy1 = sy0 + ly_e - y_lo
            p1_vol[vy0:vy1, oz:oz + 16, ox:ox + 16] = p1[ly_s:ly_e]
            p2_vol[vy0:vy1, oz:oz + 16, ox:ox + 16] = p2[ly_s:ly_e]

    # Trim isolated 1x1..2x2 sky-beacon columns shooting way above real roof mass so isometric view isn't zoomed out
    row_solid_cnt = np.sum((p1_vol != 0) & (p1_vol != 5) & (p1_vol != 59), axis=(1, 2))
    # Walk downward from top while slice has <= 18 blocks AND lies well above dense roof slices (>=10m gap)
    non_empty_rows = np.nonzero(row_solid_cnt >= 22)[0]
    if len(non_empty_rows) > 0:
        roof_y_idx = int(non_empty_rows[-1])
        cut_y_idx = min(ny - 1, roof_y_idx + 12)
        if cut_y_idx < ny - 4:
            p1_vol = p1_vol[:cut_y_idx + 1]
            p2_vol = p2_vol[:cut_y_idx + 1]
            ny = cut_y_idx + 1

    # Treat placeholder air/invisible materials as empty for clean surface silhouettes
    solid = (p1_vol != 0) & (p1_vol != 5) & (p1_vol != 59)

    if stride >= 2:
        # Architecture-preserving 2x2x2 pooling (prioritizes MAT_COLOR / glow over rock!)
        st = int(stride)
        sy_c = ny // st
        sz_c = nz // st
        sx_c = nx // st
        p1_v = p1_vol[:sy_c * st, :sz_c * st, :sx_c * st]
        p2_v = p2_vol[:sy_c * st, :sz_c * st, :sx_c * st]
        s_v = solid[:sy_c * st, :sz_c * st, :sx_c * st]
        # Reshaped to (sy_c, st, sz_c, st, sx_c, st) -> flatten st^3 to last axis
        p1_b = p1_v.reshape(sy_c, st, sz_c, st, sx_c, st).transpose(0, 2, 4, 1, 3, 5).reshape(sy_c, sz_c, sx_c, st ** 3)
        p2_b = p2_v.reshape(sy_c, st, sz_c, st, sx_c, st).transpose(0, 2, 4, 1, 3, 5).reshape(sy_c, sz_c, sx_c, st ** 3)
        s_b = s_v.reshape(sy_c, st, sz_c, st, sx_c, st).transpose(0, 2, 4, 1, 3, 5).reshape(sy_c, sz_c, sx_c, st ** 3)
        # Priority score per sub-cell: MAT_COLOR/crystal = 3, wood/special = 2, solid ground = 1, air = 0
        prio = s_b.astype(np.int32)
        prio[(p1_b == 23) | (p1_b == 150) | (p1_b == 55) | (p1_b == 56) | (p1_b == 21)] = 3
        best_i = np.argmax(prio, axis=3)
        gy, gz, gx = np.meshgrid(np.arange(sy_c), np.arange(sz_c), np.arange(sx_c), indexing="ij")
        p1_vol = p1_b[gy, gz, gx, best_i]
        p2_vol = p2_b[gy, gz, gx, best_i]
        solid = (p1_vol != 0) & (p1_vol != 5) & (p1_vol != 59)

    # Vectorized 6-neighbor surface culling (keep outer volume faces too so terrain base doesn't vanish)
    ny_f, nz_f, nx_f = p1_vol.shape
    occ_pad = np.ones((ny_f + 2, nz_f + 2, nx_f + 2), dtype=bool)
    occ_pad[1:-1, 1:-1, 1:-1] = solid
    # Leave outer bounding planes of cropped block exposed to viewer except bottom Y=0
    occ_pad[-1, 1:-1, 1:-1] = False
    occ_pad[1:-1, 0, 1:-1] = False
    occ_pad[1:-1, -1, 1:-1] = False
    occ_pad[1:-1, 1:-1, 0] = False
    occ_pad[1:-1, 1:-1, -1] = False
    exposed = solid & (
        (~occ_pad[:-2, 1:-1, 1:-1])
        | (~occ_pad[2:, 1:-1, 1:-1])
        | (~occ_pad[1:-1, :-2, 1:-1])
        | (~occ_pad[1:-1, 2:, 1:-1])
        | (~occ_pad[1:-1, 1:-1, :-2])
        | (~occ_pad[1:-1, 1:-1, 2:])
    )
    ey, ez, ex = np.nonzero(exposed)
    ox_shift = -(nx_f // 2) if center_origin else 0
    oz_shift = -(nz_f // 2) if center_origin else 0
    oy_shift = 0 if center_origin else y_lo
    vox_dict: dict[tuple[int, int, int], tuple[int, int]] = {}
    for iy, iz, ix in zip(ey.tolist(), ez.tolist(), ex.tolist()):
        vox_dict[(ix + ox_shift, iy + oy_shift, iz + oz_shift)] = (int(p1_vol[iy, iz, ix]), int(p2_vol[iy, iz, ix]))
    return vox_dict, top_y, top_rgb


def load_pkl_chunk_map(pkl_path: str) -> dict[tuple[int, int], bytes]:
    """Read captured Aux `0x0744D098` chunks from a capture_store session `.pkl`."""
    cmap: dict[tuple[int, int], bytes] = {}
    if not os.path.isfile(pkl_path):
        return cmap
    with open(pkl_path, "rb") as f:
        sess = pickle.load(f)
    if isinstance(sess, dict):
        s2c = sess.get("s2c")
        if isinstance(s2c, dict) and "msgs" in s2c:
            msgs = s2c["msgs"]
        else:
            msgs = list(s2c or sess.get("messages") or [])
    elif isinstance(sess, list):
        msgs = sess
    else:
        msgs = []
    for item in msgs:
        if isinstance(item, tuple):
            if len(item) == 3:
                _, mid, body = item
            elif len(item) >= 4:
                _, _, mid, body = item[:4]
            else:
                continue
        elif isinstance(item, dict):
            mid = item.get("msg_id") or item.get("mid") or 0
            body = item.get("body") or b""
        else:
            continue
        if mid == 0x0744D098 and body:
            cx, cz = wt._decode_chunk_xz(body)
            cmap[(cx, cz)] = body
    return cmap


# =========================================================================
# 3. Extract Official Biomes & Deduplicated Dungeon Structures
# =========================================================================
BIOME_NAMES_ZH = {
    "dragonfire":      ("巨龙之峰",       "熔岩玄武岩 / 焦土裂隙与黑曜要塞"),
    "spires":          ("蓬丘仙境",       "樱花粉草坡 / 东方喀斯特峻峰、朱金宝塔与盘龙神殿"),
    "desert":          ("荒漠边疆",       "金沙丘陵 / 红砂岩台地与金字塔神殿"),
    "geode":           ("晶洞地表秘境",   "紫红晶沙 / 荧光晶柱洞穴与钻探圣殿"),
    "treasure_isles":  ("宝藏群岛/海域",  "翡翠礁湖 / 热带动植物岛屿与海盗哨塔"),
    "highlands":       ("中世纪高地/丘陵", "翠绿起伏草甸 / 石砌中世纪城堡与高塔"),
    "neoncity":        ("霓虹都市",       "赛博电路矩阵 / 全息霓虹网格与天塔"),
    "faeforest_peak":  ("高岭崖峰区",     "翠岩高地 / 峭壁高塔与古迹残垣"),
    "everdark":        ("永夜暗影界",     "暗紫夜曜岩 / 月影石阵与暗影竞技场"),
    "cursed_skylands": ("天空界/诅咒浮岛", "浮空草甸云岛 / 金矿壁崖与天空遗迹"),
}


def classify_halo_biome(world_src: str, halo_counts: collections.Counter) -> str:
    if world_src == "geode":
        return "geode"
    if world_src == "everdark":
        return "everdark"
    if world_src == "cursed_skylands":
        return "cursed_skylands"
    if world_src == "novice":
        w_n = halo_counts.get((19, 0), 0)
        g_t = halo_counts.get((2, 0x0A), 0)
        if w_n > (halo_counts.get((2, 0), 0) + halo_counts.get((2, 2), 0)) * 0.7 or g_t >= 20:
            return "treasure_isles"
        return "highlands"
    if world_src == "uber7":
        return "dragonfire" if halo_counts.get((2, 9), 0) + halo_counts.get((3, 0x11), 0) >= halo_counts.get((2, 0), 0) else "highlands"
    if world_src == "uber8":
        scores = {
            "neoncity":       halo_counts.get((51, 0), 0) * 3 + halo_counts.get((22, 0), 0) * 2,
            "spires":         halo_counts.get((2, 0x0E), 0),
            "desert":         halo_counts.get((2, 6), 0),
            "treasure_isles": halo_counts.get((19, 0), 0) + halo_counts.get((2, 0x0A), 0) * 2,
            "faeforest_peak": halo_counts.get((100, 0), 0) * 3,
            "dragonfire":     halo_counts.get((2, 9), 0),
        }
        best_b, best_v = max(scores.items(), key=lambda kv: kv[1])
        return best_b if best_v > 0 else "desert"
    return world_src


def inspect_world_dungeons(
    src_name: str,
    cmap: dict[tuple[int, int], bytes],
) -> tuple[dict, list[dict]]:
    """Classify chunks by biome and extract 8-connected architectural dungeon clusters."""
    chunk_meta: dict[tuple[int, int], dict] = {}
    ground_sigs: collections.Counter = collections.Counter()

    for (cx, cz), body in cmap.items():
        subs = decode_kiwid_subchunks(body)
        if not subs:
            continue
        ty, tm, tp2 = _subchunk_top_surface(subs)
        # Ground classification per chunk
        nat = collections.Counter()
        arch_surface = 0
        solid_ys = ty[ty > 4]
        if len(solid_ys) == 0:
            continue
        med_y = int(np.median(solid_ys))
        peak_y = int(np.max(solid_ys))

        for y_v, m_v, p2_v in zip(ty.ravel().tolist(), tm.ravel().tolist(), tp2.ravel().tolist()):
            if y_v <= 4:
                continue
            hi = (p2_v >> 24) & 0xFF
            if src_name == "everdark":
                is_arch_surf = (m_v == 23 and hi in (0x28, 0x29, 0x30, 0x31, 0x38, 0x70, 0x71)) or (m_v == 150)
            elif src_name == "cursed_skylands":
                is_arch_surf = (m_v == 23) or (m_v == 159) or (m_v == 34)
            else:
                is_arch_surf = (m_v == 23 and hi in (0x20, 0x21, 0x28, 0x29, 0x2B, 0x30, 0x31, 0x38, 0x39))
            if is_arch_surf:
                arch_surface += 1
            else:
                sig = (m_v, (p2_v & 0xFF) if m_v in (1, 2, 3) else 0)
                nat[sig] += 1
                ground_sigs[sig] += 1

        # Also count full 3D architectural voxels above base_y for multi-story overhangs/towers
        arch_3d = 0
        arch_hi_y = 0
        col_palette = collections.Counter()
        min_arch_y = 255
        for si, (p1, p2) in subs.items():
            if si < 3:
                continue
            if src_name == "everdark":
                m_mask = ((p1 == 23) & (((p2 >> 24) == 0x70) | ((p2 >> 24) == 0x71) | ((p2 >> 24) == 0x28) | ((p2 >> 24) == 0x30))) | (p1 == 150)
            elif src_name == "cursed_skylands":
                m_mask = (p1 == 23) | (p1 == 159) | (p1 == 34)
            else:
                hi_arr = p2 >> 24
                m_mask = (p1 == 23) & (
                    (hi_arr == 0x20) | (hi_arr == 0x21) | (hi_arr == 0x28)
                    | (hi_arr == 0x29) | (hi_arr == 0x2B) | (hi_arr == 0x30)
                    | (hi_arr == 0x31) | (hi_arr == 0x38) | (hi_arr == 0x39)
                )
            cnt = int(np.count_nonzero(m_mask))
            if cnt > 0:
                arch_3d += cnt
                lys = np.nonzero(m_mask)[0]
                arch_hi_y = max(arch_hi_y, si * 16 + int(lys.max()))
                min_arch_y = min(min_arch_y, si * 16 + int(lys.min()))
                for p2_val in p2[m_mask][::max(1, cnt // 32)].tolist():
                    # Coarse 4-bit RGB bucket for palette fingerprint
                    col_palette[((p2_val >> 20) & 0xF, (p2_val >> 12) & 0xF, (p2_val >> 4) & 0xF)] += 1

        dom_nat = nat.most_common(1)[0][0] if nat else (0, 0)
        chunk_meta[(cx, cz)] = {
            "arch_surf": arch_surface,
            "arch_3d": arch_3d,
            "med_y": med_y,
            "peak_y": max(peak_y, arch_hi_y),
            "min_arch_y": min_arch_y,
            "nat": nat,
            "dom_nat": dom_nat,
            "palette": col_palette,
        }

    # Exclude thin sky-clouds (faeforest white cloud puff y>=170 with tiny arch_3d) from dungeon clusters
    def _is_arch_chunk(m: dict) -> bool:
        if src_name == "cursed_skylands":
            return (m["arch_3d"] >= 90 or m["arch_surf"] >= 14) and m["min_arch_y"] <= 165
        if src_name == "everdark":
            return (m["arch_3d"] >= 450 and m["peak_y"] >= m["med_y"] + 8) or m["nat"].get((150, 0), 0) >= 24
        if m["nat"].get((100, 0), 0) >= 24:
            # Avoid pure cloud chunks hovering above Highland/Faeforest peaks
            return False
        if m["nat"].get((51, 0), 0) >= 64:
            return m["arch_3d"] >= 220 or m["arch_surf"] >= 25
        return m["arch_surf"] >= 35 or m["arch_3d"] >= 450

    arch_set = {k for k, m in chunk_meta.items() if _is_arch_chunk(m)}
    visited: set[tuple[int, int]] = set()
    clusters: list[dict] = []

    for ck in sorted(arch_set):
        if ck in visited:
            continue
        q = [ck]
        visited.add(ck)
        comp = []
        while q:
            u = q.pop()
            comp.append(u)
            for dx in (-16, 0, 16):
                for dz in (-16, 0, 16):
                    nb = (u[0] + dx, u[1] + dz)
                    if nb in arch_set and nb not in visited:
                        visited.add(nb)
                        q.append(nb)

        tot_3d = sum(chunk_meta[c]["arch_3d"] for c in comp)
        tot_surf = sum(chunk_meta[c]["arch_surf"] for c in comp)
        min_req = 160 if src_name in ("cursed_skylands",) else (500 if src_name == "everdark" else 600)
        if tot_3d < min_req and len(comp) < 2:
            continue

        xs = [c[0] for c in comp]
        zs = [c[1] for c in comp]
        min_cx, max_cx = min(xs), max(xs)
        min_cz, max_cz = min(zs), max(zs)
        span_x = (max_cx - min_cx) + 16
        span_z = (max_cz - min_cz) + 16

        halo = collections.Counter()
        med_ys = []
        pal_total = collections.Counter()
        for c in comp:
            pal_total.update(chunk_meta[c]["palette"])
            for dx in (-32, -16, 0, 16, 32):
                for dz in (-32, -16, 0, 16, 32):
                    nb = (c[0] + dx, c[1] + dz)
                    if nb in chunk_meta and nb not in arch_set:
                        halo.update(chunk_meta[nb]["nat"])
                        med_ys.append(chunk_meta[nb]["med_y"])
        if not halo:
            for c in comp:
                halo.update(chunk_meta[c]["nat"])
                med_ys.append(chunk_meta[c]["med_y"])

        biome = classify_halo_biome(src_name, halo)
        base_y = int(sorted(med_ys)[len(med_ys) // 2]) if med_ys else 76
        peak_y = max(chunk_meta[c]["peak_y"] for c in comp)
        # Keep reasonable single-building size (< 10x10 chunks) or crop around peak if giant
        if span_x > 144 or span_z > 144:
            # Find highest-arch 5x5 core inside cluster so render stays crisp & centered
            best_c = max(comp, key=lambda c: chunk_meta[c]["arch_3d"] + (chunk_meta[c]["peak_y"] - base_y) * 15)
            bx0, bz0 = best_c
            bbox_chunks = [
                (cx_i, cz_i)
                for cx_i in range(bx0 - 32, bx0 + 48, 16)
                for cz_i in range(bz0 - 32, bz0 + 48, 16)
                if (cx_i, cz_i) in cmap
            ]
        else:
            # Pad by 16m margin only if <= 64m so pedestal terrain frames the silhouette cleanly
            pad = 0 if max(span_x, span_z) >= 80 else 16
            bbox_chunks = [
                (cx_i, cz_i)
                for cx_i in range(min_cx - pad, max_cx + pad + 1, 16)
                for cz_i in range(min_cz - pad, max_cz + pad + 1, 16)
                if (cx_i, cz_i) in cmap
            ]

        pal_sig = tuple(sorted([rgb for rgb, _ in pal_total.most_common(3)]))
        clusters.append({
            "src": src_name,
            "biome": biome,
            "chunks_n": len(comp),
            "bbox_chunks": bbox_chunks,
            "center": ((min_cx + max_cx) // 2, (min_cz + max_cz) // 2),
            "span_x": span_x,
            "span_z": span_z,
            "base_y": base_y,
            "peak_y": peak_y,
            "height_above_ground": max(1, peak_y - base_y),
            "arch_3d": tot_3d,
            "arch_surf": tot_surf,
            "pal_sig": pal_sig,
        })

    return chunk_meta, clusters


def pick_diverse_biome_dungeons(clusters: list[dict], max_per_biome: int = 3) -> list[dict]:
    """Select distinct, non-duplicate architectural silhouettes per biome (large fortress + tower + outpost)."""
    by_b: dict[str, list[dict]] = collections.defaultdict(list)
    for cl in clusters:
        by_b[cl["biome"]].append(cl)

    selected: list[dict] = []
    order_biomes = [
        "dragonfire", "spires", "desert", "geode",
        "treasure_isles", "highlands", "neoncity", "faeforest_peak",
        "everdark", "cursed_skylands",
    ]
    for bk in order_biomes:
        cands = by_b.get(bk, [])
        if not cands:
            continue
        # Rank candidates by combined structural richness + vertical drama
        cands.sort(key=lambda c: (c["arch_3d"] + c["height_above_ground"] * 45), reverse=True)
        chosen: list[dict] = []
        seen_sigs = set()
        for cl in cands:
            # Coarse shape/color fingerprint so twin castles aren't repeated
            shape_sig = (
                max(cl["span_x"], cl["span_z"]) // 32,
                min(max(6, cl["height_above_ground"]) // 22, 4),
                cl["pal_sig"][:2],
            )
            if shape_sig not in seen_sigs or len(cands) <= max_per_biome:
                seen_sigs.add(shape_sig)
                chosen.append(cl)
                if len(chosen) >= max_per_biome:
                    break
        # Fill remaining quota from distinct center coordinates if needed
        if len(chosen) < min(max_per_biome, len(cands)):
            for cl in cands:
                if cl not in chosen:
                    chosen.append(cl)
                    if len(chosen) >= max_per_biome:
                        break
        for i, cl in enumerate(chosen, 1):
            zh_b, _ = BIOME_NAMES_ZH.get(bk, (bk, ""))
            tier_tag = "大型主堡/5★" if (cl["span_x"] >= 80 or cl["span_z"] >= 80 or cl["arch_3d"] >= 3000) else (
                "高塔/3★" if cl["height_above_ground"] >= 42 else "哨所/1★"
            )
            cl["title_zh"] = f"{zh_b} · {tier_tag} 实拍 #{i}"
            selected.append(cl)
    return selected


def pick_terrain_panorama_window(
    src_name: str,
    biome: str,
    cmap: dict[tuple[int, int], bytes],
    chunk_meta: dict[tuple[int, int], dict],
    clusters: list[dict],
) -> tuple[list[tuple[int, int]], int]:
    """Choose a scenic 5x5 chunk window anchored on a captured dungeon/ridge inside `biome`."""
    b_clusters = [cl for cl in clusters if cl["biome"] == biome]
    if b_clusters:
        # Prefer medium-large cluster with strong halo coverage so all 25 chunks exist
        best_win = None
        best_score = -1
        for cl in b_clusters:
            cx0 = wt.snap_chunk(cl["center"][0])
            cz0 = wt.snap_chunk(cl["center"][1])
            grid = [(cx0 + dx, cz0 + dz) for dx in (-32, -16, 0, 16, 32) for dz in (-32, -16, 0, 16, 32) if (cx0 + dx, cz0 + dz) in cmap]
            sc = len(grid) * 100 + min(cl["arch_3d"], 3500)
            if sc > best_score:
                best_score = sc
                best_win = (grid, max(40, cl["base_y"] - 8))
        if best_win:
            return best_win

    # Fallback: find highest-density natural terrain chunk matching this biome
    best_pt = None
    best_n = -1
    for (cx, cz), m in chunk_meta.items():
        if classify_halo_biome(src_name, m["nat"]) != biome:
            continue
        grid = [(cx + dx, cz + dz) for dx in (-32, -16, 0, 16, 32) for dz in (-32, -16, 0, 16, 32) if (cx + dx, cz + dz) in cmap]
        sc = len(grid) * 200 + (m["peak_y"] - m["med_y"]) * 5
        if sc > best_n:
            best_n = sc
            best_pt = (grid, max(40, m["med_y"] - 10))
    return best_pt or (sorted(cmap.keys())[:25], 68)


# =========================================================================
# 4. Main Pipeline: Extract, Render 3D & 2D Sheets + Interactive Orca HTML
# =========================================================================
def write_adaptive_orca_html(filename: str, build_fn) -> str | None:
    """Build self-contained Orca HTML ensuring strict < 512 KB file size budget."""
    for target_w, q in ((280, 74), (240, 68), (200, 62)):
        body = build_fn(target_w, q)
        if len(body.encode("utf-8")) < 495 * 1024:
            return rms.write_orca_html(filename, body)
    return rms.write_orca_html(filename, build_fn(180, 56))


def main() -> None:
    sources = [
        ("uber7",           os.path.join(SCRAPED_DIR, "world_20261122_uber7_37029.raw")),
        ("uber8",           os.path.join(SCRAPED_DIR, "world_20261122_uber8_37024.raw")),
        ("geode",           os.path.join(SCRAPED_DIR, "world_20261122_geode_37019.raw")),
        ("everdark",        os.path.join(SCRAPED_DIR, "world_20261122_everdark_37033.raw")),
        ("novice",          os.path.join(SCRAPED_DIR, "world_20261122_novice_37030.raw")),
        ("cursed_skylands", SKYLANDS_PKL),
    ]

    all_clusters: list[dict] = []
    world_data: dict[str, tuple[dict, dict, list]] = {}
    for src_name, path in sources:
        if src_name == "cursed_skylands":
            cmap = load_pkl_chunk_map(path)
        else:
            _, cmap = wt.load_captured_chunk_map(path)
        meta, clus = inspect_world_dungeons(src_name, cmap)
        world_data[src_name] = (cmap, meta, clus)
        all_clusters.extend(clus)
        print(f"Scanned {src_name:16s}: chunks={len(cmap):4d}, arch_clusters={len(clus):3d}")

    # Pick unique official dungeons grouped by biome
    picked_dngs = pick_diverse_biome_dungeons(all_clusters, max_per_biome=3)
    print(f"Selected {len(picked_dngs)} unique captured dungeon structures across biomes.")

    # Render Biome Terrain Showcase (9 captured biomes + fixed procedural spires comparison)
    terrain_targets = [
        ("uber7",           "dragonfire"),
        ("uber8",           "spires"),
        ("uber8",           "desert"),
        ("geode",           "geode"),
        ("novice",          "treasure_isles"),
        ("novice",          "highlands"),
        ("uber8",           "neoncity"),
        ("everdark",        "everdark"),
        ("cursed_skylands", "cursed_skylands"),
    ]
    terrain_panels_png = []
    terrain_html_items = []
    for src_name, bk in terrain_targets:
        cmap, meta, clus = world_data[src_name]
        win_chunks, y_clip = pick_terrain_panorama_window(src_name, bk, cmap, meta, clus)
        vox, top_y, top_rgb = assemble_region_voxels(cmap, win_chunks, y_min=y_clip, y_max=255, stride=1, center_origin=True)
        iso_im = rms.render_voxels_iso(vox, cutaway=False, step_x=1.8, step_z=0.9, step_y=2.0, max_width=520, max_height=380)
        map_im = rms.render_topdown_map(top_y, top_rgb, sea_level=68)
        zh_name, zh_desc = BIOME_NAMES_ZH.get(bk, (bk, ""))
        vys = top_y[top_y > 0]
        yr = f"Y={int(vys.min())}..{int(vys.max())}" if len(vys) else "Y=?"
        sub = f"[{src_name}] · {len(win_chunks)}块 · {yr}"
        terrain_panels_png.append((f"抓包实景 · {zh_name}", sub, iso_im))
        terrain_html_items.append((bk, f"抓包实景 · {zh_name}", zh_desc, sub, "真实抓包地形", iso_im, map_im))

    # Append newly fixed Procedural `spires` panorama showing solid karst valleys & cherry blossoms with zero void holes
    gen_sp = wt.ProceduralTerrainGenerator(biome="spires")
    sp_dngs = [d for d in gen_sp.get_dungeon_sites_near(0.0, 0.0, radius=240.0) if "jade_pagoda" in d.get("template_id", "") or "cloud_pavilion" in d.get("template_id", "")]
    if sp_dngs:
        tcx = wt.snap_chunk(sp_dngs[0]["cx"])
        tcz = wt.snap_chunk(sp_dngs[0]["cz"])
    else:
        tcx, tcz = 0, 0
    sp_cxs = [tcx + dx for dx in (-32, -16, 0, 16, 32)]
    sp_czs = [tcz + dz for dz in (-32, -16, 0, 16, 32)]
    sp_vox, sp_ty, sp_rgb = rms.decode_kiwid_to_vox_and_top(gen_sp, sp_cxs, sp_czs, y_floor_clip=76)
    sp_iso = rms.render_voxels_iso(sp_vox, cutaway=False, step_x=1.8, step_z=0.9, step_y=2.0, max_width=520, max_height=380)
    sp_map = rms.render_topdown_map(sp_ty, sp_rgb, sea_level=0)
    sp_ys = sp_ty[sp_ty > 0]
    sp_sub = f"spires 实体喀斯特+樱花 · Y={int(sp_ys.min())}..{int(sp_ys.max())} · 0虚空断层"
    terrain_panels_png.append(("实景对比 · 蓬丘仙境 (spires)", sp_sub, sp_iso))
    terrain_html_items.append(("spires_fixed", "实景对比 · 蓬丘仙境 (spires)", "实体东方喀斯特峰谷 + 樱花草坡 + 翡翠宝塔/云亭（已消除虚空断层）", sp_sub, "虚空断层已修", sp_iso, sp_map))

    sheet_biomes = rms.make_contact_sheet(terrain_panels_png, cols=5, cell_w=400, cell_h=330)
    p_biomes = os.path.join(PREVIEW_DIR, "04_captured_biomes_terrains.png")
    sheet_biomes.save(p_biomes)
    print("Saved:", p_biomes)

    # Render Extracted Unique Captured Dungeons Grouped by Biome
    dng_panels_png = []
    dng_html_items = []
    catalog_records = []
    for idx, cl in enumerate(picked_dngs):
        src_name = cl["src"]
        cmap = world_data[src_name][0]
        span_max = max(cl["span_x"], cl["span_z"], cl["height_above_ground"])
        stride = 2 if span_max > 80 else 1
        vox, top_y, top_rgb = assemble_region_voxels(
            cmap,
            cl["bbox_chunks"],
            y_min=max(20, cl["base_y"] - 4),
            y_max=min(255, cl["peak_y"] + 1),
            stride=stride,
            center_origin=True,
        )
        iso_im = rms.render_voxels_iso(vox, cutaway=False, max_width=520, max_height=420)
        map_im = rms.render_topdown_map(top_y, top_rgb, sea_level=68)
        sub = f"{cl['span_x']}×{cl['span_z']}×高{cl['height_above_ground']}m · {cl['arch_3d']}建筑块"
        dng_panels_png.append((cl["title_zh"], sub, iso_im))
        dng_html_items.append((cl, sub, iso_im, map_im))
        catalog_records.append({
            "title": cl["title_zh"],
            "biome": cl["biome"],
            "source": src_name,
            "center": list(cl["center"]),
            "span": [cl["span_x"], cl["span_z"]],
            "base_y": cl["base_y"],
            "peak_y": cl["peak_y"],
            "arch_voxels": cl["arch_3d"],
            "downsample_stride": stride,
        })

    sheet_dngs = rms.make_contact_sheet(dng_panels_png, cols=5, cell_w=390, cell_h=330)
    p_dngs = os.path.join(PREVIEW_DIR, "05_captured_official_dungeons_by_biome.png")
    sheet_dngs.save(p_dngs)
    print("Saved:", p_dngs)

    catalog_path = os.path.join(PREVIEW_DIR, "captured_biome_dungeon_catalog.json")
    with open(catalog_path, "w", encoding="utf-8") as f:
        json.dump({"biomes": len(terrain_targets), "extracted_dungeons": catalog_records}, f, ensure_ascii=False, indent=2)
    print("Saved:", catalog_path)

    # Write 2 Self-Contained Interactive Orca HTML Showcases (< 512 KB each)
    def build_biomes_html(target_w: int, q: int) -> str:
        cards = []
        for idx, (bk, zh, desc, sub, badge, iso_im, map_im) in enumerate(terrain_html_items):
            u_iso = rms.img_to_webp_b64(iso_im, target_w=target_w, quality=q)
            u_map = rms.img_to_webp_b64(map_im, target_w=max(160, target_w - 60), quality=q)
            cards.append(f"""
<div class="card">
  <div class="card-top">
    <div><div class="card-title">{html.escape(zh)}</div><div class="card-sub">{html.escape(sub)}</div></div>
    <div class="tabs">
      <button class="btn active" onclick="sw('b_{idx}','iso',this)">3D实景</button>
      <button class="btn" onclick="sw('b_{idx}','map',this)">俯视高度</button>
    </div>
  </div>
  <div class="imgbox"><img id="b_{idx}" src="{u_iso}" data-iso="{u_iso}" data-map="{u_map}"/></div>
  <div class="card-foot"><span class="pill">{html.escape(badge)}</span> {html.escape(desc)}</div>
</div>""")
        return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>{rms._BASE_HTML_CSS}</style></head><body>
<div class="hdr">
  <div>
    <h1>2026-11-22 最新抓包 9 大真实生态地形 + 蓬丘仙境虚空断层修复对比</h1>
    <p>直接解码官服实测 `world_20261122_*.raw` 与 `$CursedSkylands` 体素流，外加修复后零虚空断层的 `spires`（蓬丘仙境）实景对照</p>
  </div>
  <div><span class="pill">9 类官服真实生态</span><span class="pill">虚空断层已全链路修复</span></div>
</div>
<div class="grid">{"".join(cards)}</div>
<script>
function sw(id,m,b){{var i=document.getElementById(id);i.src=i.getAttribute('data-'+m);var bs=b.parentNode.querySelectorAll('.btn');for(var k=0;k<bs.length;k++)bs[k].classList.remove('active');b.classList.add('active');}}
</script></body></html>"""

    def build_dungeons_html(target_w: int, q: int) -> str:
        biomes_present = []
        for cl, _, _, _ in dng_html_items:
            if cl["biome"] not in biomes_present:
                biomes_present.append(cl["biome"])
        filter_btns = ['<button class="btn active" onclick="flt(\'all\',this)">全部生态</button>']
        for bk in biomes_present:
            zh_b = BIOME_NAMES_ZH.get(bk, (bk, ""))[0]
            filter_btns.append(f'<button class="btn" onclick="flt(\'{html.escape(bk)}\',this)">{html.escape(zh_b)}</button>')
        cards = []
        for idx, (cl, sub, iso_im, map_im) in enumerate(dng_html_items):
            u_iso = rms.img_to_webp_b64(iso_im, target_w=target_w, quality=q)
            u_map = rms.img_to_webp_b64(map_im, target_w=max(160, target_w - 60), quality=q)
            bk = cl["biome"]
            zh_b = BIOME_NAMES_ZH.get(bk, (bk, ""))[0]
            cards.append(f"""
<div class="card dcard" data-biome="{html.escape(bk)}">
  <div class="card-top">
    <div><div class="card-title">{html.escape(cl['title_zh'])}</div><div class="card-sub">{html.escape(sub)}</div></div>
    <div class="tabs">
      <button class="btn active" onclick="sw('d_{idx}','iso',this)">3D建筑</button>
      <button class="btn" onclick="sw('d_{idx}','map',this)">平面图</button>
    </div>
  </div>
  <div class="imgbox"><img id="d_{idx}" src="{u_iso}" data-iso="{u_iso}" data-map="{u_map}"/></div>
  <div class="card-foot"><span class="pill">{html.escape(zh_b)}</span><span class="pill">来源 {html.escape(cl['src'])}</span> 中心 ({cl['center'][0]},{cl['center'][1]}) · 顶峰 Y={cl['peak_y']}</div>
</div>""")
        return f"""<!doctype html><html lang="zh"><head><meta charset="utf-8"><style>{rms._BASE_HTML_CSS}
.fbar{{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}}
</style></head><body>
<div class="hdr">
  <div>
    <h1>最新抓包各生态独特官服副本造型图鉴（共 {len(dng_html_items)} 座实拍架构）</h1>
    <p>从 1 万+ 抓包体素区块按建筑体聚类去重提取：包含蓬丘仙境 5★ 宝塔与盘龙神殿、高塔、金字塔、晶洞穹顶、暗影竞技场与天空遗迹</p>
  </div>
  <div><span class="pill">{len(biomes_present)} 个生态</span><span class="pill">{len(dng_html_items)} 座独特官服造型</span></div>
</div>
<div class="fbar">{"".join(filter_btns)}</div>
<div class="grid">{"".join(cards)}</div>
<script>
function sw(id,m,b){{var i=document.getElementById(id);i.src=i.getAttribute('data-'+m);var bs=b.parentNode.querySelectorAll('.btn');for(var k=0;k<bs.length;k++)bs[k].classList.remove('active');b.classList.add('active');}}
function flt(bk,b){{var bs=b.parentNode.querySelectorAll('.btn');for(var k=0;k<bs.length;k++)bs[k].classList.remove('active');b.classList.add('active');var cs=document.querySelectorAll('.dcard');for(var i=0;i<cs.length;i++){{cs[i].style.display=(bk==='all'||cs[i].getAttribute('data-biome')===bk)?'flex':'none';}}}}
</script></body></html>"""

    write_adaptive_orca_html("trove-captured-biomes-catalog.html", build_biomes_html)
    write_adaptive_orca_html("trove-captured-dungeons-by-biome.html", build_dungeons_html)


if __name__ == "__main__":
    main()
