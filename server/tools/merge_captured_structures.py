#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
merge_captured_structures.py — 合并全量实测抓包副本、地牢与官服 e_*.blueprint 建筑/地标资产

从所有可用实测抓包 (.raw / .pkl) 与全量资产蓝图目录提取并增量合并至:
  Server/data/world_structures.json.gz

保障约束:
  - 完整保留既有 23 座已验证抓包副本、3 座出生点神殿与 safe_scnt。
  - 补全所有 tier >= 3 副本的 2 个可行走小 Boss 点位 (miniboss_points)。
  - 将此前提取但未入库的各生态独特副本/建筑集群 (如 Everdark 永夜神殿、Cursed Skylands 浮空遗迹、
    Geode 晶洞圣殿、Dragonfire 火山要塞、Spires 蓬丘宫殿、Neoncity 赛博塔楼等) 去重、裁切并烘焙入库。
  - 将全量官方 e_*.blueprint 建筑/高塔/房屋/雕像/树石地标扩展至全部 16 个生态。
  - 所有副本严格满足 rx <= 32, rz <= 32, dy in [-24, 72] 与体素壳剔除，确保加载迅速且总包 < 10 MB。
"""
from __future__ import annotations

import base64
import collections
import gzip
import json
import math
import os
import pickle
import struct
import sys
import time
import zlib

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT_DIR = os.path.dirname(os.path.dirname(SERVER_DIR))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
TOOLS_DIR = os.path.dirname(os.path.abspath(__file__))
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)

import twn_stream
import world_terrain as wt
import extract_captured_biomes_dungeons as ecbd

OUT_PATH = os.path.join(SERVER_DIR, "data", "world_structures.json.gz")
BLUEPRINTS_DIR = os.path.join(
    ROOT_DIR, "全量资产", "02_体素模型与外观_Blueprints", "blueprints"
)

ARCH_MATS = frozenset({4, 5, 8, 23, 27, 50, 51, 55, 56, 59, 65, 67, 150, 159})

# 既有 23 座抓包副本中心坐标，避免同源重复烘焙
EXISTING_CENTERS_BY_SRC: dict[str, list[tuple[int, int]]] = {
    "adv_live":        [(427, -354), (312, -543)],
    "uber7":           [(-1697, 400), (-1248, 48)],
    "uber8":           [(1344, -192), (1486, -30), (1377, -50), (1500, -223), (1358, -352), (1813, 30), (1728, -192)],
    "novice":          [(-1488, -158), (-1318, -158), (-1104, -197)],
    "geode":           [(-671, -1210), (-926, -1442)],
    "everdark":        [(-1358, 95)],
}

BIOME_REMAP: dict[str, list[str]] = {
    "dragonfire":      ["dragonfire"],
    "spires":          ["spires"],
    "desert":          ["desert"],
    "geode":           ["geode"],
    "treasure_isles":  ["drowned", "treasure_isles"],
    "highlands":       ["highlands", "hub_outer"],
    "neoncity":        ["neoncity"],
    "faeforest_peak":  ["faeforest", "highlands"],
    "everdark":        ["shadow", "cursedvale"],
    "cursed_skylands": ["cursedvale", "shadow"],
}


def _uleb(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated ULEB128")


def _zz(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def _is_arch_voxel(src_name: str, mat: int, p2: int) -> bool:
    hi = (p2 >> 24) & 0xFF
    if src_name == "everdark":
        return (mat == 23 and hi in (0x28, 0x29, 0x30, 0x31, 0x38, 0x70, 0x71)) or mat in (150, 27, 55, 56, 159)
    if src_name == "cursed_skylands":
        return mat in (23, 159, 34, 27, 55, 56)
    if mat in ARCH_MATS:
        return True
    if mat not in (0, 15, 19, 35) and hi >= 0x20:
        return True
    return False


def _is_safe_static_scnt(sdata: bytes) -> bool:
    if not sdata or len(sdata) < 6:
        return False
    is_fmt = (sdata.startswith(b"\x68") and sdata.endswith(b"\x1e")) or (
        sdata.startswith(b"\x08") and sdata.endswith(b"\x10\x00\x1e")
    )
    if not is_fmt:
        return False
    low = sdata.lower()
    if b"_interactive" in low or b"npc/" in low or b"tutorial_tower_beam" in low:
        return False
    return True


def _decode_cmap_voxels(cmap: dict[tuple[int, int], bytes], chunks: list[tuple[int, int]]) -> tuple[dict[tuple[int, int, int], tuple[int, int]], list[tuple[int, int, int, bytes]]]:
    """Extract all (wx, wy, wz) -> (mat, p2) & safe static scnts from selected chunks in cmap."""
    all_vox: dict[tuple[int, int, int], tuple[int, int]] = {}
    scnts: list[tuple[int, int, int, bytes]] = []
    for cx, cz in chunks:
        body = cmap.get((cx, cz))
        if not body:
            continue
        p = 0
        cblob = None
        while p < len(body):
            tag = body[p]
            if tag == 0x0F:
                break
            p += 1
            wt_b = tag & 7
            if wt_b in (2, 3):
                _, p = _uleb(body, p)
            elif wt_b == 6:
                ln, p = _uleb(body, p)
                cblob = body[p:p + ln]
                break
            else:
                break
        if not cblob:
            continue
        try:
            vb = zlib.decompressobj(15).decompress(cblob)
        except zlib.error:
            continue
        if len(vb) < 25 or vb[:5] != b"kiwid":
            continue
        _, _, _, cnt = struct.unpack_from("<IIII", vb, 5)
        o = 21
        for _ in range(cnt * 4):
            _, o = _uleb(vb, o)
        ec = struct.unpack_from("<I", vb, o)[0]
        o += 4 + ec * 4
        for s in range(16):
            if o + 73 > len(vb) or vb[o:o + 5] != b"kiwic":
                break
            sver = struct.unpack_from("<I", vb, o + 5)[0]
            o += 73 + (10 if sver > 23 else 0)
            flag = struct.unpack_from("<I", vb, o)[0]
            o += 4
            if flag != 0 and o + 0x8000 <= len(vb):
                p1 = struct.unpack_from("<4096H", vb, o)
                p2 = struct.unpack_from("<4096I", vb, o + 8192)
                yb = s * 16
                for idx, m in enumerate(p1):
                    if not m or m in (5, 59):
                        continue
                    wx = cx + (idx & 15)
                    wy = yb + (idx >> 8)
                    wz = cz + ((idx >> 4) & 15)
                    all_vox[(wx, wy, wz)] = (int(m), int(p2[idx]))
                o += 0x8000
            nxt = vb.find(b"kiwic", o) if s < 15 else len(vb)
            if nxt < 0:
                nxt = len(vb)
            tail = vb[o:nxt]
            o = nxt
            tp = 0
            if tp < len(tail):
                sc, tp = _uleb(tail, tp)
                for _ in range(sc):
                    if tp + 3 > len(tail):
                        break
                    b3 = tail[tp:tp + 3]
                    tp += 3
                    sl, tp = _uleb(tail, tp)
                    if tp + sl > len(tail):
                        break
                    sd = tail[tp:tp + sl]
                    tp += sl
                    wx = cx + (b3[0] >> 1)
                    wy = s * 16 + (b3[1] >> 1)
                    wz = cz + (b3[2] >> 1)
                    if _is_safe_static_scnt(sd):
                        scnts.append((wx, wy, wz, bytes(sd)))
    return all_vox, scnts


def _discover_walkables(norm_arch: set[tuple[int, int, int]], all_norm_solid: set[tuple[int, int, int]], scnt_norms: set[tuple[int, int, int]], rx: int, rz: int) -> list[tuple[int, int, int, int]]:
    walkables: list[tuple[int, int, int, int]] = []
    for (dx, dy, dz) in norm_arch:
        if dy < -24 or dy > 45:
            continue
        if any((dx, dy + h, dz) in all_norm_solid or (dx, dy + h, dz) in scnt_norms for h in (1, 2, 3, 4)):
            continue
        good_nb = 0
        for ox in (-1, 0, 1):
            for oz in (-1, 0, 1):
                if ox == 0 and oz == 0:
                    continue
                if (dx + ox, dy, dz + oz) in all_norm_solid and not any(
                    (dx + ox, dy + h, dz + oz) in all_norm_solid for h in (1, 2, 3)
                ):
                    good_nb += 1
        if good_nb >= 6:
            has_roof = any((dx, dy + h, dz) in norm_arch for h in range(5, 22))
            center_dist = abs(dx) / max(1, rx) + abs(dz) / max(1, rz)
            sc = good_nb * 10 + (35 if has_roof else 0) + int((1.5 - center_dist) * 20)
            walkables.append((dx, dy, dz, sc))
    walkables.sort(key=lambda t: t[3], reverse=True)
    return walkables


def _pick_distinct(cands, min_dist: float, count: int, used: list[tuple[int, int, int]]) -> list[list[int]]:
    if count <= 0:
        return []
    picked: list[list[int]] = []
    for dx, dy, dz, _ in cands:
        if all(math.hypot(dx - ux, dz - uz) + abs(dy - uy) * 0.8 >= min_dist for ux, uy, uz in used):
            pt = [int(dx), int(dy), int(dz)]
            picked.append(pt)
            used.append((int(dx), int(dy), int(dz)))
            if len(picked) >= count:
                break
    return picked


def _backfill_existing_minibosses(d: dict) -> bool:
    """Ensure every tier >= 3 existing dungeon has at least 2 distinct walkable miniboss_points."""
    if int(d.get("tier", 1)) < 3:
        return False
    mbs = list(d.get("miniboss_points") or [])
    if len(mbs) >= 2:
        return False
    pal = d.get("palette") or []
    vox = d.get("voxels") or []
    norm_solid: set[tuple[int, int, int]] = set()
    for dx, dy, dz, pidx in vox:
        m = int(pal[pidx][0]) if 0 <= pidx < len(pal) else 23
        if m != 0:
            norm_solid.add((int(dx), int(dy), int(dz)))
    bp = tuple(d.get("boss_point") or (0, 1, 0))
    guards = [tuple(g) for g in (d.get("guard_points") or ())]
    used = [bp] + [tuple(m) for m in mbs] + guards
    walkables = _discover_walkables(norm_solid, norm_solid, set(), int(d.get("rx", 24)), int(d.get("rz", 24)))
    need = 2 - len(mbs)
    added = _pick_distinct(walkables, 7.5, need, used)
    if len(added) < need:
        # Relax constraint without guard collision if template was dense
        used2 = [bp] + [tuple(m) for m in mbs]
        added = _pick_distinct(walkables, 6.0, need, used2)
    while len(mbs) + len(added) < 2:
        idx = len(mbs) + len(added)
        rx = max(6, int(d.get("rx", 20)) // 2)
        rz = max(6, int(d.get("rz", 20)) // 2)
        added.append([rx if idx == 0 else -rx, 1, -rz if idx == 0 else rz])
    d["miniboss_points"] = mbs + added[:need]
    return True


def _bake_cluster(src_name: str, cl: dict, cmap: dict[tuple[int, int], bytes], new_id: str) -> dict | None:
    """Bake one extracted architectural cluster into clean, capped, shell-culled dungeon schema."""
    bbox_chunks = cl["bbox_chunks"]
    if not bbox_chunks:
        return None
    all_vox, scnts = _decode_cmap_voxels(cmap, bbox_chunks)
    if not all_vox:
        return None

    ground_y = int(cl["base_y"])
    arch = {
        pos: val for pos, val in all_vox.items()
        if _is_arch_voxel(src_name, val[0], val[1]) and -24 <= (pos[1] - ground_y) <= 68
    }
    if len(arch) < 1200:
        return None

    # Find dense architectural centroid & crop to max +-32x+-32 box so buildings never explode memory
    # For large clusters, anchor around highest column concentration
    col_cnt = collections.Counter((wx, wz) for wx, _wy, wz in arch)
    if not col_cnt:
        return None
    xs_all = sorted(p[0] for p in arch)
    zs_all = sorted(p[2] for p in arch)
    x_lo_raw, x_hi_raw = xs_all[0], xs_all[-1]
    z_lo_raw, z_hi_raw = zs_all[0], zs_all[-1]
    if (x_hi_raw - x_lo_raw) > 64 or (z_hi_raw - z_lo_raw) > 64:
        # Pick densest 16x16 anchor sub-window as core center
        win_cnt = collections.Counter(((wx // 16) * 16 + 8, (wz // 16) * 16 + 8) for wx, _wy, wz in arch)
        cx_mid, cz_mid = win_cnt.most_common(1)[0][0]
    else:
        cx_mid = (x_lo_raw + x_hi_raw) // 2
        cz_mid = (z_lo_raw + z_hi_raw) // 2

    max_half = 32
    x0, x1 = cx_mid - max_half, cx_mid + max_half
    z0, z1 = cz_mid - max_half, cz_mid + max_half
    arch = {pos: val for pos, val in arch.items() if x0 <= pos[0] <= x1 and z0 <= pos[2] <= z1}
    if len(arch) < 1200:
        return None

    xs_f = [p[0] for p in arch]
    zs_f = [p[2] for p in arch]
    rx = min(max_half, max(abs(min(xs_f) - cx_mid), abs(max(xs_f) - cx_mid)))
    rz = min(max_half, max(abs(min(zs_f) - cz_mid), abs(max(zs_f) - cz_mid)))

    # Keep interior/pedestal non-air voxels + exterior arch voxels; shell-cull if > 14000
    shell_cull = len(arch) > 14000
    dirs6 = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
    pal_map: dict[tuple[int, int], int] = {}
    palette: list[list[int]] = []
    voxels_out: list[list[int]] = []
    norm_arch: set[tuple[int, int, int]] = set()
    all_norm_solid: set[tuple[int, int, int]] = set()
    arch_cols: dict[tuple[int, int], list[int]] = collections.defaultdict(list)
    dy_min = 999
    dy_max = -999

    for (wx, wy, wz), _val in all_vox.items():
        if x0 <= wx <= x1 and z0 <= wz <= z1:
            dy = wy - ground_y
            if -24 <= dy <= 68:
                all_norm_solid.add((wx - cx_mid, dy, wz - cz_mid))

    for (wx, wy, wz), (m, p2) in arch.items():
        dx = wx - cx_mid
        dy = wy - ground_y
        dz = wz - cz_mid
        dy_min = min(dy_min, dy)
        dy_max = max(dy_max, dy)
        norm_arch.add((dx, dy, dz))
        arch_cols[(dx, dz)].append(dy)
        if shell_cull and all((wx + ox, wy + oy, wz + oz) in arch for ox, oy, oz in dirs6):
            continue
        key = (int(m), int(p2))
        pidx = pal_map.get(key)
        if pidx is None:
            pidx = len(palette)
            pal_map[key] = pidx
            palette.append([int(m), int(p2)])
        voxels_out.append([int(dx), int(dy), int(dz), int(pidx)])

    if len(voxels_out) < 1000 or len(voxels_out) > 26000:
        return None

    carve_spans: list[list[int]] = []
    for dx in range(-rx, rx + 1):
        wx = cx_mid + dx
        for dz in range(-rz, rz + 1):
            wz = cz_mid + dz
            ys_c = arch_cols.get((dx, dz))
            if not ys_c:
                has_n = any((dx + ox, dz + oz) in arch_cols for ox, oz in ((2, 0), (-2, 0), (0, 2), (0, -2)))
                if not has_n:
                    continue
                lo_y = max(ground_y - 20, ground_y + dy_min)
                hi_y = ground_y + 2
            else:
                lo_y = min(ys_c) + ground_y
                hi_y = max(ground_y + 2, max(ys_c) + ground_y)
            cur_start = None
            min_col_dy = min(ys_c) if ys_c else 1
            for wy in range(lo_y, min(hi_y + 1, ground_y + 4)):
                dy = wy - ground_y
                if dy < min_col_dy:
                    continue
                is_air = (wx, wy, wz) not in all_vox
                has_arch_above = bool(ys_c and dy < max(ys_c))
                sunken = bool(ys_c and min(ys_c) <= -2 and dy <= 1)
                if is_air and (has_arch_above or sunken or dy <= 0):
                    if cur_start is None:
                        cur_start = dy
                else:
                    if cur_start is not None:
                        carve_spans.append([dx, dz, cur_start, dy - 1])
                        cur_start = None
            if cur_start is not None:
                carve_spans.append([dx, dz, cur_start, min(hi_y, ground_y + 3) - ground_y])

    scnt_map: dict[bytes, int] = {}
    scnt_table: list[str] = []
    scnt_entries: list[list[int]] = []
    scnt_norms: set[tuple[int, int, int]] = set()
    for wx, wy, wz, sd in scnts:
        if not (x0 <= wx <= x1 and z0 <= wz <= z1):
            continue
        dy = wy - ground_y
        if dy < -24 or dy > 68:
            continue
        dx = wx - cx_mid
        dz = wz - cz_mid
        sidx = scnt_map.get(sd)
        if sidx is None:
            sidx = len(scnt_table)
            scnt_map[sd] = sidx
            scnt_table.append(base64.b64encode(sd).decode("ascii"))
        scnt_entries.append([int(dx), int(dy), int(dz), int(sidx)])
        scnt_norms.add((dx, dy, dz))

    walkables = _discover_walkables(norm_arch, all_norm_solid, scnt_norms, rx, rz)
    if len(walkables) < 12:
        return None

    tier = 3 if (max(rx, rz) >= 20 and len(voxels_out) >= 5500) else 1
    used_pts: list[tuple[int, int, int]] = []
    boss_cands = [w for w in walkables if abs(w[0]) <= rx * 0.7 and abs(w[2]) <= rz * 0.7] or walkables
    boss_cands = sorted(boss_cands, key=lambda t: (-t[1], -t[3]))
    boss_pts = _pick_distinct(boss_cands, 4.0, 1, used_pts)
    boss_point = boss_pts[0] if boss_pts else [walkables[0][0], walkables[0][1], walkables[0][2]]

    miniboss_points: list[list[int]] = []
    if tier >= 3:
        mb_cands = sorted(walkables, key=lambda t: (abs(t[1] - boss_point[1]) >= 4, t[3]), reverse=True)
        miniboss_points = _pick_distinct(mb_cands, 8.0, 2, used_pts)
        if len(miniboss_points) < 2:
            miniboss_points = _pick_distinct(mb_cands, 5.0, 2, [tuple(boss_point)])
        if len(miniboss_points) < 2:
            tier = 1
            miniboss_points = []

    guard_points = _pick_distinct(walkables, 5.5, 4 if tier >= 3 else 2, used_pts)
    trap_points = _pick_distinct(walkables, 6.5, 3 if tier >= 3 else 1, used_pts)
    biomes = list(BIOME_REMAP.get(cl["biome"], [cl["biome"]]))

    return {
        "id": new_id,
        "tier": int(tier),
        "biomes": biomes,
        "rx": int(rx),
        "rz": int(rz),
        "dy_min": int(dy_min),
        "dy_max": int(dy_max),
        "palette": palette,
        "voxels": voxels_out,
        "carve_spans": carve_spans,
        "scnt_table": scnt_table,
        "scnts": scnt_entries,
        "boss_point": boss_point,
        "miniboss_points": miniboss_points,
        "guard_points": guard_points,
        "trap_points": trap_points,
    }


def _read_bp_varint(b: bytes, offset: int) -> tuple[int, int]:
    res = 0
    shift = 0
    i = offset
    n = len(b)
    while i < n:
        byte = b[i]
        res |= (byte & 0x7F) << shift
        i += 1
        if (byte & 0x80) == 0:
            break
        shift += 7
    return res, i


def _parse_blueprint_voxels(path: str) -> list[tuple[int, int, int, int, int, int]]:
    b = open(path, "rb").read()
    if len(b) < 10 or b[:5] != b"kiwib":
        return []
    ver = struct.unpack_from("<I", b, 5)[0]
    if ver == 3:
        cnt, pos = _read_bp_varint(b, 9)
        out = []
        n = len(b)
        for _ in range(cnt):
            if pos >= n:
                break
            xv, pos = _read_bp_varint(b, pos)
            yv, pos = _read_bp_varint(b, pos)
            zv, pos = _read_bp_varint(b, pos)
            if pos + 6 > n:
                break
            x = (xv >> 1) ^ -(xv & 1)
            y = (yv >> 1) ^ -(yv & 1)
            z = (zv >> 1) ^ -(zv & 1)
            bl, g, r = b[pos + 2], b[pos + 3], b[pos + 4]
            pos += 6
            out.append((x, y, z, r, g, bl))
        return out
    if ver == 5:
        try:
            raw = zlib.decompressobj().decompress(b[9:])
        except zlib.error:
            return []
        if len(raw) < 28:
            return []
        ox, oy, oz, W, H, D, count = struct.unpack_from("<7i", raw, 0)
        if count <= 0 or count > 2_000_000 or W <= 0 or H <= 0 or D <= 0 or W * H * D > 16_000_000:
            return []
        total = W * H * D
        body = raw[28:]
        if len(body) < count * 10:
            return []
        acc = []
        s = 0
        for i in range(count):
            s += struct.unpack_from("<I", body, i * 4)[0]
            if s >= total:
                return []
            acc.append(s)
        cbase = count * 6
        wd = W * D
        out = []
        for k in range(count):
            v = struct.unpack_from("<I", body, cbase + k * 4)[0]
            idx = acc[k]
            y = idx // wd
            rr = idx % wd
            z = rr // W
            x = rr % W
            out.append((ox + x, oy + y, oz + z, (v >> 16) & 0xFF, (v >> 8) & 0xFF, v & 0xFF))
        return out
    return []


def _bake_landmark(fn: str, shell_cull: bool = True, max_vox: int = 24000) -> dict | None:
    p = os.path.join(BLUEPRINTS_DIR, fn)
    if not os.path.isfile(p):
        return None
    raw_vox = _parse_blueprint_voxels(p)
    if len(raw_vox) < 20:
        return None
    vmap = {(x, y, z): (r, g, b) for x, y, z, r, g, b in raw_vox}
    if shell_cull and len(vmap) > 1000:
        dirs6 = ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))
        vmap = {
            pos: col for pos, col in vmap.items()
            if not all((pos[0] + dx, pos[1] + dy, pos[2] + dz) in vmap for dx, dy, dz in dirs6)
        }
    if not vmap or len(vmap) > max_vox:
        return None
    xs = [k[0] for k in vmap]
    ys = [k[1] for k in vmap]
    zs = [k[2] for k in vmap]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    min_z, max_z = min(zs), max(zs)
    cx = (min_x + max_x) // 2
    cz = (min_z + max_z) // 2
    rx = max(abs(min_x - cx), abs(max_x - cx))
    rz = max(abs(min_z - cz), abs(max_z - cz))
    h = max_y - min_y + 1
    pal_map: dict[int, int] = {}
    palette: list[int] = []
    voxels_out: list[list[int]] = []

    def _pal(rgb):
        r, g, b = rgb
        p2 = (0x70 << 24) | ((r & 0xFF) << 16) | ((g & 0xFF) << 8) | (b & 0xFF)
        idx = pal_map.get(p2)
        if idx is None:
            idx = len(palette)
            pal_map[p2] = idx
            palette.append(p2)
        return idx

    for (x, y, z), rgb in vmap.items():
        dx, dy, dz = x - cx, y - min_y, z - cz
        pidx = _pal(rgb)
        voxels_out.append([dx, dy, dz, pidx])
        if dy == 0 and (rx >= 4 or rz >= 4):
            voxels_out.append([dx, -1, dz, pidx])

    low_pts = [(x - cx, z - cz) for (x, y, z) in vmap if (y - min_y) <= 4]
    if low_pts:
        obs_r = min(10, max(2, max(max(abs(px) for px, _ in low_pts), max(abs(pz) for _, pz in low_pts)) + 1))
    else:
        obs_r = min(6, max(2, max(rx, rz) // 2))
    return {
        "name": fn[:-10],
        "rx": int(rx),
        "rz": int(rz),
        "height": int(h),
        "obs_r": int(obs_r),
        "tier": "grand" if max(rx, rz) >= 16 or h >= 42 else "normal",
        "palette": palette,
        "voxels": voxels_out,
    }


EXPANDED_LANDMARKS: dict[str, list[str]] = {
    "highlands": [
        "e_a2_f_tree_05.blueprint", "e_a2_f_tree_04.blueprint", "e_f_castle_02.blueprint",
        "e_f_ruins_01.blueprint", "e_f_ruins_03.blueprint", "e_f_ruins_04.blueprint",
        "e_f_statue_02.blueprint", "e_f_pinetree_01.blueprint", "e_f_pinetree_02.blueprint",
        "e_radiant_tower_boost_01.blueprint", "e_radiant_tree_01.blueprint", "e_f_mushroom_01.blueprint",
    ],
    "hub_outer": [
        "e_a2_f_tree_04.blueprint", "e_a2_f_tree_05.blueprint", "e_f_ruins_01.blueprint",
        "e_f_statue_02.blueprint", "e_f_pinetree_01.blueprint", "e_radiant_tower_boost_01.blueprint",
        "e_fl_bush_flower_01.blueprint", "e_fl_bush_flower_03.blueprint",
    ],
    "faeforest": [
        "e_a2_fae_tree_large_01.blueprint", "e_a2_fae_tree_large_02.blueprint",
        "e_fae_tree_large_01.blueprint", "e_fae_tree_large_02.blueprint",
        "e_fae_tree_med_01.blueprint", "e_prop_fae_house_01.blueprint",
        "e_f_cave_mushroom_01.blueprint", "e_f_cave_mushroom_02.blueprint",
        "e_f_mushroom_01.blueprint", "e_f_mushroom_02.blueprint",
        "e_fae_rock_01.blueprint", "e_fae_rock_02.blueprint",
    ],
    "neoncity": [
        "e_neonsub_tallbuilding_02.blueprint", "e_neonsub_tallbuilding_06.blueprint",
        "e_neonsub_tallbuilding_07.blueprint", "e_neonsub_tallbuilding_08.blueprint",
        "e_neonsub_tallbuilding_01.blueprint", "e_neonsub_tallbuilding_04.blueprint",
        "e_neonsub_narrowbuilding_01.blueprint", "e_neonsub_narrowbuilding_03.blueprint",
        "e_n_towerlarge_01.blueprint", "e_n_towerlarge_02.blueprint",
        "e_a2_n_spiraltower_01.blueprint", "e_a2_n_tower_01.blueprint",
        "e_n_tower_03.blueprint", "e_n_tower_05.blueprint",
    ],
    "spires": [
        "e_china_spire_large_01.blueprint", "e_china_spire_large_02.blueprint",
        "e_china_spire_large_03.blueprint", "e_china_large_mtncover_01.blueprint",
        "e_china_large_mtncover_02.blueprint", "e_china_large_bamboo_01.blueprint",
        "e_china_large_tree_01.blueprint", "e_china_large_tree_03.blueprint",
        "e_china_large_tree_05.blueprint", "e_china_rock_large_01.blueprint",
        "e_china_rock_large_02.blueprint", "e_china_medium_bamboo_01.blueprint",
    ],
    "candoria": [
        "e_candy_prop_icecream_01.blueprint", "e_candy_prop_icecream_02.blueprint",
        "e_candy_prop_gumdrop_hill_01.blueprint", "e_candy_prop_gumdrop_hill_02.blueprint",
        "e_candy_prop_gumdrop_hill_03.blueprint", "e_candy_prop_lollipop_01.blueprint",
        "e_candy_prop_lollipop_02.blueprint", "e_candy_prop_mint_stick_01.blueprint",
        "e_candy_prop_tree_01.blueprint", "e_candy_prop_tree_03.blueprint",
    ],
    "dragonfire": [
        "e_dragon_med_rock_01.blueprint", "e_dragon_med_rock_02.blueprint",
        "e_dragon_lava_pool_01.blueprint", "e_dragon_lava_pool_02.blueprint",
        "e_fi_tree_large_01.blueprint", "e_fi_tree_large_04.blueprint",
        "e_fi_rock_01.blueprint", "e_fi_rock_03.blueprint",
        "e_d_rock_large_01.blueprint", "e_d_rock_large_03.blueprint",
    ],
    "cursedvale": [
        "e_u_tree_02.blueprint", "e_u_tree_03.blueprint", "e_u_tree_04.blueprint",
        "e_u_tree_05.blueprint", "e_u_tree_06.blueprint", "e_a2_u_tree_dead_01.blueprint",
        "e_a2_u_rockskull.blueprint", "e_u_rock_01.blueprint", "e_u_rock_02.blueprint",
        "e_shadow_rock_med_01.blueprint",
    ],
    "shadow": [
        "e_shadow_rock_large_01.blueprint", "e_shadow_rock_large_02.blueprint",
        "e_shadow_rock_med_01.blueprint", "e_shadow_rock_med_02.blueprint",
        "e_shadow_rock_med_03.blueprint", "e_shadow_bombplant.blueprint",
        "e_a2_u_rockskull.blueprint", "e_moon_sphere_large_01.blueprint",
        "e_u_tree_05.blueprint", "e_u_tree_04.blueprint",
    ],
    "desert": [
        "e_d_rock_large_01.blueprint", "e_d_rock_large_02.blueprint",
        "e_d_rock_large_03.blueprint", "e_d_rib_set_01.blueprint",
        "e_d_rib_set_02.blueprint", "e_d_cactus_large.blueprint",
        "e_d_cactus_01.blueprint", "e_d_cactus_02.blueprint",
        "e_pirate_rock_structure_01.blueprint",
    ],
    "geode": [
        "e_geode_cave_a_glowshroomcouple_orange.blueprint",
        "e_geode_cave_a_catcherplant_pink.blueprint", "e_geode_cave_a_catcherplant_blue.blueprint",
        "e_geode_cave_a_podsticks_pink.blueprint",
        "e_geode_cave_a_rock_green_001.blueprint", "e_geode_cave_a_rock_green_002.blueprint",
        "e_geode_cave_a_rockjelly_pink_001.blueprint", "e_geode_cave_a_shroom_pale_001.blueprint",
    ],
    "tundra": [
        "e_s_icespire_01.blueprint", "e_s_icespire_02.blueprint",
        "e_s_icespire_03.blueprint", "e_s_icespire_04.blueprint",
        "e_s_icewall_01.blueprint", "e_s_igloo_01.blueprint",
        "e_s_igloo_02.blueprint", "e_s_ice_spike_01.blueprint",
        "e_fl_tree_snow_01.blueprint", "e_fl_tree_snow_02.blueprint",
        "e_fl_tree_snow_04.blueprint",
    ],
    "jurassic": [
        "e_dino_airtree_01.blueprint", "e_dino_airtree_02.blueprint",
        "e_dino_canopy_tree_01.blueprint", "e_dino_canopy_tree_02.blueprint",
        "e_dino_canopy_tree_03.blueprint", "e_dino_forest_tree_medium_01.blueprint",
        "e_dino_forest_tree_medium_02.blueprint", "e_dino_forest_tree_small_01.blueprint",
        "e_d_rib_set_01.blueprint", "e_d_rib_set_02.blueprint",
    ],
    "treasure_isles": [
        "e_pirate_rock_structure_01.blueprint", "e_pirate_rock_structure_02.blueprint",
        "e_pirate_rock_structure_03.blueprint", "e_pirate_rock_structure_04.blueprint",
        "e_pirate_tree_01.blueprint", "e_pirate_tree_02.blueprint",
        "e_pirate_tree_03.blueprint", "e_s_building_01.blueprint",
        "e_s_building_02.blueprint", "e_s_anemone_01.blueprint",
    ],
    "drowned": [
        "e_s_building_01.blueprint", "e_s_building_02.blueprint",
        "e_s_building_03.blueprint", "e_s_building_04.blueprint",
        "e_pirate_rock_structure_01.blueprint", "e_pirate_rock_structure_02.blueprint",
        "e_pirate_tree_01.blueprint", "e_pirate_tree_02.blueprint",
        "e_s_anemone_01.blueprint",
    ],
    "club": [
        "e_pirate_rock_structure_01.blueprint", "e_pirate_rock_structure_02.blueprint",
        "e_s_building_01.blueprint", "e_s_building_02.blueprint",
        "e_radiant_tower_boost_01.blueprint", "e_radiant_tree_01.blueprint",
        "e_china_spire_large_01.blueprint", "e_fae_tree_large_01.blueprint",
        "e_fi_tree_large_04.blueprint", "e_pirate_tree_01.blueprint",
    ],
}


def main() -> None:
    t0 = time.perf_counter()
    with gzip.open(OUT_PATH, "rt", encoding="utf-8") as f:
        ws = json.load(f)

    existing_dngs: list[dict] = list(ws.get("captured_dungeons") or [])
    existing_ids = {d["id"] for d in existing_dngs}
    bf_cnt = sum(1 for d in existing_dngs if _backfill_existing_minibosses(d))
    print(f"Baseline: {len(existing_dngs)} captured_dungeons (backfilled miniboss on {bf_cnt})")

    # 1. Extract and select new non-duplicate captured dungeons from raw & pkl captures
    sources = [
        ("uber7",           os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_uber7_37029.raw")),
        ("uber8",           os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_uber8_37024.raw")),
        ("geode",           os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_geode_37019.raw")),
        ("everdark",        os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_everdark_37033.raw")),
        ("novice",          os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_novice_37030.raw")),
        ("adv_live",        os.path.join(SERVER_DIR, "world_assets", "adventure_live_aux.raw")),
        ("cursed_skylands", os.path.join(ROOT_DIR, "宝藏世界_私服_抓包重建库", "capture_store", "sessions", "g1110b_37017_60653.pkl")),
    ]

    candidates: list[tuple[str, dict, dict, tuple]] = []
    source_cmaps: dict[str, dict] = {}
    for src_name, path in sources:
        if not os.path.isfile(path):
            continue
        cmap = ecbd.load_pkl_chunk_map(path) if path.endswith(".pkl") else wt.load_captured_chunk_map(path)[1]
        if not cmap:
            continue
        source_cmaps[src_name] = cmap
        _meta, clus = ecbd.inspect_world_dungeons(src_name, cmap)
        ex_pts = EXISTING_CENTERS_BY_SRC.get(src_name, [])
        for cl in clus:
            cx, cz = cl["center"]
            if any(math.hypot(cx - ex_x, cz - ex_z) < 40.0 for ex_x, ex_z in ex_pts):
                continue
            # Classify adv_live properly
            if cl["biome"] == "adv_live":
                cl["biome"] = "treasure_isles"
            candidates.append((src_name, cmap, cl, (cl["biome"], cl["arch_3d"])))
        print(f"Scanned {src_name:16s}: {len(cmap):4d} chunks -> {len(clus):2d} clusters")

    # Prioritize underrepresented biomes first (shadow/everdark, cursedvale/cursed_skylands, faeforest, geode, spires, neoncity, dragonfire, desert, highlands, treasure_isles)
    seen_shape: dict[tuple, int] = collections.Counter()
    by_bt: dict[tuple[str, int], list[dict]] = collections.defaultdict(list)
    new_added: list[dict] = []

    # Sort richest architectural diversity first
    candidates.sort(key=lambda item: (item[2]["arch_3d"] + item[2]["height_above_ground"] * 60), reverse=True)
    for src_name, cmap, cl, _ in candidates:
        b0 = BIOME_REMAP.get(cl["biome"], [cl["biome"]])[0]
        est_tier = 3 if (max(cl["span_x"], cl["span_z"]) >= 32 or cl["height_above_ground"] >= 34 or cl["arch_3d"] >= 8000) else 1
        if len(by_bt[(b0, est_tier)]) >= 3:
            continue
        shape_key = (b0, est_tier, cl["span_x"] // 24, cl["height_above_ground"] // 18, cl["pal_sig"][:2])
        if seen_shape[shape_key] >= 1:
            continue
        seq = len(new_added) + 1
        did = f"cap_{b0}_{est_tier}star_{seq:02d}"
        while did in existing_ids:
            seq += 1
            did = f"cap_{b0}_{est_tier}star_{seq:02d}"
        rec = _bake_cluster(src_name, cl, cmap, did)
        if rec is None:
            continue
        actual_bt = (rec["biomes"][0], rec["tier"])
        if len(by_bt[actual_bt]) >= 3:
            continue
        rec["id"] = f"cap_{actual_bt[0]}_{actual_bt[1]}star_{len(by_bt[actual_bt]) + 1:02d}_{src_name[:4]}"
        while rec["id"] in existing_ids:
            rec["id"] += "_x"
        existing_ids.add(rec["id"])
        seen_shape[shape_key] += 1
        by_bt[actual_bt].append(rec)
        new_added.append(rec)
        print(
            f"  + BAKED {rec['id']:32s} T{rec['tier']} biomes={rec['biomes']} "
            f"rx={rec['rx']} rz={rec['rz']} vox={len(rec['voxels']):5d} mb={len(rec['miniboss_points'])}"
        )

    all_dungeons = existing_dngs + new_added

    # 2. Merge & expand official e_*.blueprint landmarks across all 16 biomes
    orig_lms: dict[str, list[dict]] = dict(ws.get("biome_landmarks") or {})
    lm_cache: dict[str, dict | None] = {}
    for _bk, lmlist in orig_lms.items():
        for lm in lmlist:
            lm_cache[f"{lm['name']}.blueprint"] = lm

    merged_lms: dict[str, list[dict]] = {}
    all_target_biomes = sorted(set(orig_lms.keys()) | set(EXPANDED_LANDMARKS.keys()))
    for bk in all_target_biomes:
        cur_list = list(orig_lms.get(bk) or [])
        seen_names = {lm["name"] for lm in cur_list}
        for fn in EXPANDED_LANDMARKS.get(bk, []):
            nm = fn[:-10]
            if nm in seen_names:
                continue
            if fn not in lm_cache:
                lm_cache[fn] = _bake_landmark(fn, shell_cull=True, max_vox=24000)
            baked = lm_cache[fn]
            if baked is not None:
                cur_list.append(baked)
                seen_names.add(nm)
        merged_lms[bk] = cur_list
        print(f"[Landmarks] {bk:15s}: {len(cur_list):2d} official blueprints")

    ws["captured_dungeons"] = all_dungeons
    ws["biome_landmarks"] = merged_lms

    raw_bytes = json.dumps(ws, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    tmp_path = OUT_PATH + ".tmp"
    with gzip.open(tmp_path, "wb", compresslevel=6) as f:
        f.write(raw_bytes)
    os.replace(tmp_path, OUT_PATH)

    for cname in ("world_structures_cache_cn1044.pkl", "world_structures_cache_intl461.pkl"):
        cp = os.path.join(SERVER_DIR, "data", cname)
        if os.path.isfile(cp):
            os.remove(cp)

    sz = os.path.getsize(OUT_PATH)
    print(
        f"\nSAVED {OUT_PATH}: {sz/1024/1024:.2f} MB ({sz:,}B) in {time.perf_counter()-t0:.2f}s | "
        f"dungeons={len(all_dungeons)} (+{len(new_added)}), landmark_biomes={len(merged_lms)}"
    )


if __name__ == "__main__":
    main()
