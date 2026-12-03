#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
world_designs.py — 抓包原型驱动的非火柴盒 3D 体素地牢、生态奇观与主城圣殿生成器

学习并还原 Client461 实测地图与官服地牢的结构规律:
  1. 强剪影轮廓 (Non-Boxy Silhouettes): 飞檐翘角、尖塔双峰、拱肋穹顶、斜插晶柱、浮空光环、
     巨兽骸骨拱门、沉船断桅与螺旋蛋糕塔，拒绝方正火柴盒。
  2. 真实 461 材质语义 (`MAT_COLOR=23` + 高字节 flags + 特种体素):
     - `0x28` 不可破坏地牢砖石 / 雕花墙柱
     - `0x20`/`0x21` 金属与光泽甲板
     - `0x30`/`0x31`/`0x38` 自发光符文/霓虹/核心（触发 `world_terrain` BFS 全局光照）
     - `mat=18` 冰晶玻璃, `mat=19` 水体, `mat=55` 晶簇矿脉, `mat=67` 实木船骨, `mat=68/104` 暗影黑曜石
  3. 严格可通行与防卡死校验:
     - 每个 `boss_point` / `miniboss_points` / `guard_points` 下方 `(dx, pdy, dz)` 必为实体地板、
       上方 `1..3` 格必为净空；多层楼梯与跳板 (`jump_pad`) 连通地下墓室、中层与顶层王座。
