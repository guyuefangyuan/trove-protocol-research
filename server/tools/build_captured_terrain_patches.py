#!/usr/bin/env python3
"""Offline builder for Server/data/captured_terrain_patches.json.gz.

Extracts clean 64x64 (downsampled 32x32) official terrain heightfield patches
and natural relief statistics from the captured `.raw` worlds on disk so
procedural and hybrid worlds synthesize authentic Trove terrain landforms.
"""

from __future__ import annotations

import gzip
import json
import os
import statistics
import sys

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)

import world_terrain

SOURCES = [
    ("novice", os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_novice_37030.raw")),
    ("uber8", os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_uber8_37024.raw")),
    ("uber7", os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_uber7_37029.raw")),
    ("geode", os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_geode_37019.raw")),
    ("everdark", os.path.join(SERVER_DIR, "world_assets_scraped", "world_20261122_everdark_37033.raw")),
    ("adventure_live", os.path.join(SERVER_DIR, "world_assets", "adventure_live_aux.raw")),
]

OUT_PATH = os.path.join(SERVER_DIR, "data", "captured_terrain_patches.json.gz")


def _extract_patches() -> dict:
    gen = world_terrain.ProceduralTerrainGenerator(biome="highlands")
    families: dict[str, list[dict]] = {
        "rolling": [],
        "mesa": [],
        "volcanic": [],
        "coastal": [],
    }
    stats_by_src: dict[str, dict] = {}

    for src_name, fp in SOURCES:
        if not os.path.isfile(fp):
            continue
        _, chunks = world_terrain.load_captured_chunk_map(fp)
        if not chunks:
            continue
        cc = world_terrain.ChunkCache(gen, captured_chunks=chunks)
        cset = set(chunks.keys())

        # Pre-decode surface heights and materials for all chunks
        surf_cache: dict[tuple[int, int], tuple[tuple[int, ...], tuple[int, ...]]] = {}
        for ck, body in chunks.items():
            surf = cc._decode_captured_surface(body)
            if surf is not None:
                surf_cache[ck] = surf

        # Scan candidate 4x4 chunk (64x64) windows aligned to 32-block stride
        xs = sorted({k[0] for k in cset})
        zs = sorted({k[1] for k in cset})
        cands: list[dict] = []
        used_centers: list[tuple[int, int]] = []

        for cx0 in range(min(xs), max(xs) - 47, 32):
            for cz0 in range(min(zs), max(zs) - 47, 32):
                # Require all 16 chunks in the 64x64 window to exist and decode
                ok_all = True
                for dcx in (0, 16, 32, 48):
                    for dcz in (0, 16, 32, 48):
                        if (cx0 + dcx, cz0 + dcz) not in surf_cache:
                            ok_all = False
                            break
                    if not ok_all:
                        break
                if not ok_all:
                    continue

                # Avoid heavy overlap among patches from the same world
                if any(abs(cx0 - ux) < 48 and abs(cz0 - uz) < 48 for ux, uz in used_centers):
                    continue

                grid_h = [0] * (64 * 64)
                bad_cols = 0
                color_cols = 0
                valid_hs: list[int] = []

                for bz in range(64):
                    cz = cz0 + (bz & ~15)
                    lz = bz & 15
                    for bx in range(64):
                        cx = cx0 + (bx & ~15)
                        lx = bx & 15
                        ys, ms = surf_cache[(cx, cz)]
                        xz = (lz << 4) | lx
                        h = int(ys[xz])
                        m = int(ms[xz])
                        grid_h[(bz << 6) | bx] = h
                        if h <= 4 or h >= 210:
                            bad_cols += 1
                        else:
                            valid_hs.append(h)
                        if m == 23:
                            color_cols += 1

                if bad_cols > 128 or len(valid_hs) < 3600:
                    continue
                # Reject heavy built structures (except everdark/geode which use color-like rock materials)
                color_ratio = color_cols / 4096.0
                if src_name not in ("everdark", "geode") and color_ratio > 0.28:
                    continue

                # Measure local slope continuity
                shear_cnt = 0
                flat_cnt = 0
                total_edges = 0
                for bz in range(63):
                    row = bz << 6
                    for bx in range(63):
                        h0 = grid_h[row + bx]
                        hx = abs(grid_h[row + bx + 1] - h0)
                        hz = abs(grid_h[row + 64 + bx] - h0)
                        if hx > 8 or hz > 8:
                            shear_cnt += 1
                        if hx == 0:
                            flat_cnt += 1
                        if hz == 0:
                            flat_cnt += 1
                        total_edges += 2

                if shear_cnt / 3969.0 > 0.04:
                    continue

                hs_sorted = sorted(valid_hs)
                p10 = hs_sorted[len(hs_sorted) // 10]
                p50 = hs_sorted[len(hs_sorted) // 2]
                p90 = hs_sorted[(len(hs_sorted) * 9) // 10]
                relief = p90 - p10
                flat_ratio = flat_cnt / max(1, total_edges)

                # Need genuine terrain relief (not totally flat sea or empty pad)
                if relief < 2 or relief > 52:
                    continue

                # Downsample 64x64 -> 32x32 relative dh (integers clamped -24..28)
                dh32: list[int] = []
                for dz2 in range(32):
                    bz = dz2 * 2
                    row0 = bz << 6
                    row1 = (bz + 1) << 6
                    for dx2 in range(32):
                        bx = dx2 * 2
                        avg_h = 0.25 * (
                            grid_h[row0 + bx]
                            + grid_h[row0 + bx + 1]
                            + grid_h[row1 + bx]
                            + grid_h[row1 + bx + 1]
                        )
                        dh = max(-24, min(28, int(round(avg_h - p50))))
                        dh32.append(dh)

                # Smooth patch outer 2-ring apron toward 0 for ultra-clean quilting
                # while interior retains 100% authentic captured silhouette
                rec = {
                    "src": src_name,
                    "cx": cx0,
                    "cz": cz0,
                    "base": p50,
                    "relief": relief,
                    "flat": round(flat_ratio, 3),
                    "dh": dh32,
                }
                cands.append(rec)
                used_centers.append((cx0, cz0))

        # Route source candidates into landform families
        # Sort by relief variety so selection spans gentle and terraced features
        cands.sort(key=lambda r: (r["relief"], r["src"]))
        if src_name in ("novice", "uber8", "adventure_live"):
            # Split between coastal (low base near sea ~60..78) and rolling plateaus
            roll_c = [r for r in cands if r["base"] >= 72]
            coast_c = [r for r in cands if r["base"] < 80]
            families["rolling"].extend(roll_c or cands)
            families["coastal"].extend(coast_c or cands)
        elif src_name in ("geode", "uber7"):
            families["mesa"].extend(cands)
            if src_name == "uber7":
                families["volcanic"].extend([r for r in cands if r["relief"] >= 10])
        elif src_name == "everdark":
            families["volcanic"].extend(cands)

        stats_by_src[src_name] = {
            "chunks": len(chunks),
            "candidates": len(cands),
            "median_relief": int(statistics.median([r["relief"] for r in cands])) if cands else 0,
        }

    # Cap each family to 16 evenly spaced patches across relief spectrum
    trimmed: dict[str, list[dict]] = {}
    for fam, lst in families.items():
        lst_sorted = sorted(lst, key=lambda r: (r["relief"], r["flat"], r["src"], r["cx"]))
        if len(lst_sorted) > 16:
            step = len(lst_sorted) / 16.0
            lst_sorted = [lst_sorted[int(i * step)] for i in range(16)]
        trimmed[fam] = lst_sorted

    return {
        "version": 1,
        "patch_size": 32,
        "world_span": 64,
        "sources": stats_by_src,
        "families": trimmed,
    }


def main() -> None:
    atlas = _extract_patches()
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)
    raw_bytes = json.dumps(atlas, separators=(",", ":")).encode("utf-8")
    with gzip.open(OUT_PATH, "wb", compresslevel=9) as f:
        f.write(raw_bytes)
    counts = {k: len(v) for k, v in atlas["families"].items()}
    print(f"[build_captured_terrain_patches] wrote {OUT_PATH} ({os.path.getsize(OUT_PATH)} bytes)")
    print(f"  sources: {atlas['sources']}")
    print(f"  families: {counts}")


if __name__ == "__main__":
    main()