"""
from __future__ import annotations

import math
import time
from typing import Iterable

MAT_AIR = 0
MAT_WATER = 19
MAT_ICE = 18
MAT_CRYSTAL_STONE = 21
MAT_COLOR = 23
MAT_STONE = 3
MAT_CRYSTAL_VEIN = 55
MAT_WOOD = 67
MAT_OBSIDIAN = 68
MAT_CRAG = 104

# Trove 461 MAT_COLOR high-byte semantics verified against captures
F_STONE = 0x28000000   # unbreakable dungeon stone
F_ALT = 0x29000000     # unbreakable alternate stone / carved trim
F_METAL = 0x20000000   # metallic / slate
F_MATTE = 0x21000000   # matte painted block
F_GLOW = 0x30000000    # emissive runic block (triggers level-13 light floodfill)
F_GLOW2 = 0x38000000   # intense emissive crystal/neon


def mc(rgb: int, flag: int = F_STONE) -> tuple[int, int]:
    """Build (MAT_COLOR, p2) tuple from 24-bit RGB and Trove material flag."""
    return (MAT_COLOR, flag | (int(rgb) & 0x00FFFFFF))


def _clamp_rgb_scale(rgb: int, scale: float) -> int:
    r = max(0, min(255, int(((rgb >> 16) & 0xFF) * scale)))
    g = max(0, min(255, int(((rgb >> 8) & 0xFF) * scale)))
    b = max(0, min(255, int((rgb & 0xFF) * scale)))
    return (r << 16) | (g << 8) | b


class VoxelBuilder:
    """3D sculptural voxel CAD builder outputting world_terrain bucket structures."""

    __slots__ = ("voxels", "carve_spans", "scnts", "_scnt_pos")

    def __init__(self) -> None:
        self.voxels: dict[tuple[int, int, int], tuple[int, int]] = {}
        self.carve_spans: dict[tuple[int, int], tuple[int, int]] = {}
        self.scnts: list[tuple[int, int, int, bytes]] = []
        self._scnt_pos: set[tuple[int, int, int]] = set()

    def set(self, x: int, y: int, z: int, block: tuple[int, int]) -> None:
        m, p2 = block
        k = (int(x), int(y), int(z))
        if m == MAT_AIR:
            self.voxels.pop(k, None)
        else:
            self.voxels[k] = (int(m), int(p2))

    def unset(self, x: int, y: int, z: int) -> None:
        self.voxels.pop((int(x), int(y), int(z)), None)

    def carve_col(self, x: int, z: int, ylo: int, yhi: int) -> None:
        ix, iz, ilo, ihi = int(x), int(z), int(ylo), int(yhi)
        if ilo > ihi:
            return
        cur = self.carve_spans.get((ix, iz))
        if cur is None:
            self.carve_spans[(ix, iz)] = (ilo, ihi)
        else:
            self.carve_spans[(ix, iz)] = (min(cur[0], ilo), max(cur[1], ihi))

    def carve_box(self, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int) -> None:
        xa, xb = min(int(x0), int(x1)), max(int(x0), int(x1))
        ya, yb = min(int(y0), int(y1)), max(int(y0), int(y1))
        za, zb = min(int(z0), int(z1)), max(int(z0), int(z1))
        for x in range(xa, xb + 1):
            for z in range(za, zb + 1):
                self.carve_col(x, z, ya, yb)
                for y in range(ya, yb + 1):
                    self.voxels.pop((x, y, z), None)

    def carve_cyl(self, cx: float, cz: float, radius: float, ylo: int, yhi: int) -> None:
        r2 = float(radius) * float(radius)
        x0 = int(math.floor(cx - radius))
        x1 = int(math.ceil(cx + radius))
        z0 = int(math.floor(cz - radius))
        z1 = int(math.ceil(cz + radius))
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                if (x - cx) ** 2 + (z - cz) ** 2 <= r2:
                    self.carve_col(x, z, ylo, yhi)
                    for y in range(int(ylo), int(yhi) + 1):
                        self.voxels.pop((x, y, z), None)

    def put_scnt(self, x: int, y: int, z: int, sdata: bytes) -> None:
        if not sdata:
            return
        k = (int(x), int(y), int(z))
        if k not in self._scnt_pos:
            self._scnt_pos.add(k)
            self.scnts.append((k[0], k[1], k[2], sdata))

    def box(self, x0: int, y0: int, z0: int, x1: int, y1: int, z1: int, block: tuple[int, int]) -> None:
        xa, xb = min(int(x0), int(x1)), max(int(x0), int(x1))
        ya, yb = min(int(y0), int(y1)), max(int(y0), int(y1))
        za, zb = min(int(z0), int(z1)), max(int(z0), int(z1))
        for x in range(xa, xb + 1):
            for y in range(ya, yb + 1):
                for z in range(za, zb + 1):
                    self.set(x, y, z, block)

    def disc(
        self, cx: float, y: int, cz: float, radius: float,
        block: tuple[int, int], trim: tuple[int, int] | None = None,
        checker: tuple[int, int] | None = None,
    ) -> None:
        r2 = float(radius) * float(radius)
        rin2 = max(0.0, (radius - 1.35)) ** 2
        x0 = int(math.floor(cx - radius))
        x1 = int(math.ceil(cx + radius))
        z0 = int(math.floor(cz - radius))
        z1 = int(math.ceil(cz + radius))
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                d2 = (x - cx) ** 2 + (z - cz) ** 2
                if d2 <= r2:
                    if trim is not None and d2 >= rin2:
                        self.set(x, y, z, trim)
                    elif checker is not None and d2 >= (radius * 0.55) ** 2 and (d2 <= (radius * 0.68) ** 2):
                        self.set(x, y, z, checker)
                    else:
                        self.set(x, y, z, block)

    def ring(
        self, cx: float, y: int, cz: float, r_outer: float, r_inner: float,
        block: tuple[int, int], h: int = 1, gap_angles: Iterable[tuple[float, float]] = (),
    ) -> None:
        ro2 = float(r_outer) ** 2
        ri2 = float(max(0.0, r_inner)) ** 2
        x0 = int(math.floor(cx - r_outer))
        x1 = int(math.ceil(cx + r_outer))
        z0 = int(math.floor(cz - r_outer))
        z1 = int(math.ceil(cz + r_outer))
        gaps = list(gap_angles)
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                d2 = (x - cx) ** 2 + (z - cz) ** 2
                if ri2 <= d2 <= ro2:
                    if gaps:
                        ang = math.atan2(z - cz, x - cx) % (2.0 * math.pi)
                        skip = False
                        for ga, span in gaps:
                            da = abs(((ang - ga + math.pi) % (2.0 * math.pi)) - math.pi)
                            if da <= span:
                                skip = True
                                break
                        if skip:
                            continue
                    for dy in range(h):
                        self.set(x, y + dy, z, block)

    def tilted_ring(
        self, cx: float, cy: float, cz: float,
        radius: float, tube_r: float, tilt_x: float, tilt_z: float,
        block: tuple[int, int], trim: tuple[int, int] | None = None, broken_gap: bool = False,
    ) -> None:
        """Build a 3D tilted holographic/stone halo ring."""
        steps = max(48, int(radius * 7))
        ctx, stx = math.cos(tilt_x), math.sin(tilt_x)
        ctz, stz = math.cos(tilt_z), math.sin(tilt_z)
        tr2 = tube_r * tube_r
        r_ceil = int(math.ceil(tube_r))
        for i in range(steps):
            t = (i / steps) * 2.0 * math.pi
            if broken_gap and (0.4 <= t <= 1.05 or 3.55 <= t <= 4.15):
                continue
            px0 = math.cos(t) * radius
            pz0 = math.sin(t) * radius
            py0 = 0.0
            # rotate around X then Z
            py1 = py0 * ctx - pz0 * stx
            pz1 = py0 * stx + pz0 * ctx
            px2 = px0 * ctz - py1 * stz
            py2 = px0 * stz + py1 * ctz
            bx, by, bz = cx + px2, cy + py2, cz + pz1
            col = trim if (trim is not None and (i % 5 == 0)) else block
            for ox in range(-r_ceil, r_ceil + 1):
                for oy in range(-r_ceil, r_ceil + 1):
                    for oz in range(-r_ceil, r_ceil + 1):
                        if ox * ox + oy * oy + oz * oz <= tr2:
                            self.set(int(round(bx + ox)), int(round(by + oy)), int(round(bz + oz)), col)

    def sphere(self, cx: float, cy: float, cz: float, radius: float, block: tuple[int, int], hollow: bool = False) -> None:
        r2 = radius * radius
        rin2 = max(0.0, radius - 1.35) ** 2
        rc = int(math.ceil(radius))
        for x in range(int(round(cx)) - rc, int(round(cx)) + rc + 1):
            for y in range(int(round(cy)) - rc, int(round(cy)) + rc + 1):
                for z in range(int(round(cz)) - rc, int(round(cz)) + rc + 1):
                    d2 = (x - cx) ** 2 + (y - cy) ** 2 + (z - cz) ** 2
                    if d2 <= r2 and (not hollow or d2 >= rin2):
                        self.set(x, y, z, block)

    def arch_3d(
        self, p0: tuple[float, float, float], p1: tuple[float, float, float],
        apex_lift: float, radius_start: float, radius_end: float,
        block: tuple[int, int], accent: tuple[int, int] | None = None,
        steps: int | None = None, pointed: bool = False,
    ) -> None:
        """Extrude a tapered curved rib / gothic arch / bridge between p0 and p1."""
        dist = math.sqrt(sum((p1[i] - p0[i]) ** 2 for i in range(3)))
        n = steps or max(18, int((dist + abs(apex_lift)) * 2.2))
        for i in range(n + 1):
            t = i / n
            if pointed:
                arc = math.sin(t * math.pi) ** 0.72
            else:
                arc = 4.0 * t * (1.0 - t)
            x = p0[0] + (p1[0] - p0[0]) * t
            y = p0[1] + (p1[1] - p0[1]) * t + apex_lift * arc
            z = p0[2] + (p1[2] - p0[2]) * t
            rad = radius_start + (radius_end - radius_start) * t
            r_ceil = int(math.ceil(rad))
            r2 = rad * rad
            use_b = accent if (accent is not None and i % 6 == 0 and rad >= 1.1) else block
            for ox in range(-r_ceil, r_ceil + 1):
                for oy in range(-r_ceil, r_ceil + 1):
                    for oz in range(-r_ceil, r_ceil + 1):
                        if ox * ox + oy * oy + oz * oz <= r2:
                            self.set(int(round(x + ox)), int(round(y + oy)), int(round(z + oz)), use_b)

    def bridge_3d(
        self, p0: tuple[float, float, float], p1: tuple[float, float, float],
        half_width: float, deck: tuple[int, int], rail: tuple[int, int],
        arch_lift: float = 0.0,
    ) -> None:
        """Build a walkable stone/wood curved or flat skybridge with low railings."""
        dx, dz = p1[0] - p0[0], p1[2] - p0[2]
        hlen = max(1.0, math.hypot(dx, dz))
        px_n, pz_n = -dz / hlen, dx / hlen
        steps = max(12, int(hlen * 2.4))
        hw = int(math.ceil(half_width))
        for i in range(steps + 1):
            t = i / steps
            arc = 4.0 * t * (1.0 - t) * arch_lift
            cx = p0[0] + dx * t
            cz = p0[2] + dz * t
            cy = int(round(p0[1] + (p1[1] - p0[1]) * t + arc))
            for s in range(-hw, hw + 1):
                wx = int(round(cx + px_n * s))
                wz = int(round(cz + pz_n * s))
                self.set(wx, cy, wz, rail if abs(s) == hw else deck)
                # guarantee 3 blocks headroom along bridge deck
                for ay in range(1, 4):
                    self.unset(wx, cy + ay, wz)

    def tilted_shard(
        self, base: tuple[float, float, float], vec: tuple[float, float, float],
        r_base: float, r_tip: float, block: tuple[int, int], glow: tuple[int, int] | None = None,
    ) -> None:
        """Extrude an oblique tapered crystal spire / horn / runestone along vector `vec`."""
        length = math.sqrt(vec[0] ** 2 + vec[1] ** 2 + vec[2] ** 2)
        n = max(10, int(length * 2.0))
        for i in range(n + 1):
            t = i / n
            x = base[0] + vec[0] * t
            y = base[1] + vec[1] * t
            z = base[2] + vec[2] * t
            rad = r_base * (1.0 - t) + r_tip * t
            rc = int(math.ceil(rad))
            r2 = max(0.25, rad * rad)
            use_b = glow if (glow is not None and (i >= n - 2 or (i > 2 and i % 5 == 0))) else block
            for ox in range(-rc, rc + 1):
                for oy in range(-rc, rc + 1):
                    for oz in range(-rc, rc + 1):
                        if ox * ox + oy * oy + oz * oz <= r2:
                            self.set(int(round(x + ox)), int(round(y + oy)), int(round(z + oz)), use_b)

    def mushroom_cap(
        self, cx: float, base_y: float, cz: float, radius: float, height: float,
        cap_block: tuple[int, int], spot_block: tuple[int, int], gill_block: tuple[int, int],
        tilt_x: float = 0.0, tilt_z: float = 0.0, walkable_top: bool = False,
    ) -> None:
        """Sculpt an organic domed fairy mushroom cap with glowing underside gills."""
        r_c = int(math.ceil(radius + 1.0))
        for dx in range(-r_c, r_c + 1):
            for dz in range(-r_c, r_c + 1):
                r_cur = math.hypot(dx, dz)
                # scalloped edge wave
                ang = math.atan2(dz, dx)
                eff_r = radius * (1.0 + 0.08 * math.sin(ang * 7.0))
                if r_cur > eff_r:
                    continue
                u = r_cur / max(1.0, eff_r)
                tilt_off = dx * tilt_x + dz * tilt_z
                if walkable_top:
                    top_y = int(round(base_y + height * max(0.25, (1.0 - u * u) ** 0.45) * 0.45 + tilt_off))
                    bot_y = int(round(base_y + tilt_off - (1.0 - u) * 1.5))
                else:
                    top_y = int(round(base_y + height * math.sqrt(max(0.0, 1.0 - u * u)) + tilt_off))
                    bot_y = int(round(base_y + height * 0.32 * max(0.0, 1.0 - u * u) + tilt_off))
                for y in range(bot_y, top_y + 1):
                    if y == bot_y and u > 0.28:
                        self.set(int(round(cx + dx)), y, int(round(cz + dz)), gill_block)
                    elif y >= top_y - 1 and (((dx * 7 + dz * 13) & 15) == 0 or (abs(math.sin(dx * 0.65) * math.cos(dz * 0.65)) > 0.80)):
                        self.set(int(round(cx + dx)), y, int(round(cz + dz)), spot_block)
                    else:
                        self.set(int(round(cx + dx)), y, int(round(cz + dz)), cap_block)

    def upturned_eave_roof(
        self, cx: int, base_y: int, cz: int, r_outer: int, r_inner: int, height: int,
        roof_block: tuple[int, int], trim_block: tuple[int, int], glow_block: tuple[int, int] | None = None,
    ) -> None:
        """Build an octagonal Eastern curved pagoda roof with upturned dragon corners."""
        for dx in range(-r_outer, r_outer + 1):
            for dz in range(-r_outer, r_outer + 1):
                adx, adz = abs(dx), abs(dz)
                d_oct = max(adx, adz, int((adx + adz) * 0.72))
                if d_oct > r_outer or d_oct < r_inner:
                    continue
                t = (d_oct - r_inner) / max(1.0, float(r_outer - r_inner))
                corner_bias = (min(adx, adz) / max(1.0, float(r_outer))) ** 1.6
                # Concave swoop + upward flare at corners!
                eave_lift = (max(0.0, t - 0.68) ** 1.4) * (4.0 + 7.5 * corner_bias)
                cur_y = int(round(base_y + height * ((1.0 - t) ** 1.55) + eave_lift))
                is_edge = d_oct >= r_outer - 1
                is_ridge = (adx == adz) or adx == 0 or adz == 0
                col = trim_block if (is_edge or is_ridge) else roof_block
                self.set(cx + dx, cur_y, cz + dz, col)
                self.set(cx + dx, cur_y - 1, cz + dz, roof_block if not is_edge else trim_block)
                if glow_block is not None and is_edge and (adx == adz) and d_oct == r_outer:
                    self.set(cx + dx, cur_y + 1, cz + dz, glow_block)

    def grand_stair(
        self, x0: int, y0: int, z0: int, axis: str, direction: int,
        steps: int, half_width: int, step_block: tuple[int, int],
        rail_block: tuple[int, int] | None = None, under_fill: bool = False, carve_headroom: int = 4,
    ) -> tuple[int, int, int]:
        """Build a strict 1-block-rise grand staircase ascending in +axis*direction. Returns top landing center."""
        for s in range(steps):
            sy = y0 + s
            pos = s * direction
            for w in range(-half_width, half_width + 1):
                if axis == "z":
                    wx, wz = x0 + w, z0 + pos
                else:
                    wx, wz = x0 + pos, z0 + w
                is_rail = rail_block is not None and abs(w) == half_width
                self.set(wx, sy, wz, rail_block if is_rail else step_block)
                if under_fill and s > 0:
                    for fy in range(y0, sy):
                        self.set(wx, fy, wz, rail_block if (is_rail and rail_block) else step_block)
                for ay in range(1, carve_headroom + 1):
                    self.carve_col(wx, wz, sy + 1, sy + carve_headroom)
                    self.unset(wx, sy + ay, wz)
        if axis == "z":
            return (x0, y0 + steps - 1, z0 + (steps - 1) * direction)
        return (x0 + (steps - 1) * direction, y0 + steps - 1, z0)

    def spiral_stair(
        self, cx: int, y0: int, cz: int, y_end: int, radius: float,
        step_block: tuple[int, int], inner_pillar: tuple[int, int] | None = None,
        start_angle: float = 0.0, rad_per_step: float = 0.24, width: float = 2.6,
        carve_headroom: int = 4,
    ) -> tuple[int, int, int]:
        """Build a walkable exterior/interior spiral ramp (1-block vertical steps) from y0 to y_end."""
        dy_tot = y_end - y0
        steps = abs(dy_tot)
        sgn = 1 if dy_tot >= 0 else -1
        last_pt = (cx, y0, cz)
        for s in range(steps + 1):
            y = y0 + s * sgn
            if inner_pillar is not None:
                self.set(cx, y, cz, inner_pillar)
            ang0 = start_angle + s * rad_per_step
            # cover wide angular arc so diagonal steps never leave gaps
            for da in (-0.18, -0.06, 0.06, 0.18):
                ang = ang0 + da
                for rr in range(int(max(1.5, radius - width * 0.5) * 2), int((radius + width * 0.5) * 2) + 1):
                    r_v = rr * 0.5
                    wx = int(round(cx + math.cos(ang) * r_v))
                    wz = int(round(cz + math.sin(ang) * r_v))
                    self.set(wx, y, wz, step_block)
                    self.carve_col(wx, wz, y + 1, y + carve_headroom)
                    for ay in range(1, carve_headroom + 1):
                        self.unset(wx, y + ay, wz)
            last_pt = (int(round(cx + math.cos(ang0) * radius)), y, int(round(cz + math.sin(ang0) * radius)))
        return last_pt

    def set_walkable_pad(
        self, cx: int, y: int, cz: int, radius: int, block: tuple[int, int], headroom: int = 4,
    ) -> None:
        """Guarantee solid walkable disk at y and air headroom y+1..y+headroom."""
        r2 = radius * radius + 0.5
        for dx in range(-radius, radius + 1):
            for dz in range(-radius, radius + 1):
                if dx * dx + dz * dz <= r2:
                    self.set(cx + dx, y, cz + dz, block)
                    for ay in range(1, headroom + 1):
                        self.unset(cx + dx, y + ay, cz + dz)

    def to_dungeon_record(
        self,
        did: str,
        tier: int,
        biomes: list[str],
        boss_point: tuple[int, int, int],
        miniboss_points: list[tuple[int, int, int]] | None = None,
        guard_points: list[tuple[int, int, int]] | None = None,
        trap_points: list[tuple[int, int, int]] | None = None,
        rx_pad: int = 1,
    ) -> dict:
        assert self.voxels, f"Empty dungeon {did}"
        xs = [k[0] for k in self.voxels]
        ys = [k[1] for k in self.voxels]
        zs = [k[2] for k in self.voxels]
        rx = max(abs(min(xs)), abs(max(xs))) + int(rx_pad)
        rz = max(abs(min(zs)), abs(max(zs))) + int(rx_pad)
        dy_min = min(ys)
        dy_max = max(ys)

        vox_buckets: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
        for (dx, dy, dz), (m, p2) in self.voxels.items():
            vox_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, m, p2))

        carve_buckets: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
        for (dx, dz), (ylo, yhi) in self.carve_spans.items():
            carve_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dz, ylo, yhi))

        scnt_buckets: dict[tuple[int, int], list[tuple[int, int, int, bytes]]] = {}
        for dx, dy, dz, sd in self.scnts:
            scnt_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, sd))

        rec = {
            "id": did,
            "tier": int(tier),
            "biomes": list(biomes),
            "rx": int(rx),
            "rz": int(rz),
            "dy_min": int(dy_min),
            "dy_max": int(dy_max),
            "vox_buckets": vox_buckets,
            "carve_buckets": carve_buckets,
            "scnt_buckets": scnt_buckets,
            "boss_point": tuple(int(v) for v in boss_point),
            "miniboss_points": [tuple(int(v) for v in pt) for pt in (miniboss_points or [])],
            "guard_points": [tuple(int(v) for v in pt) for pt in (guard_points or [])],
            "trap_points": [tuple(int(v) for v in pt) for pt in (trap_points or [])],
            "custom": True,
        }
        validate_dungeon_rec(rec, self.voxels)
        return rec

    def to_landmark_record(self, name: str, tier: str = "normal", obs_r: int | None = None) -> dict:
        assert self.voxels, f"Empty landmark {name}"
        xs = [k[0] for k in self.voxels]
        ys = [k[1] for k in self.voxels]
        zs = [k[2] for k in self.voxels]
        rx = max(abs(min(xs)), abs(max(xs))) + 1
        rz = max(abs(min(zs)), abs(max(zs))) + 1
        vox_buckets: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
        for (dx, dy, dz), (m, p2) in self.voxels.items():
            vox_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, m, p2))
        if obs_r is None:
            base_r = max(2, min(7, sum(1 for x, y, z in self.voxels if y == 1) // 10))
            obs_r = base_r
        return {
            "name": name,
            "rx": int(rx),
            "rz": int(rz),
            "height": int(max(ys)),
            "obs_r": int(obs_r),
            "tier": str(tier),
            "vox_buckets": vox_buckets,
            "custom": True,
        }

    def to_spawn_record(self, ss_id: str, plaza_r: int = 10, include_beam: bool = True) -> dict:
        assert self.voxels, f"Empty spawn {ss_id}"
        xs = [k[0] for k in self.voxels]
        zs = [k[2] for k in self.voxels]
        rx = max(abs(min(xs)), abs(max(xs)), 16) + 1
        rz = max(abs(min(zs)), abs(max(zs)), 16) + 1

        vox_buckets: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
        floor_map: dict[tuple[int, int], int] = {}
        obstacles: set[tuple[int, int]] = set()
        cols_solid: dict[tuple[int, int], list[int]] = {}
        for (dx, dy, dz), (m, p2) in self.voxels.items():
            vox_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, m, p2))
            cols_solid.setdefault((dx, dz), []).append(dy)

        for (dx, dz), dys in cols_solid.items():
            low_floors = [y for y in dys if 0 <= y <= 3]
            if any(1 <= y <= 5 for y in dys) and (dx * dx + dz * dz > 2 * 2):
                # Pillar or wall column blocking movement
                if not low_floors or max(dys) >= 3:
                    obstacles.add((dx, dz))
                    continue
            if low_floors:
                floor_map[(dx, dz)] = max(low_floors)

        # Ensure central spawn disk (r <= 2) is guaranteed walkable and obstacle-free
        for dx in range(-2, 3):
            for dz in range(-2, 3):
                if dx * dx + dz * dz <= 5:
                    obstacles.discard((dx, dz))
                    floor_map[(dx, dz)] = 0

        carve_buckets: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
        for (dx, dz), (ylo, yhi) in self.carve_spans.items():
            carve_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dz, ylo, yhi))

        scnt_buckets: dict[tuple[int, int], list[tuple[int, int, int, bytes]]] = {}
        for dx, dy, dz, sd in self.scnts:
            scnt_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, sd))

        return {
            "id": ss_id,
            "rx": int(rx),
            "rz": int(rz),
            "spawn_dy": 1,
            "include_beam": bool(include_beam),
            "vox_buckets": vox_buckets,
            "carve_buckets": carve_buckets,
            "scnt_buckets": scnt_buckets,
            "floor_map": floor_map,
            "obstacles": obstacles,
            "custom": True,
        }


def validate_dungeon_rec(rec: dict, vmap: dict[tuple[int, int, int], tuple[int, int]]) -> None:
    """Validate every mob spawn point has solid floor at pdy and >=3 blocks clear headroom."""
    did = rec["id"]
    rx, rz = int(rec["rx"]), int(rec["rz"])
    for (x, y, z), _ in vmap.items():
        assert abs(x) <= rx and abs(z) <= rz, f"{did}: voxel {(x,y,z)} outside rx/rz ({rx},{rz})"

    pts = [("boss", rec["boss_point"])]
    pts.extend((f"miniboss_{i}", p) for i, p in enumerate(rec["miniboss_points"]))
    pts.extend((f"guard_{i}", p) for i, p in enumerate(rec["guard_points"]))
    for label, (px, py, pz) in pts:
        assert (px, py, pz) in vmap, f"{did}: {label} {(px,py,pz)} lacks floor block!"
        for ay in (1, 2, 3):
            assert (px, py + ay, pz) not in vmap, f"{did}: {label} {(px,py,pz)} blocked at dy+{ay}!"


# =========================================================================
# Helper utilities to pick official static placeables (torches / jump_pad / deco)
# =========================================================================
def _get_sc(safe_scnt: dict, key: str, biome: str, idx: int = 0) -> bytes:
    tbl = safe_scnt.get(key) or {}
    if isinstance(tbl, dict):
        pool = tbl.get(biome) or tbl.get("highlands") or []
        return pool[idx % len(pool)] if pool else b""
    return tbl if isinstance(tbl, bytes) else b""


# =========================================================================
# 1. BESPOKE 3-STAR & 1-STAR SCULPTURAL DUNGEONS (15 Signatures)
# =========================================================================
def _build_jurassic_rex_skull_sanctum_3star(sc: dict) -> dict:
    """侏罗纪 3★：霸王龙巨型化石头骨圣殿（ степ金字塔 + 弯曲下颌入口 + 肋骨穹桥 + 地下琥珀密室）"""
    b = VoxelBuilder()
    moss_st = mc(0x4E613D, F_STONE)
    moss_dk = mc(0x3B4A2E, F_ALT)
    stone_warm = mc(0x6D6A54, F_STONE)
    bone = mc(0xEAE0C8, F_STONE)
    bone_shade = mc(0xCBBFA4, F_ALT)
    amber = mc(0xFFA018, F_GLOW)
    jade_glow = mc(0x6CE842, F_GLOW2)
    obsidian = mc(0x282124, F_METAL)
    jp = sc.get("jump_pad") or b""
    torch = _get_sc(sc, "torches", "desert")

    # 1. Underground Amber Vault (dy = -10 .. -1, crypt inset within abs <= 13)
    b.carve_box(-11, -9, -11, 11, -1, 11)
    for dx in range(-12, 13):
        for dz in range(-12, 13):
            adx, adz = abs(dx), abs(dz)
            if adx == 12 or adz == 12:
                for dy in range(-10, 0):
                    b.set(dx, dy, dz, obsidian if dy in (-10, -1) else (moss_dk if dy in (-5, -4) else moss_st))
            else:
                b.set(dx, -10, dz, obsidian if (abs(dx) <= 2 and abs(dz) <= 2) else (stone_warm if (adx >= 10 or adz >= 10) else moss_dk))
                if adx <= 1 and adz <= 1:
                    b.set(dx, -10, dz, amber)
                if adx in (6, 9) and adz in (6, 9):
                    for dy in range(-9, 0):
                        b.set(dx, dy, dz, amber if dy == -5 else bone_shade)
    # Amber crystal veins on vault walls
    for dy in (-6, -5, -4):
        b.set(-11, dy, 0, amber)
        b.set(11, dy, 0, amber)
        b.set(0, dy, -11, amber)

    # 2. Stepped Mayan Jungle Plaza (dy = 0..4, octagon-chamfered footprint)
    for dx in range(-23, 24):
        for dz in range(-23, 24):
            adx, adz = abs(dx), abs(dz)
            oct_r = max(adx, adz, int((adx + adz) * 0.72))
            if oct_r > 23:
                continue
            # carve air above ground plaza so hillside doesn't bleed inside
            if oct_r <= 21:
                b.carve_col(dx, dz, 1, 24)
            # Keep crypt ceiling intact except stair well (dz in 4..10, dx in -2..2) & jump shaft (dz in -9..-7, dx in -1..1)
            in_stair = (-2 <= dx <= 2) and (4 <= dz <= 11)
            in_shaft = (abs(dx) <= 1) and (-9 <= dz <= -7)
            if not (in_stair or in_shaft):
                tile = amber if (adx <= 1 and adz <= 1) or (8 <= adx * adx + adz * adz <= 13) else (moss_st if oct_r >= 17 else moss_dk)
                if oct_r == 23:
                    tile = stone_warm
                b.set(dx, 0, dz, tile)
            if 13 <= oct_r <= 22 and dz <= 10:
                if oct_r >= 19:
                    b.set(dx, 1, dz, moss_st)
                if oct_r >= 21 and dz <= 4:
                    b.set(dx, 2, dz, moss_dk)

    # Basement stairs & jump pad
    b.grand_stair(0, -10, 11, "z", -1, 11, 1, stone_warm, moss_st, under_fill=True, carve_headroom=5)
    b.put_scnt(0, -9, -8, jp)

    # 3. Sculpted T-Rex Fossil Skull Gateway (South entrance at dz = +10..+23, Jawbone Arch + Upper Cranium at Z = -14..+14!)
    # Twin Giant Curved Jawbones rising from South Plaza (dz=+18) up toward Skull Cranium over Plaza!
    for sgn in (-1, 1):
        b.arch_3d((sgn * 8.0, 1.0, 19.0), (sgn * 5.0, 18.0, 8.0), 6.0, 2.2, 2.8, bone, bone_shade, pointed=True)
        b.arch_3d((sgn * 6.0, 18.0, 8.0), (sgn * 10.0, 15.0, -10.0), 4.0, 2.6, 2.2, bone, bone_shade)
        # Teeth lining upper jaw!
        for tz_i in range(0, 11, 3):
            b.tilted_shard((sgn * 6.0, 14.0, 6.0 + tz_i * 0.9), (0.0, -3.2, 0.4), 0.9, 0.2, mc(0xFFF6E0, F_ALT))
        # Eye socket glowing amber
        b.sphere(sgn * 7.0, 22.0, 3.0, 3.4, obsidian, hollow=False)
        b.sphere(sgn * 7.5, 22.0, 3.0, 2.1, amber, hollow=False)
    # Upper T-Rex Snout & Brow Ridge bridging left & right halves
    b.arch_3d((-6.0, 20.0, 12.0), (6.0, 20.0, 12.0), 5.0, 2.8, 2.8, bone, bone_shade)
    b.arch_3d((-8.0, 22.0, 1.0), (8.0, 22.0, 1.0), 6.0, 3.4, 3.4, bone, bone_shade)
    b.arch_3d((-9.0, 18.0, -10.0), (9.0, 18.0, -10.0), 5.0, 3.0, 3.0, bone, bone_shade)
    # Snout bridge (nasal crest)
    b.arch_3d((0.0, 23.0, 15.0), (0.0, 26.0, -8.0), 3.0, 2.8, 3.4, bone, bone_shade)

    # 4. Mid-level Fossil Ribcage Bridge & Altar + Top Boss Dais (dy = 12, then dy = 24? Wait boss at y=22 on Cranium Saddle Terrace!)
    # Sculpted curved dinosaur ribs arching over central nave!
    for rz_pos in (-9.0, -3.0, 3.0):
        b.arch_3d((-17.0, 2.0, rz_pos), (17.0, 2.0, rz_pos), 17.5, 2.0, 2.0, bone, bone_shade)
        b.set(-17, 3, int(rz_pos), jade_glow)
        b.set(17, 3, int(rz_pos), jade_glow)

    # 5. Stepped Jungle Ziggurat Sanctuary Core supporting Boss Crown Altar (dy = 12 -> 18)
    for tier_y, rad_t in ((6, 13), (12, 10), (16, 8)):
        for dy_l in range(tier_y - (4 if tier_y == 6 else 3), tier_y + 1):
            b.disc(0.0, dy_l, -4.0, float(rad_t + (tier_y - dy_l) * 0.4), stone_warm, moss_st, moss_dk)
    # Upper Boss Crown Altar at (0, 16, -4) framed by spinal vertebrae crown + glowing jade crystal!
    b.set_walkable_pad(0, 16, -4, 7, stone_warm, headroom=6)
    b.ring(0.0, 16, -4.0, 7.0, 5.2, moss_st)
    b.set(0, 16, -4, amber)
    for ang_i in range(6):
        ang = ang_i * math.pi / 3.0
        bx = math.cos(ang) * 7.5
        bz = -4.0 + math.sin(ang) * 7.5
        b.tilted_shard((bx, 17.0, bz), (bx * 0.45, 7.5, (bz + 4.0) * 0.45), 1.4, 0.35, bone, jade_glow)

    # 6. Grand Ziggurat Staircase ascending up from East & West onto Ziggurat Terrace (dy=0 -> dy=16)
    b.grand_stair(14, 1, -4, "x", -1, 7, 2, stone_warm, bone_shade, under_fill=True)
    b.grand_stair(-14, 1, -4, "x", 1, 7, 2, stone_warm, bone_shade, under_fill=True)
    b.grand_stair(0, 7, -14, "z", 1, 10, 2, stone_warm, bone_shade, under_fill=True)
    # Direct Jump Pad up to Boss Altar too
    b.put_scnt(0, 1, -13, jp)
    b.put_scnt(-10, 1, 10, torch)
    b.put_scnt(10, 1, 10, torch)

    # Ensure every spawn point has guaranteed solid pad & headroom
    boss_pt = (0, 16, -4)
    miniboss_pts = [(0, -10, 0), (-7, 6, -4)]
    guard_pts = [(6, 0, 8), (-6, 0, 8), (7, 6, -4), (-5, 16, -4)]
    trap_pts = [(0, 0, 0), (5, -10, 0), (-5, -10, 0)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, stone_warm, headroom=4)

    return b.to_dungeon_record(
        "jurassic_rex_skull_sanctum_3star", 3, ["jurassic"],
        boss_point=boss_pt, miniboss_points=miniboss_pts,
        guard_points=guard_pts, trap_points=trap_pts, rx_pad=1,
    )


def _build_jurassic_amber_nest_1star(sc: dict) -> dict:
    """侏罗纪 1★：琥珀龙巢拱肋神坛（倾斜火山岩台 + 6根化石肋骨拱卫 + 琥珀核心）"""
    b = VoxelBuilder()
    basalt = mc(0x474238, F_STONE)
    moss = mc(0x4D7A32, F_STONE)
    bone = mc(0xEADEC4, F_STONE)
    amber = mc(0xFFAA1D, F_GLOW)
    b.carve_cyl(0.0, 0.0, 14.5, 1, 20)
    b.disc(0.0, 0, 0.0, 14.0, basalt, moss)
    b.disc(0.0, 5, -2.0, 7.5, moss, bone)
    b.ring(0.0, 1, 0.0, 14.0, 12.2, basalt, h=2, gap_angles=[(math.pi * 0.5, 0.45)])
    # 6 curved bone ribs overarching central amber nest
    for i in range(6):
        ang = i * math.pi / 3.0 + 0.3
        sx, sz = math.cos(ang) * 12.5, math.sin(ang) * 12.5
        b.arch_3d((sx, 1.0, sz), (sx * 0.15, 18.0, sz * 0.15), 4.5, 1.5, 0.6, bone, amber)
    b.sphere(0.0, 19.0, 0.0, 2.8, amber, hollow=False)
    b.grand_stair(0, 1, 10, "z", -1, 5, 2, basalt, bone, under_fill=True)
    boss_pt = (0, 5, -2)
    guard_pts = [(5, 0, 5), (-5, 0, 5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, basalt, headroom=4)
    return b.to_dungeon_record("jurassic_amber_nest_1star", 1, ["jurassic"], boss_pt, guard_points=guard_pts)


def _build_tundra_glacier_crown_3star(sc: dict) -> dict:
    """永冻界 3★：极光冰晶王冠堡垒（6枚外斜巨型半透明冰棱 + 极光双层环冠 + 地下冰窟）"""
    b = VoxelBuilder()
    slate = mc(0x4A6378, F_STONE)
    slate_dk = mc(0x324659, F_ALT)
    ice = (MAT_ICE, 0x00000000)
    snow = mc(0xEDF8FF, F_STONE)
    aurora = mc(0x4AF5FF, F_GLOW2)
    violet_ice = mc(0x887BFF, F_GLOW)
    jp = sc.get("jump_pad") or b""

    # Underground Frost Vault (dy = -9..-1)
    b.carve_box(-10, -8, -10, 10, -1, 10)
    for dx in range(-11, 12):
        for dz in range(-11, 12):
            adx, adz = abs(dx), abs(dz)
            if adx == 11 or adz == 11:
                for dy in range(-9, 0):
                    b.set(dx, dy, dz, ice if dy in (-5, -4) else slate_dk)
            else:
                b.set(dx, -9, dz, snow if (adx >= 9 or adz >= 9 or (adx <= 2 and adz <= 2)) else slate)
                if adx in (5, 8) and adz in (5, 8):
                    for dy in range(-8, 0):
                        b.set(dx, dy, dz, aurora if dy == -4 else ice)
    # Main Plaza (dy = 0)
    b.carve_cyl(0.0, 0.0, 22.0, 1, 26)
    b.disc(0.0, 0, 0.0, 21.5, slate, snow, slate_dk)
    b.ring(0.0, 0, 0.0, 22.5, 20.5, snow, h=2, gap_angles=[(0.0, 0.35), (math.pi * 0.5, 0.45), (math.pi, 0.35), (math.pi * 1.5, 0.35)])
    # Cut stair & jump shaft through slab
    b.grand_stair(0, -9, 10, "z", -1, 10, 1, slate, ice, under_fill=True, carve_headroom=5)
    b.put_scnt(0, -8, -7, jp)

    # 6 Giant Outward-Tilted Translucent Ice Blades curving inward at high altitude!
    for i in range(6):
        ang = i * (math.pi / 3.0) + 0.2
        bx, bz = math.cos(ang) * 18.0, math.sin(ang) * 18.0
        tx, tz = math.cos(ang) * 23.5, math.sin(ang) * 23.5
        b.tilted_shard((bx, 0.0, bz), (tx - bx, 36.0 + (i & 1) * 7.0, tz - bz), 3.4, 0.65, ice, aurora)
        b.arch_3d((bx * 0.72, 2.0, bz * 0.72), (0.0, 32.0, 0.0), 6.0, 1.5, 1.0, slate, violet_ice)

    # Mid-Tier Frost Sanctum Deck (dy = 11) + Upper Boss Crown Altar (dy = 21)
    b.disc(0.0, 11, 0.0, 13.5, snow, aurora, slate)
    b.set_walkable_pad(0, 11, 0, 11, snow, headroom=6)
    b.spiral_stair(0, 1, 0, 11, 13.5, slate, inner_pillar=ice, start_angle=0.5, width=3.0)
    b.put_scnt(8, 1, 0, jp)

    b.disc(0.0, 21, 0.0, 8.5, snow, aurora, slate)
    b.set_walkable_pad(0, 21, 0, 7, snow, headroom=6)
    b.spiral_stair(0, 12, 0, 21, 9.5, ice, inner_pillar=aurora, start_angle=3.2, width=2.8)
    b.put_scnt(-6, 12, 0, jp)

    # Floating Dual Aurora Crown Halos overhead!
    b.tilted_ring(0.0, 35.0, 0.0, 12.0, 1.3, 0.22, -0.15, aurora, ice, broken_gap=False)
    b.tilted_ring(0.0, 42.0, 0.0, 8.0, 1.1, -0.25, 0.20, violet_ice, aurora, broken_gap=True)
    b.sphere(0.0, 40.0, 0.0, 2.6, aurora, hollow=False)

    boss_pt = (0, 21, 0)
    miniboss_pts = [(0, -9, -3), (0, 11, 7)]
    guard_pts = [(7, 0, 7), (-7, 0, 7), (7, 11, 0), (-5, 21, 0)]
    trap_pts = [(4, -9, 2), (-4, -9, 2), (0, 0, 8)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, snow, headroom=4)
    return b.to_dungeon_record(
        "tundra_glacier_crown_3star", 3, ["tundra"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_tundra_frost_runestone_1star(sc: dict) -> dict:
    """永冻界 1★：北境符文巨石阵（8座内倾符文冰石 + 悬空极光环 + 中央寒冰祭坛）"""
    b = VoxelBuilder()
    slate = mc(0x415669, F_STONE)
    ice = (MAT_ICE, 0)
    aurora = mc(0x52F6FF, F_GLOW2)
    snow = mc(0xE8F6FF, F_STONE)
    b.carve_cyl(0.0, 0.0, 14.0, 1, 22)
    b.disc(0.0, 0, 0.0, 13.5, slate, snow)
    b.disc(0.0, 4, 0.0, 5.5, snow, aurora)
    b.grand_stair(0, 1, 9, "z", -1, 4, 2, slate, snow, under_fill=True)
    for i in range(8):
        ang = i * math.pi / 4.0 + 0.38
        bx, bz = math.cos(ang) * 11.5, math.sin(ang) * 11.5
        b.tilted_shard((bx, 0.0, bz), (-bx * 0.35, 16.0 + (i % 3) * 3.0, -bz * 0.35), 2.1, 0.5, slate, aurora)
    b.tilted_ring(0.0, 17.5, 0.0, 6.2, 0.9, 0.18, 0.12, aurora, ice)
    boss_pt = (0, 4, 0)
    guard_pts = [(5, 0, 5), (-5, 0, -5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, snow, headroom=4)
    return b.to_dungeon_record("tundra_frost_runestone_1star", 1, ["tundra"], boss_pt, guard_points=guard_pts)


def _build_neoncity_cyber_arcology_3star(sc: dict) -> dict:
    """霓虹都市 3★：赛博双塔云端天桥（不对称钛金双塔 + 悬浮霓虹天桥 + 3道倾斜全息光环 + 地下机房）"""
    b = VoxelBuilder()
    metal = mc(0x161D2E, F_METAL)
    metal_lt = mc(0x273552, F_STONE)
    glass = (MAT_ICE, 0)
    cyan = mc(0x00F0FF, F_GLOW2)
    mag = mc(0xFF2CE6, F_GLOW2)
    jp = sc.get("jump_pad") or b""

    # Underground Data Vault (dy = -9..-1)
    b.carve_box(-9, -8, -9, 9, -1, 9)
    for dx in range(-10, 11):
        for dz in range(-10, 11):
            adx, adz = abs(dx), abs(dz)
            if adx == 10 or adz == 10:
                for dy in range(-9, 0):
                    b.set(dx, dy, dz, cyan if dy == -5 and ((dx + dz) & 3) == 0 else metal)
            else:
                b.set(dx, -9, dz, cyan if (adx <= 1 and adz <= 1) else (metal_lt if (adx >= 8 or adz >= 8) else metal))

    # Main Cyber Plaza (dy = 0)
    b.carve_cyl(0.0, 0.0, 23.0, 1, 24)
    b.disc(0.0, 0, 0.0, 22.0, metal, cyan, metal_lt)
    b.grand_stair(0, -9, 9, "z", -1, 10, 1, metal_lt, cyan, under_fill=True, carve_headroom=5)
    b.put_scnt(0, -8, -7, jp)

    # Asymmetric Tower A (West-North, octagonal chamfered core rising to dy=36, spire to 58)
    b.box(-18, 0, -14, -6, 1, -2, metal_lt)
    for dy in range(1, 37):
        rad = 6.2 - (max(0, dy - 22) * 0.14)
        col_r = cyan if dy % 8 == 0 else (mag if dy % 8 == 4 else metal)
        b.ring(-12.0, dy, -8.0, rad, rad - 1.4, metal if dy % 4 else col_r, gap_angles=[(0.0, 0.45)] if dy <= 5 or 14 <= dy <= 19 else ())
        # Glass cyber curtain wall panels
        if dy % 4 != 0:
            for ddx, ddz in ((-5, 0), (5, 0), (0, -5), (0, 5)):
                b.set(-12 + ddx, dy, -8 + ddz, glass)
    b.disc(-12.0, 14, -8.0, 5.5, metal_lt, cyan)
    # Antenna spire atop Tower A
    b.tilted_shard((-12.0, 37.0, -8.0), (0.0, 21.0, 0.0), 1.8, 0.3, metal_lt, cyan)

    # Asymmetric Tower B (East Boss Penthouse Tower, cantilever platform at dy=22 + crown holo spire to 52)
    for dy in range(1, 23):
        rad = 7.4 if dy < 18 else 9.0
        b.ring(11.0, dy, 4.0, rad, rad - 1.5, mag if dy % 7 == 0 else metal, gap_angles=[(math.pi, 0.45)] if dy <= 5 else ())
    b.disc(11.0, 22, 4.0, 10.5, metal_lt, mag, metal)
    b.set_walkable_pad(11, 22, 4, 8, metal_lt, headroom=6)
    # Cantilevered Skybridge connecting Tower A (dy=14) -> Plaza Jump Pillar -> Tower B Boss Deck (dy=22)!
    b.bridge_3d((-6.5, 14.0, -6.5), (3.0, 22.0, 3.5), 2.0, metal_lt, cyan, arch_lift=2.5)
    b.spiral_stair(-12, 1, -8, 14, 7.5, metal_lt, inner_pillar=cyan, start_angle=1.5, width=2.5)
    b.put_scnt(2, 1, 4, jp)

    # 3 Giant Tilted Glowing Holographic Rings around Tower B & Skybridge!
    b.tilted_ring(11.0, 33.0, 4.0, 12.0, 1.1, 0.32, -0.22, cyan, glass)
    b.tilted_ring(11.0, 37.0, 4.0, 9.0, 0.9, -0.28, 0.25, mag, cyan, broken_gap=True)
    b.tilted_ring(-12.0, 28.0, -8.0, 8.5, 0.9, 0.24, 0.18, mag, glass)
    b.tilted_shard((11.0, 23.0, 13.0), (0.0, 24.0, -2.0), 1.6, 0.3, metal, cyan)

    boss_pt = (11, 22, 4)
    miniboss_pts = [(0, -9, 0), (-12, 14, -8)]
    guard_pts = [(0, 0, 8), (-6, 0, 4), (11, 0, 4), (6, 22, 4)]
    trap_pts = [(5, -9, 0), (-5, -9, 0), (0, 0, 0)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, metal_lt, headroom=4)
    return b.to_dungeon_record(
        "neoncity_cyber_arcology_3star", 3, ["neoncity"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_neoncity_holo_relay_1star(sc: dict) -> dict:
    """霓虹都市 1★：三角全息信标塔（3根斜撑巨柱悬托发光八面体核心 + 霓虹斜坡甲板）"""
    b = VoxelBuilder()
    metal = mc(0x161E30, F_METAL)
    deck = mc(0x283654, F_STONE)
    cyan = mc(0x00F0FF, F_GLOW2)
    mag = mc(0xFF34EB, F_GLOW2)
    b.carve_cyl(0.0, 0.0, 14.0, 1, 24)
    b.disc(0.0, 0, 0.0, 13.5, metal, cyan, deck)
    b.disc(0.0, 5, 0.0, 6.5, deck, mag)
    b.grand_stair(0, 1, 10, "z", -1, 5, 2, deck, cyan, under_fill=True)
    # 3 slanted tripod cyber struts converging above Boss pad at dy=20..30
    for i in range(3):
        ang = i * (2.0 * math.pi / 3.0) + 0.5
        bx, bz = math.cos(ang) * 12.5, math.sin(ang) * 12.5
        b.arch_3d((bx, 0.0, bz), (bx * 0.25, 24.0, bz * 0.25), 3.0, 1.7, 0.8, metal, cyan)
    # Hovering glowing octahedron hologram crystal
    for dx in range(-4, 5):
        for dy in range(-4, 5):
            for dz in range(-4, 5):
                md = abs(dx) + abs(dy) + abs(dz)
                if md <= 4:
                    b.set(dx, 22 + dy, dz, cyan if (md & 1) == 0 else mag)
    boss_pt = (0, 5, 0)
    guard_pts = [(5, 0, 5), (-5, 0, -5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, deck, headroom=4)
    return b.to_dungeon_record("neoncity_holo_relay_1star", 1, ["neoncity"], boss_pt, guard_points=guard_pts)


def _build_faeforest_mooncap_citadel_3star(sc: dict) -> dict:
    """妖精森林 3★：月冠双菇圣殿（扭曲古木主干 + 悬空螺旋木栈道 + 双层荧光巨菇伞盖）"""
    b = VoxelBuilder()
    bark = (MAT_WOOD, 0)
    moss = mc(0x3D6E52, F_STONE)
    cap_teal = mc(0x32C4A8, F_ALT)
    cap_vio = mc(0x8852F5, F_ALT)
    gill = mc(0x66FFE0, F_GLOW2)
    spot = mc(0xFFD6FF, F_GLOW)
    jp = sc.get("jump_pad") or b""

    b.carve_cyl(0.0, 0.0, 22.0, 1, 28)
    b.disc(0.0, 0, 0.0, 20.0, moss, bark, mc(0x2F543F, F_ALT))
    # Organic twisting giant tree-stem core + flaring root arches!
    for dy in range(0, 24):
        ox_s = math.sin(dy * 0.22) * 1.8
        oz_s = math.cos(dy * 0.18) * 1.5
        b.disc(ox_s, dy, oz_s, 3.6 - dy * 0.04, bark, moss)
    for i in range(6):
        ang = i * math.pi / 3.0
        b.arch_3d((math.cos(ang) * 16.0, 0.0, math.sin(ang) * 16.0), (math.cos(ang) * 2.5, 8.0, math.sin(ang) * 2.5), 3.0, 1.8, 1.3, bark, gill)

    # Giant Lower Walkable Mushroom Cap Deck (dy = 12..16, centered at (-4, 12, 2), radius 11)
    b.mushroom_cap(-3.0, 11.0, 2.0, 11.5, 4.0, cap_teal, spot, gill, tilt_z=0.05, walkable_top=True)
    b.set_walkable_pad(-3, 12, 2, 9, cap_teal, headroom=6)
    # Twin Upper Boss Mushroom Cap (dy = 22..26, centered at (5, 21, -4), radius 10) + High Crown Canopy (dy=34)
    b.mushroom_cap(5.0, 21.0, -4.0, 9.5, 3.5, cap_vio, gill, spot, tilt_x=-0.04, walkable_top=True)
    b.set_walkable_pad(5, 22, -4, 7, cap_vio, headroom=6)
    b.arch_3d((-3.0, 12.0, 2.0), (5.0, 22.0, -4.0), 4.0, 1.8, 1.8, bark, gill)
    b.bridge_3d((-1.0, 13.0, 1.0), (4.0, 22.0, -3.0), 1.8, bark, gill)
    # High Crown Fairy Mushroom Roof floating at dy=34..45
    b.arch_3d((5.0, 22.0, -9.0), (5.0, 35.0, -4.0), 3.0, 1.6, 1.3, bark, gill)
    b.mushroom_cap(4.0, 34.0, -4.0, 12.0, 10.0, cap_teal, gill, spot, tilt_x=0.10, walkable_top=False)

    # Exterior spiral timber walkway from dy=1 -> dy=12 on the giant root trunk
    b.spiral_stair(0, 1, 0, 12, 11.5, bark, start_angle=0.8, width=2.8)
    b.put_scnt(0, 1, 9, jp)
    b.put_scnt(-3, 13, -3, jp)

    boss_pt = (5, 22, -4)
    miniboss_pts = [(-3, 12, 2)]
    guard_pts = [(6, 0, 8), (-8, 0, 6), (-8, 12, 2), (5, 22, 0)]
    trap_pts = [(0, 0, 11), (-3, 12, 6)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, cap_teal if pt[1] >= 10 else moss, headroom=4)
    return b.to_dungeon_record(
        "faeforest_mooncap_citadel_3star", 3, ["faeforest"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_faeforest_glowshroom_grotto_1star(sc: dict) -> dict:
    """妖精森林 1★：荧光灵树穹洞（弯曲根门 + 歪斜巨型荧光伞盖 + 树枝阶梯）"""
    b = VoxelBuilder()
    bark = (MAT_WOOD, 0)
    moss = mc(0x417A5C, F_STONE)
    cap = mc(0x2EBAA6, F_ALT)
    gill = mc(0x70FFE8, F_GLOW2)
    b.carve_cyl(0.0, 0.0, 14.0, 1, 20)
    b.disc(0.0, 0, 0.0, 13.0, moss, bark)
    b.disc(0.0, 4, -2.0, 6.0, bark, gill)
    b.grand_stair(0, 1, 9, "z", -1, 4, 2, bark, gill, under_fill=True)
    for i in range(4):
        ang = i * (math.pi * 0.5) + 0.78
        b.arch_3d((math.cos(ang) * 11.0, 0.0, math.sin(ang) * 11.0), (0.0, 16.0, 0.0), 4.0, 1.5, 1.0, bark, moss)
    b.mushroom_cap(0.0, 15.0, -1.0, 10.5, 8.5, cap, gill, mc(0xA678FF, F_GLOW), tilt_x=0.14)
    boss_pt = (0, 4, -2)
    guard_pts = [(5, 0, 5), (-5, 0, 5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, bark, headroom=4)
    return b.to_dungeon_record("faeforest_glowshroom_grotto_1star", 1, ["faeforest"], boss_pt, guard_points=guard_pts)


def _build_dragonfire_obsidian_maw_1star(sc: dict) -> dict:
    """巨龙之峰 1★：黑曜龙颚祭坛（对称双弯角黑曜岩拱 + 熔岩裂隙石桥 + 咆哮龙首石像）"""
    b = VoxelBuilder()
    obs = mc(0x261C24, F_STONE)
    trim = mc(0x7A2B1C, F_ALT)
    magma = mc(0xFF4D00, F_GLOW2)
    ember = mc(0xFF9C1A, F_GLOW)
    b.carve_cyl(0.0, 0.0, 15.0, 1, 24)
    b.disc(0.0, 0, 0.0, 14.5, obs, trim)
    # Molten caldera trench across center bridged by stone causeway
    for dx in range(-9, 10):
        for dz in range(-3, 4):
            if abs(dx) > 2:
                b.set(dx, 0, dz, magma)
    b.bridge_3d((0.0, 0.0, 12.0), (0.0, 4.0, -3.0), 2.5, obs, ember)
    b.disc(0.0, 4, -4.0, 6.5, obs, trim)
    # Twin massive backward-curving Dragon Horns + Jaw!
    for sgn in (-1, 1):
        b.arch_3d((sgn * 10.0, 0.0, 10.0), (sgn * 7.0, 25.0, -12.0), 10.0, 2.8, 0.5, obs, magma, pointed=True)
        b.tilted_shard((sgn * 6.0, 4.0, -10.0), (sgn * 4.0, 14.0, -4.0), 2.2, 0.4, obs, ember)
    b.arch_3d((-6.0, 14.0, -5.0), (6.0, 14.0, -5.0), 6.0, 2.4, 2.4, obs, magma)
    boss_pt = (0, 4, -4)
    guard_pts = [(5, 0, 7), (-5, 0, 7)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, obs, headroom=4)
    return b.to_dungeon_record("dragonfire_obsidian_maw_1star", 1, ["dragonfire"], boss_pt, guard_points=guard_pts)


def _build_cursedvale_gothic_belfry_1star(sc: dict) -> dict:
    """诅咒山谷 1★：歪斜哥特幽灵钟塔（4道飞扶壁 + 尖拱长窗 + 歪斜女巫尖顶 + 地下棺椁）"""
    b = VoxelBuilder()
    dusk = mc(0x362B47, F_STONE)
    slate = mc(0x231B30, F_ALT)
    necro = mc(0x88FF4E, F_GLOW2)
    b.carve_box(-7, -7, -7, 7, -1, 7)
    for dx in range(-8, 9):
        for dz in range(-8, 9):
            if abs(dx) == 8 or abs(dz) == 8:
                for dy in range(-8, 0):
                    b.set(dx, dy, dz, slate if dy in (-8, -1) else dusk)
            else:
                b.set(dx, -8, dz, slate)
    b.carve_cyl(0.0, 0.0, 15.0, 1, 24)
    b.disc(0.0, 0, 0.0, 14.0, dusk, slate)
    b.grand_stair(0, -8, 7, "z", -1, 9, 1, slate, dusk, under_fill=True, carve_headroom=5)
    # 4 Flying Buttresses arching inward toward octagonal gothic tower
    for sgnx in (-1, 1):
        for sgnz in (-1, 1):
            b.arch_3d((sgnx * 12.0, 0.0, sgnz * 12.0), (sgnx * 5.0, 16.0, sgnz * 5.0), 4.0, 1.5, 1.1, dusk, slate, pointed=True)
    # Hollow octagonal belfry (dy = 0..17) with tall glowing green lancet windows
    b.disc(0.0, 10, 0.0, 6.5, slate, dusk)
    for dy in range(1, 18):
        gaps = [(0.0, 0.45), (math.pi * 0.5, 0.45), (math.pi, 0.45), (math.pi * 1.5, 0.45)] if dy <= 6 else ()
        b.ring(0.0, dy, 0.0, 7.2, 5.5, slate if dy in (1, 9, 17) else dusk, gap_angles=gaps)
        if 11 <= dy <= 15:
            for wx, wz in ((-6, 0), (6, 0), (0, -6), (0, 6)):
                b.set(wx, dy, wz, necro)
    # Crooked tilted gothic witch-hat steeple above dy=18!
    for sdy in range(0, 24):
        shift_x = math.sin(sdy * 0.14) * 2.2 + (sdy * 0.08)
        shift_z = (sdy * 0.05)
        rad = max(0.7, 7.5 * (1.0 - sdy / 24.0))
        b.disc(shift_x, 18 + sdy, shift_z, rad, slate if sdy & 1 else dusk, necro if sdy == 23 else slate)
    b.spiral_stair(0, 1, 0, 10, 4.0, dusk, inner_pillar=slate, width=2.4)
    boss_pt = (0, 10, 0)
    guard_pts = [(4, 0, 4), (0, -8, 0)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, dusk, headroom=4)
    return b.to_dungeon_record("cursedvale_gothic_belfry_1star", 1, ["cursedvale"], boss_pt, guard_points=guard_pts)


def _build_spires_cloud_pavilion_1star(sc: dict) -> dict:
    """禁忌尖塔 1★：东方凌云飞檐亭（喀斯特天然石拱底座 + 双层翘角琉璃瓦檐 + 朱红立柱）"""
    b = VoxelBuilder()
    karst = mc(0xB5B0A4, F_STONE)
    jade_tile = mc(0x2D8A68, F_STONE)
    crimson = mc(0xC43838, F_ALT)
    gold = mc(0xFFD15C, F_GLOW)
    floor_w = mc(0xDFDACD, F_STONE)
    b.carve_cyl(0.0, 0.0, 15.0, 1, 24)
    # Sculpted karst stone base with arched bridge steps
    b.disc(0.0, 0, 0.0, 14.0, karst, jade_tile)
    b.grand_stair(0, 1, 11, "z", -1, 5, 2, karst, crimson, under_fill=True)
    b.disc(0.0, 5, 0.0, 9.5, floor_w, crimson)
    # 8 Crimson Pillars
    for i in range(8):
        ang = i * math.pi / 4.0 + 0.39
        px, pz = int(round(math.cos(ang) * 7.8)), int(round(math.sin(ang) * 7.8))
        for dy in range(6, 15):
            b.set(px, dy, pz, gold if dy in (6, 14) else crimson)
    # Two-tier upturned flying eave roofs!
    b.upturned_eave_roof(0, 14, 0, 13, 5, 5, jade_tile, gold, gold)
    for dy in range(17, 24):
        b.ring(0.0, dy, 0.0, 5.2, 4.0, crimson)
    b.upturned_eave_roof(0, 23, 0, 9, 0, 6, jade_tile, gold, gold)
    for dy in range(29, 34):
        b.set(0, dy, 0, gold if dy >= 31 else crimson)
    boss_pt = (0, 5, 0)
    guard_pts = [(5, 0, 5), (-5, 0, 5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, floor_w, headroom=4)
    return b.to_dungeon_record("spires_cloud_pavilion_1star", 1, ["spires"], boss_pt, guard_points=guard_pts)


def _build_shadow_eclipse_cathedral_3star(sc: dict) -> dict:
    """暗影竞技场 3★：蚀月双尖塔黑曜大教堂（飞扶壁尖拱大厅 + 悬空破碎绯红日蚀环 + 深渊圣坛）"""
    b = VoxelBuilder()
    obs = (MAT_OBSIDIAN, 0)
    crag = (MAT_CRAG, 0)
    purple = mc(0x8838E8, F_GLOW)
    crimson = mc(0xFF2860, F_GLOW2)
    marble_dk = mc(0x251C36, F_STONE)
    jp = sc.get("jump_pad") or b""

    b.carve_box(-9, -8, -9, 9, -1, 9)
    for dx in range(-10, 11):
        for dz in range(-10, 11):
            if abs(dx) == 10 or abs(dz) == 10:
                for dy in range(-9, 0):
                    b.set(dx, dy, dz, purple if dy == -5 else obs)
            else:
                b.set(dx, -9, dz, marble_dk if (adx >= 8 or adz >= 8 or (adx <= 2 and adz <= 2)) else obs)

    b.carve_cyl(0.0, 0.0, 23.0, 1, 28)
    b.disc(0.0, 0, 0.0, 21.5, marble_dk, purple, obs)
    b.grand_stair(0, -9, 9, "z", -1, 10, 1, marble_dk, purple, under_fill=True, carve_headroom=5)
    b.put_scnt(0, -8, -7, jp)

    # Ribbed Gothic Vault Arches across Nave
    for rz_v in (-10.0, -3.0, 4.0):
        b.arch_3d((-17.0, 0.0, rz_v), (17.0, 0.0, rz_v), 21.0, 2.0, 1.5, crag, purple, pointed=True)
    # Twin Soaring Jagged Obsidian Bell Spires (Flanking East & West)
    for sgn in (-1, 1):
        tx = sgn * 13.0
        for dy in range(1, 34):
            rad = max(1.4, 5.2 - dy * 0.10)
            b.ring(tx, dy, -4.0, rad, max(0.0, rad - 1.5), crag if dy % 6 else purple, gap_angles=[(math.pi * 0.5, 0.5)] if dy <= 6 else ())
        b.tilted_shard((tx, 33.0, -4.0), (sgn * -2.5, 22.0, 0.0), 2.2, 0.3, obs, crimson)
    # Upper Eclipse Choir Bridge & Boss Sanctum at dy=16
    b.disc(0.0, 16, -4.0, 8.5, marble_dk, crimson, obs)
    b.bridge_3d((-9.0, 16.0, -4.0), (9.0, 16.0, -4.0), 2.2, marble_dk, purple)
    b.spiral_stair(-13, 1, -4, 16, 6.2, marble_dk, start_angle=0.2, width=2.5)
    b.put_scnt(0, 1, -13, jp)
    # Giant Fractured Eclipse Halo Ring suspended between the Twin Spires!
    b.tilted_ring(0.0, 38.0, -4.0, 11.5, 1.4, 0.48, 0.12, obs, crimson, broken_gap=True)
    b.sphere(0.0, 38.0, -4.0, 3.2, crimson, hollow=False)

    boss_pt = (0, 16, -4)
    miniboss_pts = [(0, -9, 0), (0, 0, 0)]
    guard_pts = [(7, 0, 8), (-7, 0, 8), (6, 16, -4), (-6, 16, -4)]
    trap_pts = [(5, -9, 0), (-5, -9, 0), (0, 0, 9)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, marble_dk, headroom=4)
    return b.to_dungeon_record(
        "shadow_eclipse_cathedral_3star", 3, ["shadow"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_drowned_coral_leviathan_3star(sc: dict) -> dict:
    """淹没海域/宝藏群岛 3★：珊瑚海怪沉船灯塔（巨型珊瑚拱骨 + 半沉木帆船船首 + 海蓝灯塔尖顶）"""
    b = VoxelBuilder()
    sand_st = mc(0xDFCFA0, F_STONE)
    sea_brick = mc(0x2E737D, F_STONE)
    wood = (MAT_WOOD, 0)
    coral_pink = mc(0xFF6B8B, F_ALT)
    aqua_glow = mc(0x3CF0FF, F_GLOW2)
    gold = mc(0xFFE066, F_GLOW)
    jp = sc.get("jump_pad") or b""

    b.carve_cyl(0.0, 0.0, 23.0, 1, 26)
    b.disc(0.0, 0, 0.0, 22.0, sand_st, sea_brick, mc(0xC2B284, F_ALT))
    # Tilted Split Wooden Shipwreck Hull Prow jutting out on West flank!
    for t_i in range(0, 18):
        w = max(1, int(4.5 - t_i * 0.20))
        tilt_y = 2 + int(t_i * 0.48)
        cx_s = -14 + t_i * 0.35
        cz_s = 11 - t_i * 1.15
        for sw in range(-w, w + 1):
            b.set(int(round(cx_s + sw)), tilt_y, int(round(cz_s)), wood)
            if abs(sw) == w:
                b.set(int(round(cx_s + sw)), tilt_y + 1, int(round(cz_s)), wood)
                b.set(int(round(cx_s + sw)), tilt_y + 2, int(round(cz_s)), coral_pink if t_i % 3 == 0 else wood)
    b.tilted_shard((-11.0, 5.0, 3.0), (1.5, 22.0, -3.0), 1.3, 0.4, wood, aqua_glow)
    # Sail yardarm
    b.bridge_3d((-15.0, 18.0, 1.0), (-5.0, 18.0, 1.0), 0.7, mc(0xFFF6E8, F_STONE), wood)

    # Coastal Beacon Lighthouse Tower on East-North Mound (dy = 1..38) + Giant Coral Rib Arches
    for dy in range(1, 28):
        rad = max(3.0, 6.2 - dy * 0.10)
        b.ring(10.0, dy, -4.0, rad, rad - 1.5, sea_brick if (dy // 4) & 1 else sand_st, gap_angles=[(math.pi * 0.5, 0.55)] if dy <= 6 else ())
    b.disc(10.0, 18, -4.0, 8.0, sea_brick, gold)
    b.set_walkable_pad(10, 18, -4, 6, sea_brick, headroom=6)
    b.spiral_stair(10, 1, -4, 18, 7.2, sand_st, inner_pillar=aqua_glow, width=2.6)
    b.put_scnt(0, 1, -11, jp)
    # Lighthouse Beacon Lantern Top (dy = 28..40)
    b.sphere(10.0, 31.0, -4.0, 3.2, aqua_glow, hollow=False)
    b.upturned_eave_roof(10, 35, -4, 6, 0, 5, sea_brick, gold, aqua_glow)

    # Giant Curving Coral Leviathan Spine Arches overarching the plaza!
    for i in range(5):
        ang = i * 0.52 - 0.5
        b.arch_3d((math.cos(ang) * 18.0, 0.0, math.sin(ang) * 18.0), (-math.cos(ang) * 16.0, 16.0, -math.sin(ang) * 14.0), 10.0, 1.8, 0.7, coral_pink, aqua_glow)

    boss_pt = (10, 18, -4)
    miniboss_pts = [(-10, 5, 2)]
    guard_pts = [(5, 0, 8), (-5, 0, 8), (0, 0, -8), (10, 18, 0)]
    trap_pts = [(0, 0, 0), (5, 0, -4)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, sea_brick if pt[1] >= 10 else sand_st, headroom=4)
    return b.to_dungeon_record(
        "drowned_coral_leviathan_3star", 3, ["drowned", "treasure_isles"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_candoria_frosting_spire_3star(sc: dict) -> dict:
    """糖果王国 3★：三层奶油糖霜漩涡城堡（垂坠奶油褶边 + 红白巨型拐杖糖拱门 + 旋转威化天梯）"""
    b = VoxelBuilder()
    wafer = mc(0xE8B474, F_STONE)
    cake_pk = mc(0xFFA6CE, F_ALT)
    frost = mc(0xFFF6FA, F_STONE)
    mint = mc(0x52F0CE, F_GLOW)
    red_c = mc(0xFF426E, F_STONE)
    sugar_g = mc(0xFFEB66, F_GLOW2)
    jp = sc.get("jump_pad") or b""

    b.carve_cyl(0.0, 0.0, 22.0, 1, 28)
    # Tier 1 Cake Base (dy=0..9, R=18)
    for dy in range(0, 10):
        b.disc(0.0, dy, 0.0, 18.0 if dy < 8 else 18.8, cake_pk if dy < 7 else frost, frost)
    # Scalloped dripping frosting overhangs around rim of Tier 1 & Tier 2!
    for ang_i in range(24):
        ang = ang_i * (2.0 * math.pi / 24.0)
        drip_len = 2 + (ang_i % 4)
        for dy in range(9 - drip_len, 10):
            b.set(int(round(math.cos(ang) * 18.5)), dy, int(round(math.sin(ang) * 18.5)), frost)
    # Grand Candy-Cane Twin Entrance Arch on South (+Z)
    b.grand_stair(0, 0, 21, "z", -1, 10, 2, wafer, frost, under_fill=True, carve_headroom=5)
    for sgn in (-1, 1):
        # Striped candy cane pillar + hook over doorway!
        for t_s in range(28):
            ang = t_s * 0.11
            if t_s < 18:
                px, py, pz = sgn * 5.0, float(t_s), 20.0
            else:
                # curve inward at top
                u = (t_s - 18) / 9.0 * math.pi * 0.65
                px = sgn * (5.0 - math.sin(u) * 4.5)
                py = 18.0 + math.cos(u) * 3.5
                pz = 20.0
            col = red_c if ((t_s // 2) & 1) else frost
            b.sphere(px, py, pz, 1.5, col)

    # Tier 2 Mid Cake Sanctum (dy=10..19, R=12.5) + Outer Wafer Spiral Stair
    for dy in range(10, 20):
        b.disc(0.0, dy, 0.0, 12.5 if dy < 18 else 13.2, mc(0x9EE8FF, F_ALT) if dy < 17 else frost, frost)
    b.spiral_stair(0, 10, 0, 19, 14.5, wafer, start_angle=1.2, width=2.8)
    b.put_scnt(0, 10, -14, jp)

    # Tier 3 Top Crown Boss Terrace (dy=20) + Tall Swirl-Sugar Spire Canopy (dy=32..50)
    b.disc(0.0, 20, 0.0, 9.5, frost, mint, cake_pk)
    b.set_walkable_pad(0, 20, 0, 8, frost, headroom=6)
    for i in range(4):
        ang = i * math.pi * 0.5 + 0.78
        b.arch_3d((math.cos(ang) * 8.5, 20.0, math.sin(ang) * 8.5), (0.0, 34.0, 0.0), 4.0, 1.5, 0.9, red_c, frost)
    # Swirl Sugar Crystal Cone Roof (dy = 32..50)
    for sy in range(0, 19):
        rad = max(0.6, 8.5 * (1.0 - sy / 19.0))
        b.disc(0.0, 32 + sy, 0.0, rad, sugar_g if sy >= 15 else (mint if (sy & 1) else cake_pk), frost)

    boss_pt = (0, 20, 0)
    miniboss_pts = [(0, 10, -9)]
    guard_pts = [(10, 10, 0), (-10, 10, 0), (5, 20, 4), (-5, 20, -4)]
    trap_pts = [(6, 10, 6), (-6, 10, -6)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, frost, headroom=4)
    return b.to_dungeon_record(
        "candoria_frosting_spire_3star", 3, ["candoria"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_candoria_cupcake_chalet_1star(sc: dict) -> dict:
    """糖果王国 1★：草莓纸杯蛋糕甜心屋（威化褶皱杯座 + 拐杖糖拱门 + 漩涡双色奶油顶 + 樱桃灯尖顶）"""
    b = VoxelBuilder()
    wafer = mc(0xDDA15E, F_STONE)
    wafer_dk = mc(0xBC6C25, F_ALT)
    frost = mc(0xFFF6FA, F_STONE)
    berry = mc(0xFF5D9E, F_ALT)
    mint = mc(0x6FFFE9, F_GLOW2)
    cane_red = mc(0xFF2E63, F_STONE)
    cherry = mc(0xFF2A55, F_GLOW)
    leaf = mc(0x4EE86E, F_STONE)
    candies = mc(0xFFE066, F_GLOW)

    b.carve_cyl(0.0, 0.0, 15.0, 1, 24)
    # 1. Crispy Wafer Cup Base (dy=0 floor + fluted flaring wall dy=1..8)
    b.disc(0.0, 0, 0.0, 11.2, wafer, wafer_dk, frost)
    for dy in range(1, 9):
        r_out = 9.2 + dy * 0.42
        r_in = r_out - 1.45
        for i in range(84):
            ang = i * (2.0 * math.pi / 84.0)
            is_rib = math.cos(ang * 16.0) > 0.2
            r_top = r_out + (0.65 if is_rib else 0.0)
            col = wafer_dk if is_rib else wafer
            for step in range(int(r_in * 2), int(r_top * 2) + 1):
                rr = step * 0.5
                dx = int(round(math.cos(ang) * rr))
                dz = int(round(math.sin(ang) * rr))
                # Leave crisp North (-Z) entrance gap cleanly open
                if dy <= 6 and dz < -4 and abs(dx) <= 2:
                    continue
                b.set(dx, dy, dz, col)

    # 2. Peppermint Candy-Cane Entrance Archway (-Z) + Front Welcome Apron
    b.disc(0.0, 0, -11.0, 3.2, wafer, cane_red)
    for dx in range(-2, 3):
        for dz in range(-13, -5):
            b.carve_col(dx, dz, 1, 6)
            for dy in range(1, 7):
                b.unset(dx, dy, dz)
    b.arch_3d((-4.2, 0.0, -11.0), (4.2, 0.0, -11.0), 7.5, 1.35, 1.05, cane_red, frost, steps=28)

    # 3. Whipped Frosting Scalloped Collar at Rim (dy=8)
    for i in range(12):
        ang = i * (2.0 * math.pi / 12.0)
        sx = math.cos(ang) * 12.6
        sz = math.sin(ang) * 12.6
        pcol = berry if (i % 3 == 0) else (mint if (i % 3 == 1) else frost)
        b.sphere(sx, 8.4, sz, 1.85, pcol)

    # 4. Hollow Swirled Strawberry-Cream Frosting Dome (dy=9..20)
    for k in range(12):
        dy = 9 + k
        t = k / 11.0
        r_out = max(2.2, 12.0 * math.cos(t * math.pi * 0.45))
        r_in = 0.0 if k >= 10 else max(0.0, r_out - 1.65)
        ro2 = r_out * r_out
        ri2 = r_in * r_in
        rc = int(math.ceil(r_out))
        for dx in range(-rc, rc + 1):
            for dz in range(-rc, rc + 1):
                d2 = dx * dx + dz * dz
                if ri2 <= d2 <= ro2:
                    swirl_ang = (math.atan2(dz, dx) + k * 0.48) % (2.0 * math.pi)
                    band = int(swirl_ang / (2.0 * math.pi / 6.0))
                    if k in (4, 8) and (band & 1) == 1 and d2 >= (r_out - 1.0) ** 2:
                        col = candies
                    elif (band % 3) == 0:
                        col = berry
                    elif (band % 3) == 1:
                        col = frost
                    else:
                        col = mint if (k & 1) else frost
                    b.set(dx, dy, dz, col)

    # 5. Glowing Maraschino Cherry Topper & Mint Leaf Stem (dy=21..25)
    b.sphere(0.0, 22.0, 0.0, 2.2, cherry)
    b.arch_3d((0.0, 23.5, 0.0), (2.2, 25.0, 0.8), 1.4, 0.55, 0.35, leaf, steps=12)

    boss_pt = (0, 0, 2)
    miniboss_pts: list[tuple[int, int, int]] = []
    guard_pts = [(5, 0, -2), (-5, 0, -2)]
    trap_pts = [(0, 0, -5)]
    for pt in [boss_pt, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, frost if pt == boss_pt else wafer, headroom=4)
    return b.to_dungeon_record(
        "candoria_cupcake_chalet_1star", 1, ["candoria"],
        boss_pt, miniboss_pts, guard_pts, trap_pts, rx_pad=1,
    )


def _build_club_celestial_rotunda_3star(sc: dict) -> dict:
    """公会领地 3★：苍穹大理石柱廊圆亭（双层科林斯白玉石柱 + 镂空金肋星象穹顶 + 星光水池花园）"""
    b = VoxelBuilder()
    marble = mc(0xF0ECE2, F_STONE)
    marble_dk = mc(0xD2CCC0, F_ALT)
    gold = mc(0xE6C255, F_GLOW)
    aqua = mc(0x4CEEFF, F_GLOW2)
    blossom = mc(0xFFB3DA, F_ALT)
    jp = sc.get("jump_pad") or b""

    b.carve_cyl(0.0, 0.0, 21.0, 1, 28)
    b.disc(0.0, 0, 0.0, 20.5, marble, gold, marble_dk)
    # Shallow reflecting pool ring around center dais
    b.ring(0.0, 0, 0.0, 11.0, 6.5, (MAT_WATER, 0))
    # 4 Marble Garden Bridges across pool + center starlight shrine
    for sgnx, sgnz in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        b.bridge_3d((sgnx * 5.0, 0.0, sgnz * 5.0), (sgnx * 13.0, 0.0, sgnz * 13.0), 2.0, marble, gold)
    # 12 Marble Columns around outer peristyle supporting Upper Balcony (dy=11)
    for i in range(12):
        ang = i * (2.0 * math.pi / 12.0)
        px, pz = int(round(math.cos(ang) * 16.0)), int(round(math.sin(ang) * 16.0))
        for dy in range(1, 13):
            b.set(px, dy, pz, gold if dy in (1, 11, 12) else marble)
        # Blossom accents at base
        if (i & 1) == 0:
            b.sphere(px * 1.12, 3.0, pz * 1.12, 1.8, blossom)
    # Upper Celestial Gallery Balcony (dy = 12) & Stair/Jump Pad
    b.disc(0.0, 12, 0.0, 15.0, marble, gold, marble_dk)
    b.ring(0.0, 12, 0.0, 15.5, 14.5, gold, gap_angles=[(0.0, 0.35), (math.pi, 0.35)])
    b.spiral_stair(0, 1, 0, 12, 18.0, marble, start_angle=0.5, width=2.8)
    b.put_scnt(0, 1, -13, jp)
    # Open-Ribbed Golden Sky Dome (dy=13..34) with Central Oculus + Floating Star Crystal!
    for i in range(8):
        ang = i * math.pi / 4.0
        sx, sz = math.cos(ang) * 14.5, math.sin(ang) * 14.5
        b.arch_3d((sx, 12.0, sz), (sx * 0.25, 32.0, sz * 0.25), 5.0, 1.4, 0.9, marble, gold)
    b.tilted_ring(0.0, 32.0, 0.0, 4.2, 0.9, 0.0, 0.0, gold, aqua)
    b.sphere(0.0, 27.0, 0.0, 2.2, aqua)

    boss_pt = (0, 12, 0)
    miniboss_pts = [(0, 0, 0)]
    guard_pts = [(13, 0, 0), (-13, 0, 0), (8, 12, 8), (-8, 12, -8)]
    for pt in [boss_pt, *miniboss_pts, *guard_pts]:
        b.set_walkable_pad(pt[0], pt[1], pt[2], 2, marble, headroom=4)
    return b.to_dungeon_record(
        "club_celestial_rotunda_3star", 3, ["club"],
        boss_pt, miniboss_pts, guard_pts, rx_pad=1,
    )


# =========================================================================
# 2. BESPOKE BIOME LANDMARKS (27 Non-Boxy Natural & Architectural Wonders)
# =========================================================================
def _build_all_landmarks() -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}

    def add(bk: str, lm: dict) -> None:
        out.setdefault(bk, []).append(lm)

    # --- TUNDRA (4) ---
    # 1. Tilted Glacier Crystal Cluster (Grand)
    b = VoxelBuilder()
    ice = (MAT_ICE, 0); snow = mc(0xEEF8FF, F_STONE); aurora = mc(0x4EF5FF, F_GLOW2)
    b.disc(0, -2, 0, 6.0, mc(0x415669, F_STONE)); b.disc(0, -1, 0, 5.5, snow)
    for ang, h, r, dr in ((0.2, 28, 2.4, 5.5), (1.7, 21, 1.9, 7.0), (3.1, 24, 2.1, -6.0), (4.6, 17, 1.7, 5.5), (5.5, 14, 1.4, -4.5)):
        b.tilted_shard((math.cos(ang)*2.0, -1.0, math.sin(ang)*2.0), (math.cos(ang)*dr, float(h), math.sin(ang)*dr), r, 0.3, ice, aurora)
    add("tundra", b.to_landmark_record("tundra_glacier_cluster_grand", "grand", obs_r=4))

    # 2. Aurora Ice Obelisk & Floating Halo (Grand)
    b = VoxelBuilder()
    slate = mc(0x36495C, F_STONE)
    b.disc(0, -2, 0, 5.0, slate); b.disc(0, 0, 0, 4.0, snow)
    b.tilted_shard((0, -1, 0), (0, 32, 0), 2.8, 0.4, slate, aurora)
    b.tilted_ring(0.0, 23.0, 0.0, 5.5, 0.85, 0.35, -0.25, ice, aurora)
    add("tundra", b.to_landmark_record("tundra_aurora_obelisk_grand", "grand", obs_r=3))

    # 3. Frozen Stone Arch (Normal)
    b = VoxelBuilder()
    b.arch_3d((-6.0, -2.0, 0.0), (6.0, -2.0, 0.0), 13.0, 1.8, 1.8, slate, ice, pointed=True)
    b.tilted_shard((-5.0, 0.0, 0.0), (-2.0, 8.0, 1.0), 1.3, 0.3, ice, aurora)
    add("tundra", b.to_landmark_record("tundra_frost_arch_01", "normal", obs_r=3))

    # 4. Snow-Laden Nordic Pine (Normal)
    b = VoxelBuilder()
    wood = (MAT_WOOD, 0)
    for dy in range(-2, 16):
        b.set(0, dy, 0, wood)
    for tier_y, rad in ((4, 5.5), (8, 4.5), (12, 3.3), (15, 2.0)):
        b.disc(0, tier_y, 0, rad, mc(0x2D5E4C, F_STONE))
        b.disc(0, tier_y + 1, 0, rad - 0.6, snow)
    add("tundra", b.to_landmark_record("tundra_nordic_pine_01", "normal", obs_r=2))

    # --- JURASSIC (4) ---
    bone = mc(0xEDE3CA, F_STONE); amber = mc(0xFFA21A, F_GLOW); fern = mc(0x458A32, F_STONE); stem = (MAT_WOOD, 0)
    # 1. Giant Colossal Dinosaur Ribcage Arch (Grand)
    b = VoxelBuilder()
    for rz in (-5.0, 0.0, 5.0):
        b.arch_3d((-7.0, -2.0, rz), (7.0, -2.0, rz), 16.0 - abs(rz) * 0.5, 1.5, 1.5, bone, mc(0xC7BA9C, F_ALT))
    b.arch_3d((0.0, 14.0, -6.0), (0.0, 14.0, 6.0), 2.0, 1.3, 1.3, bone)
    add("jurassic", b.to_landmark_record("jurassic_dino_rib_arch_grand", "grand", obs_r=4))

    # 2. Giant Canopy Cycad Fern-Palm (Grand)
    b = VoxelBuilder()
    b.arch_3d((0.0, -2.0, 0.0), (3.5, 25.0, -2.0), 2.0, 2.3, 1.1, stem, mc(0x6E5035, F_ALT))
    for i in range(7):
        ang = i * (2.0 * math.pi / 7.0)
        ex, ez = 3.5 + math.cos(ang) * 10.5, -2.0 + math.sin(ang) * 10.5
        b.arch_3d((3.5, 25.0, -2.0), (ex, 21.0, ez), 4.0, 1.3, 0.5, fern, mc(0x90D438, F_ALT))
    add("jurassic", b.to_landmark_record("jurassic_giant_fern_grand", "grand", obs_r=3))

    # 3. Steaming Amber Geyser Spire (Normal)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 4.5, mc(0x525E3B, F_STONE)); b.tilted_shard((0, -1, 0), (1.0, 14.0, 0.0), 2.4, 0.4, amber, mc(0xFFE066, F_GLOW2))
    add("jurassic", b.to_landmark_record("jurassic_amber_geyser_01", "normal", obs_r=3))

    # 4. Sculpted Prehistoric Cycad Tree (Normal)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 3.4, mc(0x525E3B, F_STONE))
    b.arch_3d((0.0, -1.0, 0.0), (1.2, 10.5, 0.6), 1.0, 1.5, 0.7, stem, mc(0x6E5035, F_ALT))
    for i in range(6):
        ang = i * (2.0 * math.pi / 6.0)
        b.arch_3d((1.2, 10.5, 0.6), (1.2 + math.cos(ang) * 5.8, 7.6, 0.6 + math.sin(ang) * 5.8), 2.2, 0.85, 0.35, fern, mc(0x90D438, F_ALT))
    b.sphere(1.2, 11.4, 0.6, 1.1, amber)
    add("jurassic", b.to_landmark_record("jurassic_cycad_tree_01", "normal", obs_r=3))

    # 5. Mossy Fossil Vertebrae Ridge (Normal)
    b = VoxelBuilder()
    moss_st = mc(0x4C7338, F_STONE)
    b.disc(0, -2, 0, 4.2, moss_st, mc(0x696D54, F_STONE))
    for idx, (ox, oz, yaw, h) in enumerate(((-2.5, -2.0, 0.4, 7.5), (0.0, 0.0, 1.1, 10.0), (2.4, 1.8, 1.8, 6.8))):
        b.tilted_shard((ox, -1.0, oz), (ox + math.cos(yaw) * 1.8, h, oz + math.sin(yaw) * 1.8), 1.4, 0.32, bone, moss_st if idx != 1 else amber)
    add("jurassic", b.to_landmark_record("jurassic_fossil_spine_01", "normal", obs_r=3))

    # 6. Amber-Veined Jungle Boulder Cluster (Normal)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 4.6, moss_st)
    b.sphere(-1.0, 1.2, 0.5, 3.0, mc(0x696D54, F_STONE))
    b.sphere(1.8, 0.6, -1.2, 2.2, moss_st)
    b.tilted_shard((0.4, 1.0, 0.2), (1.2, 7.8, -0.4), 1.3, 0.3, amber, mc(0xFFE066, F_GLOW2))
    add("jurassic", b.to_landmark_record("jurassic_jungle_boulder_01", "normal", obs_r=3))

    # --- DROWNED & TREASURE ISLES (4 shared maritime wonders) ---
    coral = mc(0xFF6B8B, F_STONE); aqua = mc(0x3CF0FF, F_GLOW2); sand_st = mc(0xDEC996, F_STONE)
    # 1. Giant Sea-Arch Coral Spire (Grand)
    b = VoxelBuilder()
    b.arch_3d((-7.0, -2.0, 0.0), (7.0, -2.0, 0.0), 19.0, 2.4, 1.9, coral, aqua)
    b.tilted_shard((0.0, 16.0, 0.0), (1.5, 11.0, -1.0), 1.6, 0.3, sand_st, aqua)
    lm_coral = b.to_landmark_record("sea_coral_arch_grand", "grand", obs_r=4)

    # 2. Half-Sunken Shipwreck Mast & Bow (Grand)
    b = VoxelBuilder()
    b.tilted_shard((-4.0, -2.0, -4.0), (8.0, 11.0, 8.0), 3.0, 1.2, stem, sand_st)
    b.tilted_shard((0.0, 0.0, 0.0), (1.0, 22.0, -1.0), 1.0, 0.35, stem, aqua)
    b.bridge_3d((-5.0, 15.0, 0.0), (5.0, 15.0, 0.0), 0.6, mc(0xFFF6E8, F_STONE), stem)
    lm_ship = b.to_landmark_record("sea_shipwreck_mast_grand", "grand", obs_r=4)

    # 3. Leaning Tropical Palm Cluster (Normal)
    b = VoxelBuilder()
    b.arch_3d((0.0, -2.0, 0.0), (4.5, 16.0, 2.0), 1.5, 1.2, 0.8, stem)
    for i in range(5):
        ang = i * (2.0 * math.pi / 5.0)
        b.arch_3d((4.5, 16.0, 2.0), (4.5 + math.cos(ang)*6.5, 13.0, 2.0 + math.sin(ang)*6.5), 2.5, 0.8, 0.4, mc(0x47B84F, F_STONE))
    lm_palm = b.to_landmark_record("sea_tropical_palm_01", "normal", obs_r=2)

    # 4. Glowing Sea-Lantern Buoy Shrine (Normal)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 3.4, sand_st, mc(0x2E737D, F_STONE))
    b.tilted_shard((0.0, -1.0, 0.0), (0.3, 9.5, -0.2), 1.7, 0.65, mc(0x2E737D, F_STONE), aqua)
    b.sphere(0.3, 11.0, -0.2, 1.9, aqua)
    b.tilted_ring(0.3, 11.0, -0.2, 2.9, 0.5, 0.12, -0.15, coral, aqua)
    lm_buoy = b.to_landmark_record("sea_lantern_shrine_01", "normal", obs_r=2)

    for sea_bk in ("drowned", "treasure_isles"):
        for lm in (lm_coral, lm_ship, lm_palm, lm_buoy):
            add(sea_bk, lm)

    # --- CANDORIA (3) ---
    frost = mc(0xFFF6FA, F_STONE); red_c = mc(0xFF426E, F_STONE); pink = mc(0xFFA6CE, F_ALT); mint = mc(0x52F0CE, F_GLOW)
    # 1. Colossal Swirl Lollipop (Grand)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 2.6, pink, frost)
    b.tilted_shard((0.0, -1.0, 0.0), (0.0, 17.0, 0.0), 0.75, 0.65, frost)
    for dy in range(-8, 9):
        for dx in range(-8, 9):
            d = math.hypot(dx, dy)
            if d <= 8.2:
                ang = math.atan2(dy, dx)
                sw = int((d * 0.45 + ang * 1.3)) & 1
                col = red_c if sw else frost
                b.set(dx, 24 + dy, 0, col)
                if d <= 7.1:
                    b.set(dx, 24 + dy, 1, col)
                    b.set(dx, 24 + dy, -1, col)
    add("candoria", b.to_landmark_record("candoria_giant_lollipop_grand", "grand", obs_r=2))

    # 2. Giant Striped Candy-Cane Arch (Grand)
    b = VoxelBuilder()
    b.arch_3d((-6.0, -2.0, 0.0), (6.0, -2.0, 0.0), 21.0, 1.8, 1.8, red_c, frost)
    add("candoria", b.to_landmark_record("candoria_candycane_arch_grand", "grand", obs_r=3))

    # 3. Frosted Cupcake Gazebo (Normal)
    b = VoxelBuilder()
    b.disc(0, -2, 0, 5.0, mc(0xE8B474, F_STONE)); b.mushroom_cap(0, 3, 0, 5.5, 5.0, frost, mint, pink)
    b.sphere(0, 9, 0, 1.4, red_c)
    add("candoria", b.to_landmark_record("candoria_cupcake_gazebo_01", "normal", obs_r=4))

    # --- DRAGONFIRE (3) ---
    obs = (MAT_OBSIDIAN, 0); magma = mc(0xFF4D00, F_GLOW2); ash_st = mc(0x362C33, F_STONE)
    b = VoxelBuilder()
    b.arch_3d((-6.0, -2.0, 0.0), (-2.0, 26.0, -3.0), 4.0, 2.3, 0.4, obs, magma)
    b.arch_3d((6.0, -2.0, 0.0), (2.0, 26.0, -3.0), 4.0, 2.3, 0.4, obs, magma)
    add("dragonfire", b.to_landmark_record("dragonfire_twin_horns_grand", "grand", obs_r=4))

    b = VoxelBuilder()
    b.tilted_shard((0, -2, 0), (1.0, 30.0, 0.0), 3.6, 0.5, obs, magma)
    b.tilted_shard((2, 0, 2), (4.0, 16.0, 3.0), 1.8, 0.4, ash_st, magma)
    add("dragonfire", b.to_landmark_record("dragonfire_magma_spire_grand", "grand", obs_r=4))

    b = VoxelBuilder()
    b.disc(0, -2, 0, 3.5, ash_st, magma)
    b.tilted_shard((0.0, -1.0, 0.0), (0.6, 8.5, -0.4), 1.9, 0.45, obs, magma)
    b.sphere(0.6, 9.8, -0.4, 1.9, magma)
    b.tilted_ring(0.6, 6.0, -0.4, 3.0, 0.65, 0.2, 0.15, obs, magma)
    add("dragonfire", b.to_landmark_record("dragonfire_ember_monolith_01", "normal", obs_r=2))

    # --- CLUB (3) ---
    marble = mc(0xEFECE6, F_STONE); gold = mc(0xD6B458, F_GLOW); sakura = mc(0xFFB3D9, F_STONE)
    b = VoxelBuilder()
    b.arch_3d((-4.0, -2.0, 0.0), (4.0, 15.0, 0.0), 3.0, 1.5, 0.9, stem)
    b.mushroom_cap(3.5, 14.0, 0.0, 8.5, 6.0, sakura, mc(0xFFDBEE, F_ALT), sakura, tilt_x=0.1)
    add("club", b.to_landmark_record("club_sakura_archtree_grand", "grand", obs_r=3))

    b = VoxelBuilder()
    b.disc(0, -2, 0, 6.0, marble, gold)
    for ang in (0.78, 2.35, 3.92, 5.49):
        b.arch_3d((math.cos(ang)*4.5, 0.0, math.sin(ang)*4.5), (0.0, 13.0, 0.0), 2.5, 0.9, 0.8, marble, gold)
    b.sphere(0, 14, 0, 1.6, aqua)
    add("club", b.to_landmark_record("club_fountain_pavilion_grand", "grand", obs_r=4))

    b = VoxelBuilder()
    b.tilted_shard((0, -2, 0), (0, 16, 0), 1.8, 0.5, marble, gold)
    add("club", b.to_landmark_record("club_lantern_obelisk_01", "normal", obs_r=2))

    # --- FAEFOREST (2) ---
    teal_cap = mc(0x32C4A8, F_ALT); vio_cap = mc(0x8852F5, F_ALT); gill = mc(0x66FFE0, F_GLOW2)
    b = VoxelBuilder()
    b.arch_3d((-2.0, -2.0, 0.0), (1.0, 19.0, 0.0), 1.5, 1.8, 1.0, stem)
    b.mushroom_cap(1.0, 18.0, 0.0, 9.5, 7.0, teal_cap, gill, gill)
    b.mushroom_cap(-5.0, 11.0, 3.0, 5.5, 4.5, vio_cap, gill, gill, tilt_z=0.1)
    add("faeforest", b.to_landmark_record("faeforest_twin_moonshroom_grand", "grand", obs_r=3))

    b = VoxelBuilder()
    b.arch_3d((-5.0, -2.0, 0.0), (5.0, -2.0, 0.0), 12.0, 1.4, 1.4, stem, gill)
    add("faeforest", b.to_landmark_record("faeforest_fairy_arch_01", "normal", obs_r=3))

    # --- CURSEDVALE (2) ---
    deadwood = mc(0x3B2F4D, F_STONE); necro = mc(0x84FF4E, F_GLOW2); pumpkin = mc(0xFF7B1C, F_GLOW)
    b = VoxelBuilder()
    b.arch_3d((-6.0, -2.0, 0.0), (5.0, -2.0, 0.0), 18.0, 1.9, 1.5, deadwood, necro, pointed=True)
    b.sphere(-4.0, 9.0, 0.0, 1.4, necro); b.sphere(4.0, 9.0, 0.0, 1.4, necro)
    add("cursedvale", b.to_landmark_record("cursedvale_lantern_arch_grand", "grand", obs_r=3))

    b = VoxelBuilder()
    b.disc(0, -2, 0, 3.5, deadwood); b.sphere(0, 3, 0, 2.6, pumpkin); b.set(0, 6, 0, necro)
    add("cursedvale", b.to_landmark_record("cursedvale_pumpkin_cairn_01", "normal", obs_r=3))

    # --- NEONCITY (2) ---
    cyber_m = mc(0x182238, F_METAL); cyan = mc(0x00F0FF, F_GLOW2); mag = mc(0xFF2CE6, F_GLOW2)
    b = VoxelBuilder()
    b.arch_3d((-7.0, -2.0, 0.0), (7.0, -2.0, 0.0), 21.0, 1.6, 1.6, cyber_m, cyan)
    b.tilted_ring(0.0, 17.0, 0.0, 4.8, 0.8, 0.4, 0.0, mag, cyan)
    add("neoncity", b.to_landmark_record("neoncity_holo_gate_grand", "grand", obs_r=3))

    b = VoxelBuilder()
    b.tilted_shard((0, -2, 0), (0, 16, 0), 1.8, 0.5, cyber_m, cyan)
    add("neoncity", b.to_landmark_record("neoncity_conduit_pylon_01", "normal", obs_r=2))

    return out


# =========================================================================
# 3. BESPOKE BIOME SPAWN SANCTUARIES (10 Distinctive Worlds)
# =========================================================================
def _build_spawn_sanctuary(
    ss_id: str,
    primary: tuple[int, int],
    secondary: tuple[int, int],
    trim: tuple[int, int],
    glow: tuple[int, int],
    style: str,
    sc: dict,
) -> dict:
    """Build a sculpted biome spawn sanctuary with flat r<=9 plaza (`dy=0`) & open cardinal gates."""
    b = VoxelBuilder()
    b.carve_cyl(0.0, 0.0, 18.5, 1, 24)
    # Continuous solid plaza floor r <= 12 (NPCs & player safe zone!)
    b.disc(0.0, 0, 0.0, 12.0, primary, trim, secondary)
    b.ring(0.0, 0, 0.0, 15.5, 11.5, secondary, gap_angles=[(0.0, 0.35), (math.pi * 0.5, 0.35), (math.pi, 0.35), (math.pi * 1.5, 0.35)])
    # Center glowing compass motif embedded flush into floor at dy=0
    for r_l in range(2, 7):
        b.set(r_l, 0, 0, trim); b.set(-r_l, 0, 0, trim)
        b.set(0, 0, r_l, trim); b.set(0, 0, -r_l, trim)
    b.set(0, 0, 0, glow)

    # Four cardinal monumental entrances (at r = 11.5..15.5, opening width >= 6!)
    # Each style sculpts both unique cardinal gates AND a distinctive overhead crown silhouette.
    for axis_i in range(4):
        ang = axis_i * (math.pi * 0.5)
        ca, sa = math.cos(ang), math.sin(ang)
        px, pz = -sa, ca  # perpendicular
        gx, gz = ca * 13.0, sa * 13.0
        p_left = (gx + px * 4.2, 0.0, gz + pz * 4.2)
        p_right = (gx - px * 4.2, 0.0, gz - pz * 4.2)
        if style == "torii":
            for dy in range(1, 13):
                b.set(int(round(p_left[0])), dy, int(round(p_left[2])), secondary)
                b.set(int(round(p_right[0])), dy, int(round(p_right[2])), secondary)
            b.bridge_3d((p_left[0] - px * 2.5, 12.5, p_left[2] - pz * 2.5), (p_right[0] + px * 2.5, 12.5, p_right[2] + pz * 2.5), 1.0, trim, glow, arch_lift=2.2)
            b.bridge_3d((p_left[0], 8.5, p_left[2]), (p_right[0], 8.5, p_right[2]), 0.8, primary, trim)
        elif style == "shards":
            b.tilted_shard(p_left, (-px * 2.0 - ca * 1.5, 17.5, -pz * 2.0 - sa * 1.5), 1.8, 0.35, primary, glow)
            b.tilted_shard(p_right, (px * 2.0 - ca * 1.5, 17.5, pz * 2.0 - sa * 1.5), 1.8, 0.35, trim, glow)
        elif style == "horns":
            b.arch_3d(p_left, (ca * 7.5 + px * 1.5, 19.0, sa * 7.5 + pz * 1.5), 3.2, 1.7, 0.3, secondary, glow)
            b.arch_3d(p_right, (ca * 7.5 - px * 1.5, 19.0, sa * 7.5 - pz * 1.5), 3.2, 1.7, 0.3, trim, glow)
        elif style == "shrooms":
            for sgn_pt in (p_left, p_right):
                for dy in range(1, 10):
                    b.set(int(round(sgn_pt[0])), dy, int(round(sgn_pt[2])), secondary)
                b.mushroom_cap(sgn_pt[0], 9.5, sgn_pt[2], 4.2, 3.6, trim, glow, glow)
        elif style == "candoria":
            # Striped peppermint candy-cane archways + frosted turret finials
            b.arch_3d(p_left, p_right, 11.5, 1.4, 1.4, primary, trim)
            b.disc(gx, 13, gz, 2.2, secondary, trim, glow)
            b.sphere(gx, 16.0, gz, 1.6, glow)
        elif style == "coral":
            # Curved sea-coral gate fins + buoy beacon lantern
            b.arch_3d(p_left, (gx, 13.5, gz), 2.5, 1.3, 0.5, trim, glow)
            b.arch_3d(p_right, (gx, 13.5, gz), 2.5, 1.3, 0.5, secondary, glow)
            b.sphere(gx, 15.0, gz, 1.4, glow)
        elif style == "rotunda":
            # Classical twin marble columns topped with pediment cornice
            for pt in (p_left, p_right):
                for dy in range(1, 11):
                    b.set(int(round(pt[0])), dy, int(round(pt[2])), primary)
                b.set(int(round(pt[0])), 11, int(round(pt[2])), trim)
            b.bridge_3d((p_left[0] - px * 1.2, 11.0, p_left[2] - pz * 1.2), (p_right[0] + px * 1.2, 11.0, p_right[2] + pz * 1.2), 1.1, secondary, trim, arch_lift=2.6)
        else:  # gothic
            b.arch_3d(p_left, p_right, 12.5, 1.5, 0.8, secondary, glow, pointed=True)
            b.tilted_shard((gx, 13.0, gz), (-ca * 1.5, 7.0, -sa * 1.5), 1.1, 0.25, trim, glow)

    # Distinct per-style Overhead Crown (keeping central beam axis r <= 3.5 wide open!)
    if style == "torii":
        b.upturned_eave_roof(0, 17, 0, 11, 4, 4, secondary, trim, glow)
        b.carve_cyl(0.0, 0.0, 4.0, 14, 24)
    elif style == "shards":
        b.tilted_ring(0.0, 19.0, 0.0, 9.5, 1.1, 0.42, 0.18, trim, glow)
        b.tilted_ring(0.0, 22.0, 0.0, 7.0, 0.9, -0.38, -0.22, glow, primary)
    elif style == "horns":
        b.tilted_ring(0.0, 19.0, 0.0, 8.2, 1.0, 0.0, 0.0, trim, glow)
        for d_ang in (0.785, 2.356, 3.927, 5.498):
            ca_d, sa_d = math.cos(d_ang), math.sin(d_ang)
            b.tilted_shard((ca_d * 10.5, 11.0, sa_d * 10.5), (-ca_d * 5.3, 15.0, -sa_d * 5.3), 1.4, 0.35, secondary, glow)
    elif style == "shrooms":
        for d_ang in (0.785, 2.356, 3.927, 5.498):
            ca_d, sa_d = math.cos(d_ang), math.sin(d_ang)
            b.arch_3d((ca_d * 13.5, 1.0, sa_d * 13.5), (ca_d * 6.5, 19.0, sa_d * 6.5), 2.5, 1.3, 0.9, secondary, trim)
            b.mushroom_cap(ca_d * 7.5, 20.0, sa_d * 7.5, 5.0, 4.0, trim, glow, glow)
    elif style == "candoria":
        b.tilted_ring(0.0, 18.0, 0.0, 7.8, 1.1, 0.0, 0.0, secondary, glow)
        for d_ang in (0.785, 2.356, 3.927, 5.498):
            ca_d, sa_d = math.cos(d_ang), math.sin(d_ang)
            b.sphere(ca_d * 8.0, 21.0, sa_d * 8.0, 2.2, trim)
        b.tilted_ring(0.0, 24.0, 0.0, 5.5, 0.9, 0.0, 0.0, glow, primary)
    elif style == "coral":
        b.tilted_ring(0.0, 16.5, 0.0, 8.5, 1.1, 0.0, 0.0, secondary, glow)
        b.tilted_ring(0.0, 21.5, 0.0, 6.0, 1.0, 0.25, 0.0, trim, glow)
    elif style == "rotunda":
        b.tilted_ring(0.0, 14.5, 0.0, 10.4, 1.2, 0.0, 0.0, primary, trim)
        for d_ang in (0.785, 2.356, 3.927, 5.498):
            ca_d, sa_d = math.cos(d_ang), math.sin(d_ang)
            b.arch_3d((ca_d * 10.5, 14.5, sa_d * 10.5), (ca_d * 4.5, 23.5, sa_d * 4.5), 3.0, 1.2, 0.9, trim, glow)
        b.tilted_ring(0.0, 23.5, 0.0, 4.6, 0.85, 0.0, 0.0, trim, glow)
    else:  # gothic
        for d_ang in (0.785, 2.356, 3.927, 5.498):
            ca_d, sa_d = math.cos(d_ang), math.sin(d_ang)
            b.arch_3d((ca_d * 13.8, 1.0, sa_d * 13.8), (ca_d * 4.8, 22.5, sa_d * 4.8), 3.5, 1.5, 0.85, secondary, glow, pointed=True)
        b.tilted_ring(0.0, 23.5, 0.0, 5.5, 0.9, 0.0, 0.0, glow, trim)

    # Diagonal torches at r=10
    bk_hint = ss_id.replace("spawn_", "")
    t_sd = _get_sc(sc, "torches", bk_hint)
    if t_sd:
        for ddx, ddz in ((-8, -8), (8, -8), (-8, 8), (8, 8)):
            b.put_scnt(ddx, 1, ddz, t_sd)

    return b.to_spawn_record(ss_id, plaza_r=11, include_beam=True)


def _build_all_spawn_sanctuaries(sc: dict) -> dict[str, dict]:
    specs = [
        ("spawn_dragonfire", mc(0x2B2229, F_STONE), mc(0x47333A, F_ALT), mc(0xB8381E, F_STONE), mc(0xFF6A1A, F_GLOW2), "horns"),
        ("spawn_candoria",   mc(0xFFF5E4, F_STONE), mc(0xFFA6CE, F_ALT), mc(0xFF426E, F_STONE), mc(0x52F0CE, F_GLOW2), "candoria"),
        ("spawn_neoncity",   mc(0x161D2E, F_METAL), mc(0x273552, F_STONE), mc(0xFF2CE6, F_GLOW), mc(0x00F0FF, F_GLOW2), "shards"),
        ("spawn_faeforest",  mc(0x487D6B, F_STONE), (MAT_WOOD, 0),        mc(0x32C4A8, F_ALT),  mc(0x66FFE0, F_GLOW2), "shrooms"),
        ("spawn_cursedvale", mc(0x362B47, F_STONE), mc(0x241B30, F_ALT), mc(0x5E7842, F_STONE), mc(0x84FF4E, F_GLOW2), "gothic"),
        ("spawn_spires",     mc(0xCFCAC0, F_STONE), mc(0xC43838, F_STONE), mc(0x2D8A68, F_STONE), mc(0xFFD15C, F_GLOW2), "torii"),
        ("spawn_tundra",     mc(0xDCEEFB, F_STONE), mc(0x415669, F_ALT), (MAT_ICE, 0),          mc(0x4AF5FF, F_GLOW2), "shards"),
        ("spawn_jurassic",   mc(0x6D6A54, F_STONE), mc(0x4E613D, F_ALT), mc(0xEAE0C8, F_STONE), mc(0xFFA21A, F_GLOW2), "horns"),
        ("spawn_drowned",    mc(0xDFCFA0, F_STONE), mc(0x2E737D, F_STONE), mc(0xFF6B8B, F_ALT), mc(0x3CF0FF, F_GLOW2), "coral"),
        ("spawn_club",       mc(0xEFECE6, F_STONE), mc(0xD2CCC0, F_ALT), mc(0xD6B458, F_STONE), mc(0xFFB3DA, F_GLOW2), "rotunda"),
    ]
    out: dict[str, dict] = {}
    for spec in specs:
        rec = _build_spawn_sanctuary(*spec, sc=sc)
        out[spec[0]] = rec
    out["spawn_treasure_isles"] = out["spawn_drowned"]
    return out


# =========================================================================
# 4. PUBLIC REGISTRY ENTRYPOINT CALLED BY world_terrain._get_world_structures
# =========================================================================
def build_all_custom_designs(safe_scnt: dict | None = None) -> dict:
    """Compile all bespoke sculptural dungeons, landmarks, and spawn sanctuaries."""
    t0 = time.perf_counter()
    sc = safe_scnt or {}
    dungeons = [
        _build_jurassic_rex_skull_sanctum_3star(sc),
        _build_jurassic_amber_nest_1star(sc),
        _build_tundra_glacier_crown_3star(sc),
        _build_tundra_frost_runestone_1star(sc),
        _build_neoncity_cyber_arcology_3star(sc),
        _build_neoncity_holo_relay_1star(sc),
        _build_faeforest_mooncap_citadel_3star(sc),
        _build_faeforest_glowshroom_grotto_1star(sc),
        _build_dragonfire_obsidian_maw_1star(sc),
        _build_cursedvale_gothic_belfry_1star(sc),
        _build_spires_cloud_pavilion_1star(sc),
        _build_shadow_eclipse_cathedral_3star(sc),
        _build_drowned_coral_leviathan_3star(sc),
        _build_candoria_frosting_spire_3star(sc),
        _build_candoria_cupcake_chalet_1star(sc),
        _build_club_celestial_rotunda_3star(sc),
    ]
    landmarks = _build_all_landmarks()
    spawns = _build_all_spawn_sanctuaries(sc)
    return {
        "dungeons": dungeons,
        "landmarks": landmarks,
        "spawns": spawns,
        "build_ms": (time.perf_counter() - t0) * 1000.0,
    }


RECIPE_BIOMES = [
    "highlands", "faeforest", "cursedvale", "tundra", "jurassic",
    "dragonfire", "candoria", "neoncity", "desert", "spires",
    "shadow", "drowned", "geode",
]


def _build_recipe_scroll_pagoda(sc: dict) -> dict:
    """配方卷轴地下城 01：匠神飞檐卷轴神龛（八角石台 + 鎏金雕柱 + 飞檐重檐 + 悬浮符文环）"""
    b = VoxelBuilder()
    stone = mc(0x6C6658, F_STONE)
    stone_dk = mc(0x474238, F_ALT)
    gold = mc(0xD9A438, F_METAL)
    wood = mc(0x6E3B26, F_MATTE)
    roof = mc(0x2F5D7A, F_ALT)
    glow = mc(0x48E5FF, F_GLOW)
    amber = mc(0xFFBE3B, F_GLOW2)
    torch = _get_sc(sc, "torches", "highlands")

    # Carve clear cylinder above plaza so terrain hills never intersect
    b.carve_cyl(0.0, 0.0, 12.2, 1, 22)

    # Stepped octagonal courtyard (dy=0, radius 11) + outer step (dy=-1, radius 12)
    for dx in range(-12, 13):
        for dz in range(-12, 13):
            oct_d = max(abs(dx), abs(dz), int((abs(dx) + abs(dz)) * 0.72))
            if oct_d <= 12:
                b.set(dx, -1, dz, stone_dk)
            if oct_d <= 10:
                ch = ((dx >> 1) + (dz >> 1)) & 1
                b.set(dx, 0, dz, stone if ch else stone_dk)

    # Wide gold-trimmed central walkway cross + raised 2-tier altar (dy=1..2)
    for r in range(-9, 10):
        b.set(r, 0, 0, gold)
        b.set(0, 0, r, gold)
    for dx in range(-3, 4):
        for dz in range(-3, 4):
            d2 = max(abs(dx), abs(dz))
            if d2 <= 3:
                b.set(dx, 1, dz, gold if d2 == 3 else stone)
            if d2 <= 1:
                b.set(dx, 2, dz, amber if (dx == 0 and dz == 0) else gold)

    # 4 Corner Sculpted Pillars with buttress bases & torch sconces
    for sx in (-6, 6):
        for sz in (-6, 6):
            for dy in range(1, 10):
                b.set(sx, dy, sz, gold if dy in (1, 5, 9) else stone_dk)
                if dy <= 2:
                    b.set(sx - (1 if sx > 0 else -1), dy, sz, stone)
                    b.set(sx, dy, sz - (1 if sz > 0 else -1), stone)
            b.set(sx, 6, sz, glow)
            b.put_scnt(sx, 3, sz, torch)

    # Curved beams & Upturned Double-Eave Pagoda Roof
    for axis_pt in ((-6, 9, -6), (6, 9, -6), (6, 9, 6), (-6, 9, 6)):
        b.bridge_3d(axis_pt, (0, 11, 0), 0.7, wood, gold, arch_lift=1.2)
    b.upturned_eave_roof(0, 9, 0, 10, 3, 4, roof, gold, glow)
    b.upturned_eave_roof(0, 13, 0, 6, 1, 3, roof, amber, glow)
    for dy in range(15, 19):
        b.set(0, dy, 0, gold if dy < 18 else amber)
    b.tilted_ring(0.0, 17.0, 0.0, 5.2, 0.75, 0.35, -0.25, glow, amber)

    # Ensure headroom around boss & guard pads
    for ay in range(3, 8):
        b.unset(0, ay, 0)
    for gx, gz in ((-5, 5), (5, -5)):
        for ay in range(1, 5):
            b.unset(gx, ay, gz)

    rec = b.to_dungeon_record(
        "custom_recipe_shrine_01",
        tier=1,
        biomes=list(RECIPE_BIOMES),
        boss_point=(0, 2, 0),
        guard_points=[(-5, 0, 5), (5, 0, -5)],
        rx_pad=0,
    )
    rec["is_recipe"] = True
    return rec


def _build_recipe_scroll_rotunda(sc: dict) -> dict:
    """配方卷轴地下城 02：秘法晶碑藏经亭（阶梯圆坛 + 斜插水晶簇 + 十字拱顶 + 光环）"""
    b = VoxelBuilder()
    marble = mc(0xDEDBD0, F_STONE)
    slate = mc(0x3D4657, F_METAL)
    teal = mc(0x2EA6A0, F_ALT)
    gold = mc(0xE8B944, F_METAL)
    crystal = mc(0x5FF5FF, F_GLOW2)
    torch = _get_sc(sc, "torches", "faeforest")

    b.carve_cyl(0.0, 0.0, 12.2, 1, 22)

    # Stepped circular dais (dy=-1 radius 11.5, dy=0 radius 9.5)
    b.disc(0.0, -1, 0.0, 11.2, slate, gold)
    b.disc(0.0, 0, 0.0, 9.4, marble, teal, slate)
    # Raised inner sanctum pad (dy=1, radius 2.6)
    b.disc(0.0, 1, 0.0, 2.5, gold, marble)
    b.set(0, 1, 0, crystal)

    # 4 Oblique outer crystal shards leaning inward + cardinal pillars
    for sx, sz in ((-8, -8), (8, -8), (-8, 8), (8, 8)):
        b.tilted_shard((float(sx), 0.0, float(sz)), (-sx * 0.45, 11.0, -sz * 0.45), 1.4, 0.45, teal, crystal)
    for px, pz in ((-6, 0), (6, 0), (0, -6), (0, 6)):
        # Leave central 3-wide paths open; frame them at offsets +-3
        pass
    for sx, sz in ((-5, -3), (-5, 3), (5, -3), (5, 3), (-3, -5), (3, -5), (-3, 5), (3, 5)):
        for dy in range(1, 8):
            b.set(sx, dy, sz, gold if dy in (1, 7) else marble)
    # Orthogonal arches crossing above altar
    b.arch_3d((-5.0, 7.0, 0.0), (5.0, 7.0, 0.0), 5.5, 0.9, 0.5, marble, crystal)
    b.arch_3d((0.0, 7.0, -5.0), (0.0, 7.0, 5.0), 5.5, 0.9, 0.5, slate, gold)
    b.tilted_ring(0.0, 14.5, 0.0, 4.6, 0.7, -0.32, 0.28, crystal, gold)
    b.sphere(0.0, 16.5, 0.0, 1.5, crystal)

    # Torches flanking diagonal entrances
    b.put_scnt(-4, 2, -4, torch)
    b.put_scnt(4, 2, 4, torch)

    for ay in range(2, 7):
        b.unset(0, ay, 0)
    for gx, gz in ((-4, -4), (4, 4)):
        b.set(gx, 0, gz, slate)
        for ay in range(1, 5):
            b.unset(gx, ay, gz)

    rec = b.to_dungeon_record(
        "custom_recipe_shrine_02",
        tier=1,
        biomes=list(RECIPE_BIOMES),
        boss_point=(0, 1, 0),
        guard_points=[(-4, 0, -4), (4, 0, 4)],
        rx_pad=0,
    )
    rec["is_recipe"] = True
    return rec


def _build_custom_recipe_dungeons(sc: dict) -> list[dict]:
    return [
        _build_recipe_scroll_pagoda(sc),
        _build_recipe_scroll_rotunda(sc),
    ]


def register_custom_structures(loaded: dict) -> dict:
    """Merge bespoke sculptural dungeons, landmarks & spawn sanctuaries into `world_terrain`'s `_STRUCT_CACHE`."""
    safe_scnt = {
        "jump_pad": loaded.get("jump_pad_scnt") or b"",
        "ladder": loaded.get("ladder_scnt") or b"",
        "torches": loaded.get("torches") or {},
        "deco": loaded.get("deco") or {},
    }
    bundle = build_all_custom_designs(safe_scnt)
    recipe_dngs = _build_custom_recipe_dungeons(safe_scnt)

    by_id = loaded.setdefault("dungeons_by_id", {})
    by_biome = loaded.setdefault("dungeons_by_biome", {})
    for rec in bundle["dungeons"]:
        did = rec["id"]
        by_id[did] = rec
        for bk in rec["biomes"]:
            blist = by_biome.setdefault(bk, [])
            # Avoid duplicates while prioritizing custom native architecture
            blist[:] = [d for d in blist if d.get("id") != did]
            blist.insert(0, rec)

    loaded_recipes = loaded.setdefault("recipe_dungeons", [])
    existing_rec_ids = {r.get("id") for r in loaded_recipes}
    for rec in recipe_dngs:
        did = rec["id"]
        by_id[did] = rec
        if did not in existing_rec_ids:
            loaded_recipes.append(rec)
            existing_rec_ids.add(did)
        for bk in rec["biomes"]:
            blist = by_biome.setdefault(bk, [])
            if not any(d.get("id") == did for d in blist):
                blist.append(rec)

    loaded["all_captured_t1"] = [rec for rec in by_id.values() if int(rec.get("tier", 1)) == 1]
    loaded["all_captured_t3"] = [rec for rec in by_id.values() if int(rec.get("tier", 1)) >= 3]

    lm_by_b = loaded.setdefault("landmarks_by_biome", {})
    norm_by_b = loaded.setdefault("normal_landmarks_by_biome", {})
    grand_by_b = loaded.setdefault("grand_landmarks_by_biome", {})
    for bk, lms in bundle["landmarks"].items():
        all_lst = lm_by_b.setdefault(bk, [])
        existing_names = {x.get("name") for x in all_lst}
        for lm in lms:
            if lm["name"] not in existing_names:
                all_lst.append(lm)
                existing_names.add(lm["name"])
        norm_by_b[bk] = [x for x in all_lst if x.get("tier") != "grand"] or all_lst
        grand_by_b[bk] = [x for x in all_lst if x.get("tier") == "grand"] or all_lst

    ss_map = loaded.setdefault("spawn_structures", {})
    ss_map.update(bundle["spawns"])
    loaded["custom_build_ms"] = bundle["build_ms"]
    return loaded


def _selftest() -> None:
    bundle = build_all_custom_designs()
    dngs = bundle["dungeons"]
    lms = bundle["landmarks"]
    sps = bundle["spawns"]
    rec_dngs = _build_custom_recipe_dungeons({})
    assert len(dngs) == 16, len(dngs)
    assert len(rec_dngs) >= 2, len(rec_dngs)
    assert all(r.get("is_recipe") for r in rec_dngs)
    lm_count = sum(len(v) for v in lms.values())
    assert lm_count >= 24, lm_count
    assert len(sps) >= 10, len(sps)
    # Verify non-boxy cross-section tapering on every custom dungeon
    for rec in dngs + rec_dngs:
        xs_by_y: dict[int, list[int]] = {}
        for buck in rec["vox_buckets"].values():
            for dx, dy, _dz, _m, _p2 in buck:
                xs_by_y.setdefault(dy, []).append(dx)
        widths = [max(v) - min(v) + 1 for v in xs_by_y.values() if len(v) >= 4]
        assert len(set(widths)) >= 3, f"{rec['id']} too boxy: widths={set(widths)}"
    print(
        f"WORLD DESIGNS SELFTEST PASS: dungeons={len(dngs)}, recipe_dungeons={len(rec_dngs)}, landmarks={lm_count}, "
        f"spawns={len(sps)}, build_ms={bundle['build_ms']:.1f}ms"
    )


if __name__ == "__main__":
    _selftest()
