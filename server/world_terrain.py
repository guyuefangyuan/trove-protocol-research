#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
world_terrain.py — Trove 私服自主程序化地形生成与 AOI 动态区块流式引擎 (Stage A)

完全摆脱固定字节抓包重放 (`*_aux.raw`)，基于客户端实测协议实时按玩家坐标生成并推送无限地形：
  * Aux 消息封装: 0x054ac0c3 (握手), 0x0688c5f2 (初始清单), 0x0744d098 (体素块), 0x00292a4a (卸载)
  * 体素二进制格式: kiwid v23 + 16× kiwic v23 (64B corner weights + u32 flag + p1/p2/p3 + 空表)
  * 体素索引公式: idx = y * 256 + z * 16 + x (0 <= x,y,z < 16)
  * 坐标驱动 AOI 流式引擎: 出生点附近优先下发 9×9 (81 块)，随 MovementUpdate 实时螺旋扩充至 11×11，
    并自动卸载超距 (> R_UNLOAD=8 区块) 的远端区块，避免长时间探索导致客户端显存/内存溢出。
"""
import array
import base64
import concurrent.futures
import glob
import gzip
import hashlib
import json
import math
import os
import pickle
import re
import struct
import threading
import time
import zlib
from collections import OrderedDict, deque

import twn_stream

# =========================================================================
# 1. TWN Aux 消息与变长编码工具
# =========================================================================
DEFAULT_SPAWN_X = 448.5
DEFAULT_SPAWN_Z = -575.5
SEA_LEVEL = 90

# 已在 adv_live 实测验证的材质常量
MAT_AIR = 0
MAT_DIRT = 1
MAT_GRASS = 2
MAT_STONE = 3
MAT_WATER_DEEP = 6
MAT_BEDROCK = 15
MAT_WATER = 19
MAT_CRYSTAL_STONE = 21
MAT_COLOR = 23
MAT_GLOW_COLOR = 24
MAT_CRUST = 35
MAT_GRASS_STONE = 100
MAT_MOSS_PATH = 102
MAT_ORE = 27

ORE_P2_COMMON = 0
ORE_P2_UNCOMMON = 1
ORE_P2_RARE = 2
ORE_P2_FIRE = 3
ORE_P2_ICE = 6
ORE_P2_GOLD = 7
ORE_P2_SKY = 8
ORE_P2_CINNABAR = 9

ORE_P2_TO_ITEM: dict[int, str] = {
    ORE_P2_COMMON: "item/crafting/ore_common",
    ORE_P2_UNCOMMON: "item/crafting/ore_uncommon",
    ORE_P2_RARE: "item/crafting/ore_rare",
    ORE_P2_FIRE: "item/crafting/ore_fire",
    ORE_P2_ICE: "item/crafting/ore_ice",
    ORE_P2_GOLD: "item/crafting/goldensoul",
    ORE_P2_SKY: "item/crafting/ore_sky",
    ORE_P2_CINNABAR: "item/crafting/ore_cinnabar",
}


def ore_item_for_voxel(mat: int, p2: int) -> str | None:
    """Map an ore voxel `(mat, p2)` to its CN/verified crafting item prefab path."""
    if int(mat) != MAT_ORE:
        return None
    sub = int(p2) & 0xFF if int(p2) >= 256 else int(p2)
    return ORE_P2_TO_ITEM.get(sub, "item/crafting/ore_common")


def _pick_biome_ore_p2(biome: str, r01: float) -> int:
    """Pick a deterministic ore subtype `p2` based on biome and `[0, 1)` roll."""
    r = abs(float(r01)) % 1.0
    b = str(biome or "highlands")
    if b == "dragonfire" and r < 0.34:
        return ORE_P2_FIRE
    if b == "tundra" and r < 0.34:
        return ORE_P2_ICE
    if b == "geode" and r < 0.40:
        return ORE_P2_CINNABAR
    if b in ("spires", "highlands") and r < 0.14:
        return ORE_P2_SKY
    if r < 0.56:
        return ORE_P2_COMMON
    if r < 0.80:
        return ORE_P2_UNCOMMON
    if r < 0.94:
        return ORE_P2_RARE
    return ORE_P2_GOLD

P2_ZERO = 0x00000000
P2_GRASS_DIRT = 0x00000002
P2_DIRT_LIVE = 0x00000009
P2_STONE_DEEP = 0x00000006
P2_GRASS_WARM = 0x0000000A
P2_GRASS_SHADE = 0x38000002
P2_WATER = 0x00000010

# 0x0744d098 尾部洁净区块实体结束标志 (F#2 M#1..M#7 实测验证)
CLEAN_CHUNK_TAIL = bytes.fromhex("df0110" + "17dfba942a9f02000f" * 16 + "290f")
# 0x0688c5f2 清单每条目的固定 5 字节前缀
MANIFEST_ENTRY_PREFIX = bytes.fromhex("17d8ebbe3f")


def uleb_enc(val: int) -> bytes:
    """Unsigned LEB128 encoding matching Trove TWN wire format."""
    out = bytearray()
    v = int(val)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def encode_twn_xz(fid: int, val: int) -> bytes:
    """Encode TWN chunk coordinate (in block space, multiples of 16).

    Wire convention verified from adv_live / adventure captures:
      - val == 0 -> field omitted
      - val > 0  -> wire_type=3 (unsigned varint)
      - val < 0  -> wire_type=2 (ZigZag-negative varint: (-val)*2 - 1)
    """
    if val == 0:
        return b""
    if val > 0:
        return bytes([(fid << 3) | 3]) + uleb_enc(val)
    return bytes([(fid << 3) | 2]) + uleb_enc((-val) * 2 - 1)


def build_aux_init_0x054ac0c3() -> bytes:
    return b"\x01\x0f"


def build_manifest_0x0688c5f2(coords) -> bytes:
    """Encode 0x0688c5f2 initial chunk grid manifest."""
    out = bytearray([0x1F])
    out += uleb_enc(len(coords))
    for cx, cz in coords:
        out += MANIFEST_ENTRY_PREFIX
        out += encode_twn_xz(0, cx)
        out += encode_twn_xz(2, cz)
        out.append(0x0F)
    out.append(0x0F)
    return bytes(out)


def build_unload_0x00292a4a(cx: int, cz: int) -> bytes:
    """Encode 0x00292a4a chunk unload notification."""
    return encode_twn_xz(0, cx) + encode_twn_xz(1, cz) + b"\x0f"


WORLD_SPAWNS_BY_PORT = {
    37012: (67.5, 64.5),        # hub_live (实测真官服主城广场)
    37017: (111.9, -161.8),     # hub (经典主城大厅)
    37021: (-1599.5, -63.5),    # adv_live (实测主冒险世界 Uber-7 抓包+混合设计)
    37020: (-1599.5, -63.5),    # adventure (新手冒险界 抓包+混合设计)
    37030: (0.5, 0.5),          # tundra (永冻界)
    37031: (0.5, 0.5),          # jurassic (侏罗纪丛林)
    37022: (0.5, 0.5),          # dragonfire (巨龙之峰)
    37023: (0.5, 0.5),          # candoria (糖果王国)
    37024: (0.5, 0.5),          # neoncity (霓虹都市)
    37025: (1600.5, 64.5),      # adv2_live (妖精森林 抓包+混合设计)
    37026: (0.5, 0.5),          # cursedvale (诅咒山谷)
    37027: (0.5, 0.5),          # desert (荒漠边疆)
    37028: (0.5, 0.5),          # spires (蓬丘仙境)
    37029: (-831.5, -1343.5),   # geode (晶洞秘境 抓包+混合设计)
    37014: (0.5, 0.5),          # club (公会领地)
    37011: (-1215.5, -63.5),    # shadow (暗影竞技场 抓包+混合设计)
    37002: (0.5, 0.5),          # drowned (淹没海域)
    37010: (67.5, 64.5),        # fallback
}
WORLD_SPAWN_Y_BY_PORT = {
    37012: 86.1,
    37017: 80.1,
    37021: 142.5,
    37020: 95.5,
    37030: 98.5,
    37031: 98.5,
    37022: 98.5,
    37023: 98.5,
    37024: 98.5,
    37025: 131.5,
    37026: 98.5,
    37027: 99.5,
    37028: 98.5,
    37029: 102.5,
    37014: 98.5,
    37011: 114.5,
    37002: 98.5,
}
WORLD_BIOME_BY_PORT = {
    37012: "hub_outer",
    37017: "hub_outer",
    37021: "highlands",
    37020: "highlands",
    37030: "tundra",
    37031: "jurassic",
    37022: "dragonfire",
    37023: "candoria",
    37024: "neoncity",
    37025: "faeforest",
    37026: "cursedvale",
    37027: "desert",
    37028: "spires",
    37029: "geode",
    37014: "club",
    37011: "shadow",
    37002: "drowned",
}
BIOME_SPECS = {
    "highlands":      {"name": "高地草原",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70958860, 0x70847958, 0x70E8DFC1)},
    "hub_outer":      {"name": "主城外域",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70958860, 0x70847958, 0x70E8DFC1)},
    "dragonfire":     {"name": "巨龙之峰",   "liquid": "lava",      "liquid_p2": 0x30FF4800, "plaza": (0x703A2E35, 0x702B2128, 0x70E6A832)},
    "candoria":       {"name": "糖果王国",   "liquid": "chocolate", "liquid_p2": 0x705B3219, "plaza": (0x70F7B7D2, 0x70FFCCE2, 0x70FFF0C2)},
    "neoncity":       {"name": "霓虹都市",   "liquid": "plasma",    "liquid_p2": 0x700F2C4C, "plaza": (0x701B2438, 0x70151C2C, 0x7000F0FF)},
    "faeforest":      {"name": "妖精森林",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70487D6B, 0x703A6859, 0x7066F2D6)},
    "cursedvale":     {"name": "诅咒山谷",   "liquid": "acid",      "liquid_p2": 0x703EA836, "plaza": (0x703C314E, 0x702D243B, 0x7072D94E)},
    "desert":         {"name": "荒漠边疆",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70E3C276, 0x70D1AC58, 0x70B85A3A)},
    "spires":         {"name": "蓬丘仙境",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70C8C3B8, 0x70B0ABA0, 0x70C43838)},
    "geode":          {"name": "晶洞秘境",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x60ECE5D1, 0x60E0CD95, 0x6046FADA)},
    "club":           {"name": "公会领地",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70EFECE6, 0x70DFDBD2, 0x70D6B458)},
    "shadow":         {"name": "暗影竞技场", "liquid": "abyss",     "liquid_p2": 0x701D1133, "plaza": (0x70221836, 0x70181028, 0x709D4EDD)},
    "tundra":         {"name": "永冻冰原",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70D8EEF8, 0x70BCE0F2, 0x7066D9FF)},
    "jurassic":       {"name": "侏罗纪丛林", "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x706B7D4E, 0x7056663D, 0x70A6E22E)},
    "treasure_isles": {"name": "宝藏群岛",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70EDE0B8, 0x70DEC996, 0x702CE6D8)},
    "drowned":        {"name": "淹没海域",   "liquid": "water",     "liquid_p2": P2_WATER,   "plaza": (0x70EDE0B8, 0x70DEC996, 0x702CE6D8)},
}

DUNGEON_GRID = 128
DUNGEON_RADIUS = 15
BIOME_REGION_SIZE = 320
HEX_WIDTH = 200.0
HEX_SQRT3 = math.sqrt(3.0)
HEX_CIRCUMRADIUS = HEX_WIDTH / HEX_SQRT3
WORLD_BORDER_RADIUS = 2400.0
CORNERSTONE_GRID = 128

WORLD_ARCHETYPE_BY_BIOME: dict[str, str] = {
    "dragonfire":     "volcanic_islands",
    "spires":         "prime_continent",
    "drowned":        "drowned_archipelago",
    "geode":          "geode_caverns",
    "shadow":         "shadow_arena",
    "club":           "club_sanctuary",
    "hub_outer":      "hub_outer",
    "highlands":      "prime_continent",
    "candoria":       "prime_continent",
    "neoncity":       "prime_continent",
    "faeforest":      "prime_continent",
    "cursedvale":     "prime_continent",
    "desert":         "prime_continent",
    "tundra":         "prime_continent",
    "jurassic":       "prime_continent",
    "treasure_isles": "prime_continent",
}

WORLD_BIOME_COMPOSITIONS: dict[str, tuple[tuple[str, int], ...]] = {
    "highlands":      (("highlands", 24), ("faeforest", 14), ("tundra", 12), ("desert", 12), ("candoria", 10), ("neoncity", 10), ("cursedvale", 10), ("jurassic", 8)),
    "candoria":       (("candoria", 100),),
    "neoncity":       (("neoncity", 100),),
    "faeforest":      (("faeforest", 100),),
    "cursedvale":     (("cursedvale", 100),),
    "desert":         (("desert", 100),),
    "tundra":         (("tundra", 100),),
    "jurassic":       (("jurassic", 100),),
    "treasure_isles": (("treasure_isles", 70), ("drowned", 30)),
    "drowned":        (("drowned", 55), ("treasure_isles", 45)),
    "dragonfire":     (("dragonfire", 100),),
    "spires":         (("spires", 100),),
    "geode":          (("geode", 100),),
    "shadow":         (("shadow", 100),),
}

# 16 生态地牢主题材质配色 (城墙/拼色石砖/檐边/地板/拼色地砖/发光魔纹/穹顶)
DUNGEON_BIOME_PALETTES: dict[str, dict[str, int]] = {
    "highlands":      {"wall": 0x70727882, "wall_alt": 0x705B616B, "trim": 0x70B9975B, "floor": 0x708C857B, "floor_alt": 0x70736C63, "glow": 0x704AE8FF, "roof": 0x703D5A80},
    "hub_outer":      {"wall": 0x70787266, "wall_alt": 0x70615B50, "trim": 0x70D6A84A, "floor": 0x70948974, "floor_alt": 0x707D7360, "glow": 0x70FFD166, "roof": 0x704E6E58},
    "dragonfire":     {"wall": 0x702B2229, "wall_alt": 0x701D161C, "trim": 0x708C3420, "floor": 0x7036282E, "floor_alt": 0x70261B20, "glow": 0x70FF6A1A, "roof": 0x70A82C18},
    "candoria":       {"wall": 0x70F2D0DF, "wall_alt": 0x70FFDDF0, "trim": 0x70FF66B2, "floor": 0x70FFF5E4, "floor_alt": 0x70F7CAD0, "glow": 0x705FE8D6, "roof": 0x70FF5C9D},
    "neoncity":       {"wall": 0x70161D2E, "wall_alt": 0x70212B42, "trim": 0x7000F0FF, "floor": 0x701B2336, "floor_alt": 0x70131926, "glow": 0x70FF36EA, "roof": 0x700A84FF},
    "faeforest":      {"wall": 0x704E6659, "wall_alt": 0x703D5247, "trim": 0x707CE8C4, "floor": 0x7054705E, "floor_alt": 0x7042594B, "glow": 0x709E66FF, "roof": 0x706E44B8},
    "cursedvale":     {"wall": 0x703A2E47, "wall_alt": 0x702A2036, "trim": 0x705E7842, "floor": 0x7033293E, "floor_alt": 0x70241C2C, "glow": 0x7084FF4E, "roof": 0x704A3866},
    "desert":         {"wall": 0x70D6B265, "wall_alt": 0x70B89248, "trim": 0x70E6C875, "floor": 0x70DEC07A, "floor_alt": 0x70C4A35A, "glow": 0x7036F0FF, "roof": 0x70A86832},
    "spires":         {"wall": 0x70CFCAC0, "wall_alt": 0x70ABA69B, "trim": 0x70C43838, "floor": 0x70B5B0A4, "floor_alt": 0x70918C80, "glow": 0x70FFD15C, "roof": 0x702D8A68},
    "geode":          {"wall": 0x703E4766, "wall_alt": 0x702D344D, "trim": 0x704DEEEA, "floor": 0x7039405C, "floor_alt": 0x702B3047, "glow": 0x70B565FF, "roof": 0x705C3BA8},
    "club":           {"wall": 0x70EAE5DC, "wall_alt": 0x70CFC9BE, "trim": 0x70D6B458, "floor": 0x70EFECE6, "floor_alt": 0x70DDD7CC, "glow": 0x70FFB3D9, "roof": 0x704A8FE7},
    "shadow":         {"wall": 0x70241936, "wall_alt": 0x701B1329, "trim": 0x709D4EDD, "floor": 0x702A1E40, "floor_alt": 0x70191126, "glow": 0x70FF2A6D, "roof": 0x705A189A},
    "tundra":         {"wall": 0x70BCE0F2, "wall_alt": 0x709ECDE6, "trim": 0x7066D9FF, "floor": 0x70E2F3FC, "floor_alt": 0x70B8DFF0, "glow": 0x704AF5FF, "roof": 0x70387CA8},
    "jurassic":       {"wall": 0x705B6B46, "wall_alt": 0x70455434, "trim": 0x70A6E22E, "floor": 0x706D7D54, "floor_alt": 0x7051613E, "glow": 0x70D8FF4E, "roof": 0x703D6B3C},
    "treasure_isles": {"wall": 0x70DEC996, "wall_alt": 0x70C4AE7A, "trim": 0x702CE6D8, "floor": 0x70EDE0B8, "floor_alt": 0x70D4C190, "glow": 0x70FFE066, "roof": 0x701F8A8C},
    "drowned":        {"wall": 0x70DEC996, "wall_alt": 0x70C4AE7A, "trim": 0x702CE6D8, "floor": 0x70EDE0B8, "floor_alt": 0x70D4C190, "glow": 0x704CEEFF, "roof": 0x701A6B78},
}


def _encode_twn_compact_int(fid: int, val: int, allow_wt1: bool = False) -> bytes:
    """Encode TWN signed integer field matching observed 0x04fc4d4c / 0x0f1c50fa wire rules."""
    if val == 0:
        return b""
    if allow_wt1 and val == 1:
        return uleb_enc((fid << 3) | 1)
    if val < 0:
        return uleb_enc((fid << 3) | 2) + uleb_enc((-val) * 2 - 1)
    return uleb_enc((fid << 3) | 3) + uleb_enc(val)


def _encode_arr_uint_item(v: int) -> bytes:
    """Encode an element inside 0x0f1c50fa struct 0x2a94badf uint arrays."""
    iv = int(v)
    if iv == 0:
        return b"\x00"
    if iv == 1:
        return b"\x01"
    return b"\x03" + uleb_enc(iv)


def build_block_damage_0x04fc4d4c(
    wx: int,
    wy: int,
    wz: int,
    dmg: int,
    max_hp: int | None = None,
    attacker_eid: int | None = None,
) -> bytes:
    """Encode Aux S2C 0x04fc4d4c block damage / destruction feedback."""
    out = bytearray()
    out += _encode_twn_compact_int(0, int(wx), allow_wt1=False)
    out += _encode_twn_compact_int(1, int(wy), allow_wt1=True)
    out += _encode_twn_compact_int(2, int(wz), allow_wt1=False)
    out += _encode_twn_compact_int(3, int(dmg), allow_wt1=True)
    if max_hp is not None and int(max_hp) > 0:
        out += _encode_twn_compact_int(4, int(max_hp), allow_wt1=True)
    out.append((5 << 3) | 1)  # 0x29: flag5 = True
    if attacker_eid is not None and int(attacker_eid) > 0:
        out += _encode_twn_compact_int(7, int(attacker_eid), allow_wt1=True)
    out.append(0x0F)
    return bytes(out)


def build_subchunk_delta_0x0f1c50fa(cx: int, cy: int, cz: int, voxel_updates: list[tuple[int, int, int, int]]) -> bytes:
    """Encode Aux S2C 0x0f1c50fa subchunk voxel delta batch.

    voxel_updates: list of (voxel_idx_0_4095, mat, p2, p3).
    """
    n = len(voxel_updates)
    out = bytearray()
    out += _encode_twn_compact_int(0, int(cx), allow_wt1=False)
    out += _encode_twn_compact_int(1, int(cy), allow_wt1=False)
    out += _encode_twn_compact_int(2, int(cz), allow_wt1=False)
    # f26 struct tid=0x2a94badf: tag=(26<<3)|7=215 -> d7 01, tid LE -> df ba 94 2a
    out += b"\xd7\x01\xdf\xba\x94\x2a"
    # arr_f3 (tag 0x1f): voxel indices
    out += uleb_enc((3 << 3) | 7) + uleb_enc(n)
    for idx, _, _, _ in voxel_updates:
        out += _encode_arr_uint_item(idx)
    # arr_f11 (tag 0x5f): mat
    out += uleb_enc((11 << 3) | 7) + uleb_enc(n)
    for _, mat, _, _ in voxel_updates:
        out += _encode_arr_uint_item(mat)
    # arr_f19 (tag 0x9f 0x01): p2
    out += uleb_enc((19 << 3) | 7) + uleb_enc(n)
    for _, _, p2, _ in voxel_updates:
        out += _encode_arr_uint_item(p2)
    # arr_f27 (tag 0xdf 0x01): p3
    out += uleb_enc((27 << 3) | 7) + uleb_enc(n)
    for _, _, _, p3 in voxel_updates:
        out += _encode_arr_uint_item(p3)
    # arr_f35 (tag 0x9f 0x02): empty
    out += uleb_enc((35 << 3) | 7) + b"\x00"
    out.append(0x0F)  # close struct 0x2a94badf
    out.append(0x0F)  # close msg 0x0f1c50fa
    return bytes(out)


def _decode_uleb_slice(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if (b & 0x80) == 0:
            return val, pos
        shift += 7
    raise ValueError("Truncated ULEB128")


def _zz_dec(v: int) -> int:
    return (v >> 1) if (v & 1) == 0 else -((v + 1) >> 1)


def parse_item_rpc_blocks(body: bytes) -> tuple[str, list[tuple[int, int, int]]]:
    """Parse DamageBlocks / ConfirmBlockDestruction / SetPlacement / SetTarget from C2S ReceiveItemRPCFromClient."""
    if not body or b"ReceiveItemRPCFromClient" not in body:
        return "", []
    rpc_tail = body.rfind(b"\x16\x18ReceiveItemRPCFromClient")
    search_end = rpc_tail if rpc_tail > 0 else len(body)

    for method in ("DamageBlocks", "ConfirmBlockDestruction", "SetPlacement", "SetTarget"):
        mb = method.encode("ascii")
        needle = b"\x08" + uleb_enc(len(mb)) + mb + b"\x00"
        idx = body.find(needle, 0, search_end)
        if idx < 0:
            continue
        p = idx + len(needle)
        # Skip optional target/item descriptor up to subpayload bytes marker (0x08 <len>)
        # Format observed: <tag> 06 <8-byte item u64> 08 <sublen> <subpayload>
        # Compact fallback: 00 08 <sublen> <subpayload> or direct 08 <sublen> <0x16|0x10...>
        sub = None
        scan_lim = min(search_end, p + 24)
        q = p
        while q + 3 < scan_lim:
            if body[q] == 0x06 and q + 9 < search_end and body[q + 9] == 0x08:
                slen, spos = _decode_uleb_slice(body, q + 10)
                if 0 < slen <= search_end - spos:
                    sub = body[spos:spos + slen]
                    break
            elif body[q] == 0x08:
                slen, spos = _decode_uleb_slice(body, q + 1)
                if 2 <= slen <= search_end - spos and body[spos] in (0x16, 0x10):
                    sub = body[spos:spos + slen]
                    break
            q += 1
        if sub is None:
            return method, []

        coords: list[tuple[int, int, int]] = []
        sp = 0
        if len(sub) >= 3 and sub[0] == 0x16 and sub[1] == 0x02:
            cnt, sp = _decode_uleb_slice(sub, 2)
            for _ in range(cnt):
                if sp >= len(sub) or sub[sp] != 0x10:
                    break
                sp += 1
                vx, sp = _decode_uleb_slice(sub, sp)
                vy, sp = _decode_uleb_slice(sub, sp)
                vz, sp = _decode_uleb_slice(sub, sp)
                coords.append((_zz_dec(vx), _zz_dec(vy), _zz_dec(vz)))
        else:
            while sp < len(sub):
                if sub[sp] == 0x10:
                    sp += 1
                    vx, sp = _decode_uleb_slice(sub, sp)
                    vy, sp = _decode_uleb_slice(sub, sp)
                    vz, sp = _decode_uleb_slice(sub, sp)
                    coords.append((_zz_dec(vx), _zz_dec(vy), _zz_dec(vz)))
                    if method == "SetTarget":
                        break
                else:
                    break
        return method, coords
    return "", []


def build_chunk_0x0744d098(cx: int, cz: int, kiwid_bytes: bytes, comp_level: int = 1) -> bytes:
    """Compress kiwid v23 blob with Z_SYNC_FLUSH and wrap in 0x0744d098."""
    comp = zlib.compressobj(comp_level, zlib.DEFLATED, 15)
    cblob = comp.compress(kiwid_bytes) + comp.flush(zlib.Z_SYNC_FLUSH)
    out = bytearray()
    out += encode_twn_xz(0, cx)
    out += encode_twn_xz(1, cz)
    out.append(0x16)  # fid=2, wire_type=6 (bytes)
    out += uleb_enc(len(cblob))
    out += cblob
    out += CLEAN_CHUNK_TAIL
    return bytes(out)


# =========================================================================
# 2. 快速预烘焙 kiwid / kiwic v23 子区块模板
# =========================================================================
_KIWID_HEADER_V23_EMPTY = b"kiwid" + struct.pack("<IIIII", 23, 0, 0, 0, 0)
_KIWIC_CORNER_WEIGHTS = struct.pack("<16f", *([0.5] * 16))
_KIWIC_SUB_PREFIX = b"kiwic" + struct.pack("<I", 23) + _KIWIC_CORNER_WEIGHTS
_SUB_EMPTY = _KIWIC_SUB_PREFIX + struct.pack("<I", 0) + b"\x00\x00"


def _pack_uniform_subchunk(mat_by_y, p2_by_y, p3_by_y=None) -> bytes:
    """Precompute an immutable serialized 16x16x16 subchunk given per-layer values."""
    p1 = array.array("H", [0]) * 4096
    p2 = array.array("I", [0]) * 4096
    p3 = array.array("H", [15]) * 4096
    flag = 0
    for y in range(16):
        m = mat_by_y[y]
        v2 = p2_by_y[y]
        v3 = (0 if m != 0 else 15) if p3_by_y is None else p3_by_y[y]
        base = y * 256
        if m != 0:
            flag += 256
            p1[base:base + 256] = array.array("H", [m]) * 256
            if v2:
                p2[base:base + 256] = array.array("I", [v2]) * 256
        if v3 != 15:
            p3[base:base + 256] = array.array("H", [v3]) * 256
    return (
        _KIWIC_SUB_PREFIX
        + struct.pack("<I", flag)
        + p1.tobytes()
        + p2.tobytes()
        + p3.tobytes()
        + b"\x00\x00"
    )


# Subchunk 0 (y=0..15): y=0..1 bedrock, y=2 crust(35), y=3..15 deep stone
_SUB_BEDROCK = _pack_uniform_subchunk(
    [MAT_BEDROCK, MAT_BEDROCK, MAT_CRUST] + [MAT_STONE] * 13,
    [P2_ZERO, P2_ZERO, P2_ZERO] + [P2_STONE_DEEP] * 13,
)
_SUB_SOLID_DEEP = _pack_uniform_subchunk([MAT_STONE] * 16, [P2_STONE_DEEP] * 16)
_SUB_SOLID_UPPER = _pack_uniform_subchunk([MAT_STONE] * 16, [P2_ZERO] * 16)

# Reusable row/layer slices for fast array filling inside variable subchunks
_ROW_AIR_P3 = array.array("H", [15]) * 4096
_ROW_ZERO_U16 = array.array("H", [0]) * 4096
_ROW_ZERO_U32 = array.array("I", [0]) * 4096
_SLICE_BEDROCK_P1 = array.array("H", [MAT_BEDROCK]) * 256
_SLICE_CRUST_P1 = array.array("H", [MAT_CRUST]) * 256
_SLICE_STONE_P1 = array.array("H", [MAT_STONE]) * 256
_SLICE_STONE_DEEP_P2 = array.array("I", [P2_STONE_DEEP]) * 256
_SLICE_WATER_P1 = array.array("H", [MAT_WATER]) * 256
_SLICE_WATER_P2 = array.array("I", [P2_WATER]) * 256
_SLICE_ZERO_U16 = array.array("H", [0]) * 256
_SLICE_ZERO_U32 = array.array("I", [0]) * 256
_SLICE_ZERO_P3 = array.array("H", [0]) * 256
_SLICE_AIR_P3 = array.array("H", [15]) * 256


# =========================================================================
# 3. 确定性连续 2D 噪声 + 多群系程序化地形生成器
# =========================================================================
def _hash2d(ix: int, iz: int, seed: int) -> float:
    """Fast deterministic hash -> [-1.0, 1.0]."""
    n = (ix * 374761393 + iz * 668265263 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    n ^= n >> 16
    return (n / 2147483647.5) - 1.0


def _value_noise2d(x: float, z: float, seed: int) -> float:
    ix = math.floor(x)
    iz = math.floor(z)
    fx = x - ix
    fz = z - iz
    # Quintic / Hermite fade
    ux = fx * fx * (3.0 - 2.0 * fx)
    uz = fz * fz * (3.0 - 2.0 * fz)
    n00 = _hash2d(ix, iz, seed)
    n10 = _hash2d(ix + 1, iz, seed)
    n01 = _hash2d(ix, iz + 1, seed)
    n11 = _hash2d(ix + 1, iz + 1, seed)
    nx0 = n00 + (n10 - n00) * ux
    nx1 = n01 + (n11 - n01) * ux
    return nx0 + (nx1 - nx0) * uz


def _fbm2d(x: float, z: float, seed: int, octaves: int = 3) -> float:
    val = 0.0
    amp = 0.5
    freq = 1.0
    norm = 0.0
    for o in range(octaves):
        val += amp * _value_noise2d(x * freq, z * freq, seed + o * 1013)
        norm += amp
        amp *= 0.5
        freq *= 2.03
    return val / norm if norm > 0.0 else 0.0


def _hash3d(ix: int, iy: int, iz: int, seed: int) -> float:
    """Fast deterministic 3D integer hash -> [-1.0, 1.0]."""
    n = (ix * 374761393 + iy * 668265263 + iz * 2147483647 + seed * 1442695041) & 0xFFFFFFFF
    n = ((n ^ (n >> 13)) * 1274126177) & 0xFFFFFFFF
    n ^= n >> 16
    return (n / 2147483647.5) - 1.0


def _value_noise3d(x: float, y: float, z: float, seed: int) -> float:
    ix = math.floor(x)
    iy = math.floor(y)
    iz = math.floor(z)
    fx = x - ix
    fy = y - iy
    fz = z - iz
    ux = fx * fx * (3.0 - 2.0 * fx)
    uy = fy * fy * (3.0 - 2.0 * fy)
    uz = fz * fz * (3.0 - 2.0 * fz)
    c000 = _hash3d(ix, iy, iz, seed)
    c100 = _hash3d(ix + 1, iy, iz, seed)
    c010 = _hash3d(ix, iy + 1, iz, seed)
    c110 = _hash3d(ix + 1, iy + 1, iz, seed)
    c001 = _hash3d(ix, iy, iz + 1, seed)
    c101 = _hash3d(ix + 1, iy, iz + 1, seed)
    c011 = _hash3d(ix, iy + 1, iz + 1, seed)
    c111 = _hash3d(ix + 1, iy + 1, iz + 1, seed)
    nx00 = c000 + (c100 - c000) * ux
    nx10 = c010 + (c110 - c010) * ux
    nx01 = c001 + (c101 - c001) * ux
    nx11 = c011 + (c111 - c011) * ux
    nxy0 = nx00 + (nx10 - nx00) * uy
    nxy1 = nx01 + (nx11 - nx01) * uy
    return nxy0 + (nxy1 - nxy0) * uz


def _rot_dx_dz(dx: int, dz: int, rot: int) -> tuple[int, int]:
    r = rot & 3
    if r == 1:
        return -dz, dx
    if r == 2:
        return -dx, -dz
    if r == 3:
        return dz, -dx
    return dx, dz


def _rot_inv_dx_dz(rx: int, rz: int, rot: int) -> tuple[int, int]:
    r = rot & 3
    if r == 1:
        return rz, -rx
    if r == 2:
        return -rx, -rz
    if r == 3:
        return -rz, rx
    return rx, rz


_CORPUS_LOCK = threading.Lock()
_CORPUS_CACHE = None
_DEFAULT_CORPUS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "terrain_corpus.json.gz"
)
_STRUCT_LOCK = threading.Lock()
_STRUCT_CACHE = None
_DEFAULT_STRUCT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "world_structures.json.gz"
)
_PATCH_ATLAS_LOCK = threading.Lock()
_PATCH_ATLAS_CACHE = None
_DEFAULT_PATCH_ATLAS_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "data", "captured_terrain_patches.json.gz"
)
_EMISSIVE_SCNT_KEYS = (
    b"torch", b"lamp", b"light", b"campfire", b"bulb", b"glow", b"beam", b"anti_gravity",
)
_CN1044_UNSUPPORTED_MATS = frozenset({93, 154, 159, 174})
_CN1044_SCNT_PATH_RE = re.compile(rb"(?:placeable|plant|prefabs|deco|flora|npc)/[A-Za-z0-9_./-]+")
_CN1044_PREFABS_CACHE: set[str] | None = None
_CN1044_VALID_CIDS: frozenset[int] = frozenset({
    0, 1, 3, 5, 6, 7, 8, 9, 10, 11, 17, 18, 19, 20, 21, 22, 23, 25, 27, 28,
    30, 32, 34, 37, 39, 40, 41, 43, 44, 45, 46, 47, 48, 49, 50, 51, 52, 53,
    54, 55, 56, 57, 59, 60, 61, 62, 63, 64, 65, 66, 69, 73, 75, 76, 77, 79,
    80, 81, 83, 84, 85, 86, 87, 88, 89, 90, 92, 93, 94, 95, 96, 97, 98, 99,
    100, 101, 103, 106, 108, 109, 110, 111, 112, 113, 114, 115, 119, 120, 121,
    122, 123, 124, 125, 128, 129, 130, 131, 132, 134, 135, 136, 137, 138, 139,
    141, 142, 143, 144, 145, 146, 147, 148, 149, 150, 151, 153, 154, 155, 156,
    157, 158, 159, 160, 161, 162, 163, 164, 165, 166, 167, 168, 169, 170, 171,
    172, 173, 174, 175, 176, 177, 178, 179, 180, 181, 182, 183, 184, 185, 186,
    187, 188, 189, 190, 191, 192, 193, 194, 195, 196, 197, 198, 199, 200, 201,
    202, 203, 204, 205, 207, 208, 209, 210, 211, 212, 213, 214, 216, 217, 218,
    219, 220, 221, 222, 223, 224, 226, 227, 228, 229, 230, 231, 232, 233, 234,
    235, 236, 237, 238, 239, 240, 241, 242, 243, 244, 245, 246, 247, 248, 249,
    250, 251, 252, 253, 254, 255, 256, 257, 258, 259, 260, 261, 262, 263, 264,
    265, 266, 267, 268, 269, 270, 271, 272, 273, 274, 275, 276, 277, 278, 279,
    280, 281, 282, 283, 284, 285, 286, 287, 288, 289, 290, 291, 292, 293, 294,
    295, 296, 297, 298, 299, 300, 301, 302, 303, 304, 305, 306, 307, 308, 309,
    310, 311, 312, 313, 314, 315, 316, 317, 318, 319, 320, 321, 322, 323, 324,
    325, 326, 327, 328, 329, 330, 331, 332, 333, 334, 335, 336, 337, 338, 339,
    340, 341, 342, 343, 344, 345, 346, 347, 348, 349, 350, 351, 352, 353, 354,
    355, 356, 357, 358, 359, 360, 361, 362, 363, 364, 365, 366, 367, 368, 369,
    370, 371, 372, 373, 374, 375, 376, 377, 378, 379, 380, 381, 382, 383, 384,
    385, 386, 387, 388, 389, 390, 391, 392, 393, 394, 395, 396, 397, 398, 399,
    400, 401, 402, 403, 404, 405, 406, 407, 408, 409, 410, 411, 412, 413, 414,
    415, 416, 417, 418, 419, 420, 421, 422, 700, 701, 705, 706, 707, 709, 710,
    711, 714, 715, 716, 717, 718, 719, 721, 722, 723, 724, 725, 726, 727, 728,
    729, 731, 732, 733, 735, 736, 737, 738, 739, 741, 743, 744, 801, 802, 803,
    804, 805, 806, 813, 814, 815, 816, 817, 818, 819, 820, 821, 822, 824, 825,
    826, 827, 828, 829, 830, 831, 832, 833, 834, 835, 836, 837, 838, 839, 840,
    841, 842, 843, 844, 845, 846, 847, 848, 849, 850, 851, 852, 853, 854, 855,
    856, 857, 858, 859, 860, 861, 862, 863, 864, 865, 866, 867, 868, 869, 870,
    871, 872, 873, 874, 875, 876, 877, 878, 879, 880, 881, 882, 883, 884, 885,
    886, 887, 888, 889, 890, 891, 892, 893, 894, 895, 896, 898, 899, 900, 901,
    902, 903, 904, 905, 906, 907, 908, 909,
})


def _cn1044_valid_prefabs_set() -> set[str]:
    """Lazy-load CN 1.0.1044 valid `.binfab` prefab keys from `data/cn1044_valid_assets.json`."""
    global _CN1044_PREFABS_CACHE
    if _CN1044_PREFABS_CACHE is not None:
        return _CN1044_PREFABS_CACHE
    p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "cn1044_valid_assets.json")
    loaded: set[str] = set()
    if os.path.isfile(p):
        try:
            with open(p, "r", encoding="utf-8") as fh:
                obj = json.load(fh)
            loaded = {str(x).lower() for x in (obj.get("prefabs") or ())}
        except Exception:
            loaded = set()
    _CN1044_PREFABS_CACHE = loaded
    return _CN1044_PREFABS_CACHE


def _is_emissive_scnt(sd: bytes) -> bool:
    low = sd.lower()
    return any(k in low for k in _EMISSIVE_SCNT_KEYS)


def _scnt_sdata_valid(sd: bytes) -> bool:
    """Filter captured/corpus scnt entries referencing missing Client461 or CN 1.0.1044 `.binfab` assets."""
    if not sd or (b"flower_lilypink" in sd):
        return False
    if os.environ.get("TROVE_COMP40_FORMAT", "1044") != "461":
        valid = _cn1044_valid_prefabs_set()
        if valid:
            for m in _CN1044_SCNT_PATH_RE.findall(sd):
                rel = m.decode("ascii", "ignore").lower().lstrip("/")
                if rel.startswith("prefabs/"):
                    rel = rel[8:]
                if rel.endswith(".binfab"):
                    rel = rel[:-7]
                if rel not in valid:
                    return False
    return True


def _repair_captured_dungeon_rec(rec: dict) -> int:
    """Heal jagged bomb-blasted holes in vertical solid walls of a captured dungeon template."""
    vox_buckets = rec.get("vox_buckets") or {}
    if not vox_buckets:
        return 0
    vmap: dict[tuple[int, int, int], tuple[int, int]] = {}
    for buck in vox_buckets.values():
        for dx, dy, dz, m, p2 in buck:
            if m != 0:
                vmap[(int(dx), int(dy), int(dz))] = (int(m), int(p2))
    if not vmap:
        return 0
    carve_set: set[tuple[int, int, int]] = set()
    for cbuck in (rec.get("carve_buckets") or {}).values():
        for dx, dz, ylo, yhi in cbuck:
            for yy in range(int(ylo), int(yhi) + 1):
                carve_set.add((int(dx), yy, int(dz)))

    # Collect interior upper bounds from existing wall voxels; skip ground doorways (dy <= 4)
    xs = [k[0] for k in vmap]
    ys = [k[1] for k in vmap]
    zs = [k[2] for k in vmap]
    x_min, x_max = min(xs), max(xs)
    y_min, y_max = max(5, min(ys) + 4), max(ys) - 1
    z_min, z_max = min(zs), max(zs)
    if y_min > y_max:
        return 0

    repaired_total = 0
    for _pass in range(2):
        adds: dict[tuple[int, int, int], tuple[int, int]] = {}
        # Scan empty neighbors of wall blocks with dy >= y_min to avoid brute-force volume scan
        cand_air: set[tuple[int, int, int]] = set()
        for (vx, vy, vz), (m, _p2) in vmap.items():
            if m in (0, MAT_WATER, MAT_WATER_DEEP) or vy < y_min or vy > y_max:
                continue
            for ox, oy, oz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                nx, ny, nz = vx + ox, vy + oy, vz + oz
                if (
                    x_min <= nx <= x_max
                    and y_min <= ny <= y_max
                    and z_min <= nz <= z_max
                    and (nx, ny, nz) not in vmap
                ):
                    cand_air.add((nx, ny, nz))

        for ax, ay, az in cand_air:
            up = None
            dn = None
            for d in range(1, 5):
                if up is None and (ax, ay + d, az) in vmap:
                    up = vmap[(ax, ay + d, az)]
                if dn is None and (ax, ay - d, az) in vmap:
                    dn = vmap[(ax, ay - d, az)]
            if up is None or dn is None or up[0] != dn[0]:
                continue
            # Require enclosing walls along X (for a Z-facing wall) or Z (for an X-facing wall)
            wall_val = None
            for axis_x, axis_z in ((1, 0), (0, 1)):
                pos_s = None
                neg_s = None
                for d in range(1, 5):
                    k_p = (ax + axis_x * d, ay, az + axis_z * d)
                    k_n = (ax - axis_x * d, ay, az - axis_z * d)
                    if pos_s is None and k_p in vmap:
                        pos_s = vmap[k_p]
                    if neg_s is None and k_n in vmap:
                        neg_s = vmap[k_n]
                if pos_s is not None and neg_s is not None and pos_s[0] == up[0] and neg_s[0] == up[0]:
                    # Skip broad interior doorways: require >= 5 of 8 wall-plane 2-step neighbors solid
                    sup = 0
                    for su in (-1, 0, 1):
                        for sv in (-1, 0, 1):
                            if su == 0 and sv == 0:
                                continue
                            if (ax + axis_x * su, ay + sv, az + axis_z * su) in vmap:
                                sup += 1
                    if sup >= 5:
                        wall_val = up
                        break
            if wall_val is not None:
                adds[(ax, ay, az)] = wall_val

        if not adds:
            break
        for (ax, ay, az), (m, p2) in adds.items():
            vmap[(ax, ay, az)] = (m, p2)
            vox_buckets.setdefault((ax >> 4, az >> 4), []).append((ax, ay, az, m, p2))
            carve_set.discard((ax, ay, az))
        repaired_total += len(adds)
    return repaired_total


def _sanitize_dungeon_carve_buckets(rec: dict) -> int:
    """Prevent dungeon carve_spans from digging open void chasms below lowest solid structure voxels."""
    cb_map = rec.get("carve_buckets")
    if not cb_map:
        return 0
    col_min_dy: dict[tuple[int, int], int] = {}
    for buck in (rec.get("vox_buckets") or {}).values():
        for dx, dy, dz, m, _p2 in buck:
            if m != 0:
                k = (int(dx), int(dz))
                prev = col_min_dy.get(k)
                if prev is None or int(dy) < prev:
                    col_min_dy[k] = int(dy)
    clamped = 0
    new_cb: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
    for bkey, spans in cb_map.items():
        kept: list[tuple[int, int, int, int]] = []
        for dx, dz, ylo, yhi in spans:
            idx_k = (int(dx), int(dz))
            y_lo_orig = int(ylo)
            y_hi_orig = int(yhi)
            if idx_k in col_min_dy:
                eff_lo = max(y_lo_orig, col_min_dy[idx_k])
            else:
                eff_lo = max(y_lo_orig, 1)
            if eff_lo != y_lo_orig:
                clamped += 1
            if eff_lo <= y_hi_orig:
                kept.append((int(dx), int(dz), eff_lo, y_hi_orig))
        if kept:
            new_cb[bkey] = kept
    rec["carve_buckets"] = new_cb
    return clamped


def _repair_single_captured_chunk(cx: int, cz: int, body: bytes) -> bytes:
    """Repair irregular bomb holes in vertical MAT_COLOR dungeon walls of one captured chunk."""
    if not body:
        return body
    try:
        p = 0
        cblob = None
        n = len(body)
        while p < n:
            tag = body[p]
            if tag == 0x0F:
                break
            fid, wt_f = tag >> 3, tag & 7
            p += 1
            if wt_f in (2, 3):
                _, p = _read_uleb(body, p)
            elif wt_f == 6:
                ln, p = _read_uleb(body, p)
                if fid == 2:
                    cblob = body[p:p + ln]
                    break
                p += ln
            elif wt_f in (0, 1):
                pass
            else:
                break
        if not cblob:
            return body
        vox = zlib.decompressobj(15).decompress(cblob)
        if len(vox) < 25 or vox[:5] != b"kiwid":
            return body
        ver = struct.unpack_from("<I", vox, 5)[0]
        magic = b"kiwic" + struct.pack("<I", ver)
        hdr_len = 87 if ver >= 29 else 77
        pos = vox.find(magic)
        subs: dict[int, tuple[int, int, list[int], list[int]]] = {}
        color_upper = 0
        for sub_i in range(16):
            if pos == -1 or pos + hdr_len > len(vox):
                break
            flag = struct.unpack_from("<I", vox, pos + hdr_len - 4)[0]
            arr_off = pos + hdr_len
            if flag != 0 and arr_off + 0x8000 <= len(vox):
                if 4 <= sub_i <= 11:
                    p1 = list(struct.unpack_from("<4096H", vox, arr_off))
                    p2 = list(struct.unpack_from("<4096I", vox, arr_off + 0x2000))
                    for m in p1:
                        if m in (MAT_COLOR, MAT_GLOW_COLOR):
                            color_upper += 1
                    subs[sub_i] = (pos, arr_off, p1, p2)
                pos = vox.find(magic, arr_off + 0x8000)
            else:
                pos = vox.find(magic, arr_off)
        if color_upper < 64:
            return body
        vox_ba = bytearray(vox)
        wall_pts: dict[tuple[int, int, int], tuple[int, int]] = {}
        all_solid: set[tuple[int, int, int]] = set()
        for si, (_pos_s, _aoff_s, p1, p2) in subs.items():
            yb = si * 16
            for idx, m in enumerate(p1):
                if m != 0:
                    coord = (idx & 15, yb + (idx >> 8), (idx >> 4) & 15)
                    all_solid.add(coord)
                    if m in (MAT_COLOR, MAT_GLOW_COLOR):
                        wall_pts[coord] = (m, p2[idx])
        if len(wall_pts) < 64:
            return body

        cand_holes: set[tuple[int, int, int]] = set()
        for (lx, wy, lz) in wall_pts:
            if wy < 70 or wy > 186:
                continue
            for ox, oy, oz in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                nx, ny, nz = lx + ox, wy + oy, lz + oz
                if 0 <= nx < 16 and 70 <= ny <= 186 and 0 <= nz < 16 and (nx, ny, nz) not in all_solid:
                    cand_holes.add((nx, ny, nz))

        changed_subs: set[int] = set()
        for _pass in range(2):
            fills: list[tuple[int, int, int, int, int]] = []
            for ax, ay, az in cand_holes:
                if (ax, ay, az) in all_solid:
                    continue
                up = None
                dn = None
                for d in range(1, 5):
                    if up is None and (ax, ay + d, az) in wall_pts:
                        up = wall_pts[(ax, ay + d, az)]
                    if dn is None and (ax, ay - d, az) in wall_pts:
                        dn = wall_pts[(ax, ay - d, az)]
                if up is None or dn is None:
                    continue
                fill_val = None
                for axis_x, axis_z in ((1, 0), (0, 1)):
                    pos_s = None
                    neg_s = None
                    for d in range(1, 5):
                        kp = (ax + axis_x * d, ay, az + axis_z * d)
                        kn = (ax - axis_x * d, ay, az - axis_z * d)
                        if pos_s is None and kp in wall_pts:
                            pos_s = wall_pts[kp]
                        if neg_s is None and kn in wall_pts:
                            neg_s = wall_pts[kn]
                    if pos_s is not None and neg_s is not None:
                        sup = 0
                        for su in (-1, 0, 1):
                            for sv in (-1, 0, 1):
                                if su == 0 and sv == 0:
                                    continue
                                if (ax + axis_x * su, ay + sv, az + axis_z * su) in wall_pts:
                                    sup += 1
                        if sup >= 5:
                            fill_val = up
                            break
                if fill_val is not None:
                    fills.append((ax, ay, az, fill_val[0], fill_val[1]))
            if not fills:
                break
            for ax, ay, az, fm, fp2 in fills:
                si = ay >> 4
                if si not in subs:
                    continue
                _pos_s, _aoff_s, p1, p2 = subs[si]
                idx = ((ay & 15) << 8) | (az << 4) | ax
                p1[idx] = fm
                p2[idx] = fp2
                wall_pts[(ax, ay, az)] = (fm, fp2)
                all_solid.add((ax, ay, az))
                changed_subs.add(si)

        if changed_subs:
            for si in changed_subs:
                pos_s, arr_off, p1, p2 = subs[si]
                flag = 4096 - p1.count(0)
                struct.pack_into("<I", vox_ba, pos_s + hdr_len - 4, flag)
                struct.pack_into("<4096H", vox_ba, arr_off, *p1)
                struct.pack_into("<4096I", vox_ba, arr_off + 0x2000, *p2)
            return build_chunk_0x0744d098(cx, cz, bytes(vox_ba))
    except Exception:
        pass
    return body


def _get_captured_terrain_patches() -> dict[str, tuple[tuple[int, ...], ...]]:
    """Lazy-load official captured 32x32 heightfield patch families for authentic Trove terrain synthesis."""
    global _PATCH_ATLAS_CACHE
    if _PATCH_ATLAS_CACHE is not None:
        return _PATCH_ATLAS_CACHE
    with _PATCH_ATLAS_LOCK:
        if _PATCH_ATLAS_CACHE is not None:
            return _PATCH_ATLAS_CACHE
        out: dict[str, tuple[tuple[int, ...], ...]] = {}
        try:
            if os.path.isfile(_DEFAULT_PATCH_ATLAS_PATH):
                with gzip.open(_DEFAULT_PATCH_ATLAS_PATH, "rb") as f:
                    raw = json.loads(f.read().decode("utf-8"))
                for fam, recs in (raw.get("families") or {}).items():
                    grids = []
                    for r in recs:
                        dh = r.get("dh") or []
                        if len(dh) == 1024:
                            grids.append(tuple(int(v) for v in dh))
                    if grids:
                        out[str(fam)] = tuple(grids)
        except Exception:
            out = {}
        _PATCH_ATLAS_CACHE = out
        return out


def _sample_patch32_sym(grid: tuple[int, ...], u_norm: float, v_norm: float, rot: int) -> float:
    """Bilinearly sample a 32x32 official terrain heightfield patch with dihedral symmetry (rot 0..7)."""
    u = (u_norm % 1.0)
    v = (v_norm % 1.0)
    if rot & 4:
        u = 1.0 - u
    r2 = rot & 3
    if r2 == 1:
        u, v = v, 1.0 - u
    elif r2 == 2:
        u, v = 1.0 - u, 1.0 - v
    elif r2 == 3:
        u, v = 1.0 - v, u
    gx = u * 31.0
    gz = v * 31.0
    x0 = int(gx) & 31
    z0 = int(gz) & 31
    x1 = (x0 + 1) if x0 < 31 else 31
    z1 = (z0 + 1) if z0 < 31 else 31
    fx = gx - int(gx)
    fz = gz - int(gz)
    r0 = z0 << 5
    r1 = z1 << 5
    h00 = grid[r0 + x0]
    h10 = grid[r0 + x1]
    h01 = grid[r1 + x0]
    h11 = grid[r1 + x1]
    hx0 = h00 + (h10 - h00) * fx
    hx1 = h01 + (h11 - h01) * fx
    return hx0 + (hx1 - hx0) * fz


def _terrace_height(h_float: float, step: float = 3.0, sharpness: float = 0.65) -> float:
    """Apply Trove-style soft stepped plateau terracing while avoiding harsh vertical shear cliffs."""
    s = max(1.0, float(step))
    q = math.floor(h_float / s)
    rem = (h_float - q * s) / s
    # Smoothstep bevel across step edges (0..0.38 rises smoothly, 0.38..1.0 flat plateau)
    t = max(0.0, min(1.0, rem / max(0.15, 1.0 - sharpness)))
    st = t * t * (3.0 - 2.0 * t)
    return q * s + st * s


def _world_structures_part_paths() -> list[str]:
    """Return sorted multi-part gzip chunks for `world_structures.json.gz.part*`."""
    return sorted(glob.glob(f"{_DEFAULT_STRUCT_PATH}.part*"))


def _world_structures_cache_info(cn_mode: bool) -> tuple[str, str, tuple]:
    """Return `(cache_path, recipe_path, sig)` for cached offline structures + recipe dungeons."""
    data_dir = os.path.dirname(_DEFAULT_STRUCT_PATH)
    recipe_path = os.path.join(data_dir, "captured_recipe_dungeons.json.gz")
    designs_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "world_designs.py")
    tag = "cn1044" if cn_mode else "intl461"
    cache_path = os.path.join(data_dir, f"world_structures_cache_{tag}.pkl")
    custom_flag = (os.environ.get("TROVE_CUSTOM_DESIGNS", "1") == "1")
    struct_sources = [_DEFAULT_STRUCT_PATH] if os.path.isfile(_DEFAULT_STRUCT_PATH) else _world_structures_part_paths()
    sig_files = []
    for p in (*struct_sources, recipe_path, designs_path):
        if os.path.isfile(p):
            st = os.stat(p)
            sig_files.append((os.path.basename(p), st.st_size, st.st_mtime_ns))
        else:
            sig_files.append((os.path.basename(p), -1, -1))
    return cache_path, recipe_path, (bool(cn_mode), custom_flag, tuple(sig_files))


def _decode_captured_dungeon_entry(d: dict, cn_mode: bool) -> dict:
    """Decode one gzip-JSON dungeon entry into bucketed runtime format."""
    did = str(d["id"])
    pal = []
    for m_raw, p2_raw in d.get("palette", []):
        m_i, p2_i = int(m_raw), int(p2_raw)
        if cn_mode and m_i in _CN1044_UNSUPPORTED_MATS:
            m_i = MAT_COLOR if p2_i != 0 else MAT_STONE
        pal.append((m_i, p2_i))
    scnt_tbl = []
    for b64 in d.get("scnt_table", []):
        try:
            scnt_tbl.append(base64.b64decode(b64))
        except Exception:
            scnt_tbl.append(b"")

    vox_buckets: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
    for dx, dy, dz, pidx in d.get("voxels", []):
        m, p2 = pal[pidx]
        vox_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, m, p2))

    carve_buckets: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
    for dx, dz, ylo, yhi in d.get("carve_spans", []):
        carve_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dz, ylo, yhi))

    scnt_buckets: dict[tuple[int, int], list[tuple[int, int, int, bytes]]] = {}
    for dx, dy, dz, sidx in d.get("scnts", []):
        sd = scnt_tbl[sidx] if 0 <= sidx < len(scnt_tbl) else b""
        if _scnt_sdata_valid(sd):
            scnt_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, sd))

    rec = {
        "id": did,
        "tier": int(d.get("tier", 3)),
        "biomes": list(d.get("biomes", [])),
        "rx": int(d.get("rx", 24)),
        "rz": int(d.get("rz", 24)),
        "dy_min": int(d.get("dy_min", -16)),
        "dy_max": int(d.get("dy_max", 48)),
        "vox_buckets": vox_buckets,
        "carve_buckets": carve_buckets,
        "scnt_buckets": scnt_buckets,
        "boss_point": tuple(d.get("boss_point", (0, 1, 0))),
        "miniboss_points": [tuple(pt) for pt in d.get("miniboss_points", [])],
        "guard_points": [tuple(pt) for pt in d.get("guard_points", [])],
        "trap_points": [tuple(pt) for pt in d.get("trap_points", [])],
    }
    if d.get("is_recipe"):
        rec["is_recipe"] = True
    _repair_captured_dungeon_rec(rec)
    return rec


def _get_world_structures() -> dict:
    """Lazy-load offline baked official dungeons, e_*.blueprint landmarks & safe scnts."""
    global _STRUCT_CACHE
    if _STRUCT_CACHE is not None:
        return _STRUCT_CACHE
    with _STRUCT_LOCK:
        if _STRUCT_CACHE is not None:
            return _STRUCT_CACHE
        cn_mode = (os.environ.get("TROVE_COMP40_FORMAT", "1044") != "461")
        cache_path, recipe_path, cache_sig = _world_structures_cache_info(cn_mode)
        if os.path.isfile(cache_path):
            try:
                with open(cache_path, "rb") as f_c:
                    cached = pickle.load(f_c)
                if (
                    isinstance(cached, dict)
                    and cached.get("sig") == cache_sig
                    and isinstance(cached.get("data"), dict)
                    and "recipe_dungeons" in cached["data"]
                ):
                    _STRUCT_CACHE = cached["data"]
                    return _STRUCT_CACHE
            except Exception:
                pass
        loaded = {
            "dungeons_by_id": {},
            "dungeons_by_biome": {},
            "recipe_dungeons": [],
            "landmarks_by_biome": {},
            "normal_landmarks_by_biome": {},
            "grand_landmarks_by_biome": {},
            "spawn_structures": {},
            "outpost_beam_scnt": b"",
            "jump_pad_scnt": b"",
            "ladder_scnt": b"",
            "torches": {},
            "deco": {},
        }
        try:
            raw = None
            if os.path.isfile(_DEFAULT_STRUCT_PATH):
                with gzip.open(_DEFAULT_STRUCT_PATH, "rb") as f:
                    raw = json.loads(f.read().decode("utf-8"))
            else:
                part_paths = _world_structures_part_paths()
                if part_paths:
                    raw_gz = b"".join(open(pp, "rb").read() for pp in part_paths)
                    raw = json.loads(gzip.decompress(raw_gz).decode("utf-8"))
            if raw is not None:

                for d in raw.get("captured_dungeons", []):
                    rec = _decode_captured_dungeon_entry(d, cn_mode)
                    did = rec["id"]
                    loaded["dungeons_by_id"][did] = rec
                    for bk in rec["biomes"]:
                        loaded["dungeons_by_biome"].setdefault(bk, []).append(rec)

                # Strict per-biome captured dungeon assignments (prevent cross-biome leakage)
                by_id = loaded["dungeons_by_id"]
                _dng_biome_overrides: dict[str, tuple[str, ...]] = {
                    "pirate_lair_1star":           ("drowned", "treasure_isles"),
                    "pirate_cove_lair_1star":      ("drowned", "treasure_isles"),
                    "pirate_fort_3star":           ("drowned", "treasure_isles"),
                    "pirate_galleon_3star":        ("drowned", "treasure_isles"),
                    "permafrost_ice_tower_1star":  ("tundra",),
                    "ashen_foundry_3star":         ("dragonfire",),
                    "dragon_citadel_3star":        ("dragonfire",),
                    "frontier_mine_fort_3star":    ("desert",),
                    "frontier_outpost_lair_1star": ("desert",),
                    "spires_dragon_temple_3star":  ("spires",),
                    "neon_purple_spire_3star":     ("neoncity",),
                    "candoria_sweet_lair_1star":   ("spires",),  # 三层圆攒尖顶朱红宝塔，归入蓬丘仙境 spires
                    "cursed_skull_tower_3star":    ("cursedvale",),
                    "highlands_crypt_3star":       ("highlands", "cursedvale", "hub_outer"),
                    "highlands_bandit_camp_1star": ("highlands", "hub_outer"),
                    "highlands_owl_shrine_1star":  ("highlands", "hub_outer"),
                    "shadow_wolf_lair_1star":      ("shadow",),
                }
                for did_ov, allowed_b in _dng_biome_overrides.items():
                    if did_ov in by_id:
                        by_id[did_ov]["biomes"] = list(allowed_b)
                loaded["dungeons_by_biome"] = {}
                for rec_b in by_id.values():
                    for bk in rec_b.get("biomes", []):
                        loaded["dungeons_by_biome"].setdefault(bk, []).append(rec_b)
                loaded["all_captured_t1"] = [
                    rec for rec in by_id.values()
                    if int(rec.get("tier", 1)) == 1 and not rec.get("is_recipe")
                ]
                loaded["all_captured_t3"] = [
                    rec for rec in by_id.values()
                    if int(rec.get("tier", 1)) >= 3 and not rec.get("is_recipe")
                ]

                lm_shared: dict[str, dict] = {}
                for bk, lms in (raw.get("biome_landmarks") or {}).items():
                    all_lst = []
                    norm_lst = []
                    grand_lst = []
                    for lm in lms:
                        nm = str(lm["name"])
                        cached_lm = lm_shared.get(nm)
                        if cached_lm is None:
                            pal = [int(c) for c in lm.get("palette", [])]
                            vb = {}
                            for dx, dy, dz, pidx in lm.get("voxels", []):
                                vb.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, MAT_COLOR, pal[pidx]))
                            cached_lm = {
                                "name": nm,
                                "rx": int(lm.get("rx", 6)),
                                "rz": int(lm.get("rz", 6)),
                                "height": int(lm.get("height", 16)),
                                "obs_r": int(lm.get("obs_r", 3)),
                                "tier": str(lm.get("tier", "normal")),
                                "vox_buckets": vb,
                            }
                            lm_shared[nm] = cached_lm
                        all_lst.append(cached_lm)
                        if cached_lm["tier"] == "grand":
                            grand_lst.append(cached_lm)
                        else:
                            norm_lst.append(cached_lm)
                    loaded["landmarks_by_biome"][bk] = all_lst
                    loaded["normal_landmarks_by_biome"][bk] = norm_lst or all_lst
                    loaded["grand_landmarks_by_biome"][bk] = grand_lst or all_lst

                for ss_id, ss in (raw.get("spawn_structures") or {}).items():
                    pal = []
                    for m_raw, p2_raw in ss.get("palette", []):
                        m_i, p2_i = int(m_raw), int(p2_raw)
                        if cn_mode and m_i in _CN1044_UNSUPPORTED_MATS:
                            m_i = MAT_COLOR if p2_i != 0 else MAT_STONE
                        pal.append((m_i, p2_i))
                    scnt_tbl = []
                    for b64 in ss.get("scnt_table", []):
                        try:
                            scnt_tbl.append(base64.b64decode(b64))
                        except Exception:
                            scnt_tbl.append(b"")
                    vox_buckets: dict[tuple[int, int], list[tuple[int, int, int, int, int]]] = {}
                    for dx, dy, dz, pidx in ss.get("voxels", []):
                        m, p2 = pal[pidx]
                        vox_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, m, p2))
                    carve_buckets: dict[tuple[int, int], list[tuple[int, int, int, int]]] = {}
                    for dx, dz, ylo, yhi in ss.get("carve_spans", []):
                        carve_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dz, ylo, yhi))
                    scnt_buckets: dict[tuple[int, int], list[tuple[int, int, int, bytes]]] = {}
                    for dx, dy, dz, sidx in ss.get("scnts", []):
                        sd = scnt_tbl[sidx] if 0 <= sidx < len(scnt_tbl) else b""
                        if _scnt_sdata_valid(sd):
                            scnt_buckets.setdefault((dx >> 4, dz >> 4), []).append((dx, dy, dz, sd))
                    floor_map = {(int(dx), int(dz)): int(f_dy) for dx, dz, f_dy in ss.get("floors", [])}
                    obstacles = {(int(dx), int(dz)) for dx, dz in ss.get("obstacles", [])}
                    loaded["spawn_structures"][str(ss_id)] = {
                        "id": str(ss_id),
                        "rx": int(ss.get("rx", 20)),
                        "rz": int(ss.get("rz", 20)),
                        "spawn_dy": int(ss.get("spawn_dy", 1)),
                        "include_beam": bool(ss.get("include_beam", False)),
                        "vox_buckets": vox_buckets,
                        "carve_buckets": carve_buckets,
                        "scnt_buckets": scnt_buckets,
                        "floor_map": floor_map,
                        "obstacles": obstacles,
                    }

                sc = raw.get("safe_scnt") or {}
                for k_src, k_dst in (
                    ("outpost_beam", "outpost_beam_scnt"),
                    ("jump_pad", "jump_pad_scnt"),
                    ("ladder", "ladder_scnt"),
                ):
                    b64 = sc.get(k_src, "")
                    if b64:
                        try:
                            sd_top = base64.b64decode(b64)
                            if _scnt_sdata_valid(sd_top):
                                loaded[k_dst] = sd_top
                        except Exception:
                            pass
                for map_key in ("torches", "deco"):
                    out_m = {}
                    for bk, arr in (sc.get(map_key) or {}).items():
                        dec = []
                        for s64 in arr:
                            try:
                                sd_item = base64.b64decode(s64)
                                if _scnt_sdata_valid(sd_item):
                                    dec.append(sd_item)
                            except Exception:
                                pass
                        if dec:
                            out_m[bk] = dec
                    fb_list = out_m.get("highlands") or []
                    if fb_list:
                        for bk in (sc.get(map_key) or {}).keys():
                            if bk not in out_m:
                                out_m[bk] = list(fb_list)
                    loaded[map_key] = out_m
        except Exception:
            pass
        if os.path.isfile(recipe_path):
            try:
                with gzip.open(recipe_path, "rb") as f_rec:
                    raw_rec = json.loads(f_rec.read().decode("utf-8"))
                rec_list = raw_rec.get("captured_recipe_dungeons") or raw_rec.get("captured_dungeons") or []
                existing_r = {r.get("id") for r in loaded["recipe_dungeons"]}
                for d_rec in rec_list:
                    rec = _decode_captured_dungeon_entry(d_rec, cn_mode)
                    rec["is_recipe"] = True
                    did = rec["id"]
                    loaded["dungeons_by_id"][did] = rec
                    if did not in existing_r:
                        loaded["recipe_dungeons"].append(rec)
                        existing_r.add(did)
                    for bk in rec["biomes"]:
                        blist = loaded["dungeons_by_biome"].setdefault(bk, [])
                        if not any(it.get("id") == did for it in blist):
                            blist.append(rec)
            except Exception:
                pass
        if os.environ.get("TROVE_CUSTOM_DESIGNS", "1") == "1":
            try:
                import world_designs
                world_designs.register_custom_structures(loaded)
            except Exception:
                pass
        by_id_all = loaded.get("dungeons_by_id") or {}
        loaded["all_captured_t1"] = [
            rec for rec in by_id_all.values()
            if int(rec.get("tier", 1)) == 1 and not rec.get("is_recipe")
        ]
        loaded["all_captured_t3"] = [
            rec for rec in by_id_all.values()
            if int(rec.get("tier", 1)) >= 3 and not rec.get("is_recipe")
        ]
        for rec_s in by_id_all.values():
            _sanitize_dungeon_carve_buckets(rec_s)
        try:
            tmp_c = f"{cache_path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_c, "wb") as f_w:
                pickle.dump({"sig": cache_sig, "data": loaded}, f_w, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_c, cache_path)
        except Exception:
            pass
        _STRUCT_CACHE = loaded
        return _STRUCT_CACHE


def _get_terrain_corpus() -> dict:
    """Lazy-load offline-extracted B1 terrain blueprint corpus (never touches .raw at runtime)."""
    global _CORPUS_CACHE
    if _CORPUS_CACHE is not None:
        return _CORPUS_CACHE
    with _CORPUS_LOCK:
        if _CORPUS_CACHE is not None:
            return _CORPUS_CACHE
        loaded = {"stamps_by_cat": {}, "flora_scnt": [], "deco_scnt": []}
        try:
            if os.path.isfile(_DEFAULT_CORPUS_PATH):
                with gzip.open(_DEFAULT_CORPUS_PATH, "rb") as f:
                    raw = json.loads(f.read().decode("utf-8"))
                by_cat = {}
                for st in raw.get("stamps", []):
                    cat = st.get("category", "detail")
                    raw_vox = [tuple(v) for v in st.get("voxels", []) if 0 <= int(v[1]) < 48]
                    if not raw_vox:
                        continue
                    min_dy = min(int(v[1]) for v in raw_vox)
                    vox = []
                    max_rx = 1
                    max_rz = 1
                    for v in raw_vox:
                        dx, dy, dz, m, p2 = int(v[0]), int(v[1]) - min_dy, int(v[2]), int(v[3]), int(v[4])
                        if 0 <= dy < 40:
                            vox.append((dx, dy, dz, m, p2))
                            if abs(dx) > max_rx:
                                max_rx = abs(dx)
                            if abs(dz) > max_rz:
                                max_rz = abs(dz)
                    if not vox:
                        continue
                    scnts = []
                    for dx, dy, dz, b64 in st.get("scnts", []):
                        try:
                            sd = base64.b64decode(b64)
                            n_dy = int(dy) - min_dy
                            if 0 <= n_dy < 40 and _scnt_sdata_valid(sd):
                                scnts.append((int(dx), n_dy, int(dz), sd))
                        except Exception:
                            pass
                    by_cat.setdefault(cat, []).append({"voxels": vox, "scnts": scnts, "rx": max_rx, "rz": max_rz})
                loaded["stamps_by_cat"] = by_cat
                for s in raw.get("safe_scnt", []):
                    try:
                        sd = base64.b64decode(s["sdata_b64"])
                    except Exception:
                        continue
                    if not _scnt_sdata_valid(sd):
                        continue
                    txt = sd.decode("latin1", errors="ignore")
                    if "plant/" in txt:
                        loaded["flora_scnt"].append(sd)
                    elif "placeable/deco/" in txt and "tutorial_tower_beam" not in txt:
                        loaded["deco_scnt"].append(sd)
        except Exception:
            pass
        _CORPUS_CACHE = loaded
        return _CORPUS_CACHE


def _encode_sub_tail(scnt_entries) -> bytes:
    """Encode kiwic subchunk static-placeable (scnt) list + dcnt=0 terminator."""
    if not scnt_entries:
        return b"\x00\x00"
    out = bytearray(uleb_enc(len(scnt_entries)))
    for lx, ly, lz, sdata in scnt_entries:
        out.append((lx & 15) << 1)
        out.append((ly & 15) << 1)
        out.append((lz & 15) << 1)
        out += uleb_enc(len(sdata))
        out += sdata
    out.append(0)  # dcnt = 0
    return bytes(out)


def _biome_color(
    wx: int,
    wz: int,
    h: int,
    temp: float,
    humid: float,
    detail: float = 0.0,
    spawn_x: float = DEFAULT_SPAWN_X,
    spawn_z: float = DEFAULT_SPAWN_Z,
    biome: str = "highlands",
) -> tuple[tuple[int, int], tuple[int, int]]:
    """Select realistic multi-strata organic surface & subsurface (mat, p2) per biome (no checkerboard tiling)."""
    spec = BIOME_SPECS.get(biome, BIOME_SPECS["highlands"])
    # Spawn outpost stone plaza (flat r <= 10.5 around outpost center; Shadow & Geode use their own captured sanctums)
    pdx = wx - (spawn_x + 3.0)
    pdz = wz - spawn_z
    pdist2 = pdx * pdx + pdz * pdz
    if biome not in ("shadow", "geode") and pdist2 <= 10.5 * 10.5 and h == 97:
        p1c, p2c, trim_c = spec["plaza"]
        if pdist2 >= 8.8 * 8.8 or (18.0 <= pdist2 <= 25.0):
            return (MAT_COLOR, trim_c), (MAT_STONE, P2_ZERO)
        p_n = _value_noise2d(wx * 0.22, wz * 0.22, 4111)
        if biome == "highlands" and p_n > 0.55:
            return (MAT_MOSS_PATH, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
        if biome == "neoncity" and (abs(int(pdx)) == 4 or abs(int(pdz)) == 4):
            return (MAT_COLOR, 0x7000A8C6), (MAT_STONE, P2_ZERO)
        return (MAT_COLOR, p1c if p_n > -0.15 else p2c), (MAT_STONE, P2_ZERO)

    if biome == "dragonfire":
        if abs(detail) > 0.45 and h >= 104:
            return (MAT_COLOR, 0x30FF4D00), (MAT_COLOR, 0x705A1E10)
        n_df = _value_noise2d(wx * 0.14, wz * 0.14, 3107)
        if h >= 116:
            c = 0x70302933 if n_df > 0.0 else 0x701E1922
            return (MAT_COLOR, c), (MAT_STONE, P2_STONE_DEEP)
        if abs(detail) > 0.36:
            return (MAT_COLOR, 0x70D9531E), (MAT_DIRT, 0x00000011)
        if h <= 102 and temp > -0.15:
            return (MAT_GRASS, 0x00000009), (MAT_DIRT, 0x00000011)
        if n_df > 0.52:
            c = 0x70C48329
        elif n_df > -0.10:
            c = 0x70473C44
        else:
            c = 0x70372E36
        return (MAT_COLOR, c), (MAT_DIRT, 0x00000011)

    if biome == "candoria":
        if h >= 111 and abs(detail) > 0.40:
            return (MAT_COLOR, 0x30FF9AD5), (MAT_COLOR, 0x70FFF6FA)
        if h >= 106 and (h & 1):
            return (MAT_COLOR, 0x70FFF6FA), (MAT_COLOR, 0x70D99B5E)
        if h >= 103 and abs(detail) > 0.42:
            return (MAT_COLOR, 0x70F3BE7A), (MAT_COLOR, 0x70C67F45)
        swirl = _fbm2d(wx * 0.012, wz * 0.012, 7309, octaves=2) + detail * 0.28 + (h - 97) * 0.035
        if swirl < -0.22:
            c_candy = 0x70FF9BC9  # strawberry frosting pink
        elif swirl < 0.02:
            c_candy = 0x708CEFD0  # mint cream
        elif swirl < 0.24:
            c_candy = 0x70FFE58F  # buttercup lemon
        else:
            c_candy = 0x709AC8FF  # blueberry sky icing
        return (MAT_COLOR, c_candy), (MAT_COLOR, 0x70D69A5C)

    if biome == "neoncity":
        if (95 <= h <= 102) and ((wx & 15) == 0 or (wz & 15) == 0):
            road_sel = _value_noise2d((wx >> 4) * 0.35, (wz >> 4) * 0.35, 5119)
            grid_c = 0x7000E5FF if road_sel >= 0.0 else 0x70E838FF
            return (MAT_COLOR, grid_c), (MAT_COLOR, 0x70121826)
        n_nc = _value_noise2d(wx * 0.09, wz * 0.09, 5113)
        c = 0x701D263B if n_nc > 0.12 else 0x70141A29
        return (MAT_COLOR, c), (MAT_COLOR, 0x700E131F)

    if biome == "faeforest":
        n_p = _value_noise2d(wx * 0.13, wz * 0.13, 5209)
        if detail > 0.42:
            return (MAT_COLOR, 0x7072C4B8), (MAT_DIRT, P2_DIRT_LIVE)
        if n_p > 0.62:
            return (MAT_COLOR, 0x709E7CFF), (MAT_DIRT, P2_DIRT_LIVE)
        if humid > 0.15:
            return (MAT_GRASS, P2_GRASS_SHADE if n_p < -0.20 else P2_GRASS_DIRT), (MAT_DIRT, P2_DIRT_LIVE)
        return (MAT_GRASS, P2_GRASS_DIRT if n_p > -0.25 else P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)

    if biome == "cursedvale":
        if h >= 108 and abs(detail) > 0.28:
            return (MAT_COLOR, 0x70747985), (MAT_STONE, P2_STONE_DEEP)
        n_p = _value_noise2d(wx * 0.11, wz * 0.11, 5303)
        if n_p > 0.56:
            return (MAT_COLOR, 0x705BA644), (MAT_COLOR, 0x702C223B)
        c = 0x703B2F4D if n_p > -0.10 else 0x70495447
        return (MAT_COLOR, c), (MAT_COLOR, 0x70271E36)

    if biome == "desert":
        if h >= 106:
            strata = (h & 3)
            c = (0x70C76443, 0x70B35336, 0x70D98254, 0x70A4462E)[strata]
            return (MAT_COLOR, c), (MAT_COLOR, 0x708C3C28)
        if humid > 0.12 and h <= 97:
            return (MAT_GRASS, 0x00000006), (MAT_DIRT, P2_DIRT_LIVE)
        dune_n = _value_noise2d(wx * 0.045, wz * 0.11, 5351)
        c = 0x70E6C97A if dune_n > 0.05 else 0x70D8B25C
        return (MAT_COLOR, c), (MAT_COLOR, 0x70C99E48)

    if biome == "spires":
        n_sp = _value_noise2d(wx * 0.12, wz * 0.12, 5399)
        if h >= 115 or abs(detail) > 0.44:
            c = 0x70C8C3B8 if n_sp > 0.0 else 0x709E9A8E
            return (MAT_COLOR, c), (MAT_STONE, P2_STONE_DEEP)
        if temp > -0.05 or detail < 0.15:
            return (MAT_GRASS, 0x0000000E), (MAT_DIRT, P2_DIRT_LIVE)
        c = 0x704EA65A if n_sp > 0.08 else 0x706CBF6B
        return (MAT_COLOR, c), (MAT_DIRT, P2_DIRT_LIVE)

    if biome == "geode":
        n_g = _value_noise2d(wx * 0.15, wz * 0.15, 5417)
        if abs(detail) > 0.40 or n_g > 0.65:
            return (55, 0x0046FADA), (MAT_DIRT, 0x00000010)
        if h >= 107:
            if n_g < -0.45:
                return (MAT_COLOR, 0x20EFD750), (104, P2_ZERO)
            return (104, P2_ZERO), (104, P2_ZERO)
        if humid > 0.20 and abs(detail) > 0.22:
            return (50, 0x20000010), (MAT_DIRT, 0x00000010)
        return (MAT_DIRT, 0x00000011 if n_g < -0.15 else 0x00000010), (MAT_DIRT, 0x00000010)

    if biome == "club":
        d_is2 = (wx - spawn_x) ** 2 + (wz - spawn_z) ** 2
        if d_is2 <= 32.0 * 32.0 and 95 <= h <= 98:
            if (abs(int(wx - spawn_x)) % 8 == 0) or (abs(int(wz - spawn_z)) % 8 == 0):
                return (MAT_COLOR, 0x70D6B458), (MAT_STONE, P2_ZERO)
            n_cl = _value_noise2d(wx * 0.14, wz * 0.14, 5507)
            return (MAT_COLOR, 0x70EFECE6 if n_cl > -0.1 else 0x70E2DED5), (MAT_STONE, P2_ZERO)
        if h <= SEA_LEVEL + 2:
            return (MAT_COLOR, 0x70EDD89D), (MAT_COLOR, 0x70D4BA7E)
        if _value_noise2d(wx * 0.16, wz * 0.16, 5501) > 0.62:
            return (MAT_COLOR, 0x70FFB3D9), (MAT_DIRT, P2_DIRT_LIVE)
        return (MAT_GRASS, P2_GRASS_WARM), (MAT_DIRT, P2_DIRT_LIVE)

    if biome == "shadow":
        if h >= 106 or abs(detail) > 0.34:
            return (104, P2_ZERO), (68, P2_ZERO)
        n_sh = _value_noise2d(wx * 0.14, wz * 0.14, 5573)
        if n_sh > 0.58:
            return (MAT_COLOR, 0x78252031), (68, P2_ZERO)
        if n_sh < -0.58:
            return (MAT_COLOR, 0x717C878E), (68, P2_ZERO)
        if abs(n_sh) < 0.14:
            return (MAT_COLOR, 0x70241936), (68, P2_ZERO)
        return (68, P2_ZERO), (68, P2_ZERO)

    if biome == "tundra":
        n_tu = _value_noise2d(wx * 0.09, wz * 0.09, 5623)
        if h >= 112 and abs(detail) > 0.35:
            return (18, P2_ZERO), (MAT_COLOR, 0x709FD8F5)
        if abs(detail) > 0.43 and h < 112:
            return (MAT_CRYSTAL_STONE, P2_ZERO), (MAT_STONE, P2_STONE_DEEP)
        if h >= 114:
            c = 0x70F0FAFF if n_tu > 0.05 else 0x70DDF1FC
            return (MAT_COLOR, c), (MAT_STONE, P2_STONE_DEEP)
        if h <= 90:
            c = 0x709EE8FF if n_tu > 0.0 else 0x7084D8F5
            return (MAT_COLOR, c), (MAT_COLOR, 0x706CB8D9)
        if abs(detail) > 0.36:
            c = 0x7098B9CC if n_tu > 0.0 else 0x707EA0B5
            return (MAT_COLOR, c), (MAT_STONE, P2_STONE_DEEP)
        c = 0x70ECF7FF if n_tu > -0.15 else 0x70DCEEFB
        return (MAT_COLOR, c), (MAT_DIRT, 0x00000010)

    if biome == "jurassic":
        n_ju = _value_noise2d(wx * 0.12, wz * 0.12, 5689)
        if h >= 105 and n_ju > 0.68:
            return (MAT_COLOR, 0x30FFA21A), (MAT_COLOR, 0x706B7D4E)
        if h >= 109:
            c = 0x706B7D4E if n_ju > 0.0 else 0x7056663D
            return (MAT_COLOR, c), (MAT_STONE, P2_STONE_DEEP)
        if detail > 0.38:
            return (MAT_COLOR, 0x7077A843), (MAT_DIRT, P2_DIRT_LIVE)
        if n_ju < -0.54:
            return (MAT_COLOR, 0x70A6E22E), (MAT_DIRT, P2_DIRT_LIVE)
        return (MAT_GRASS, P2_GRASS_SHADE if humid > 0.05 else P2_GRASS_WARM), (MAT_DIRT, P2_DIRT_LIVE)

    if biome in ("treasure_isles", "drowned"):
        n_ti = _value_noise2d(wx * 0.10, wz * 0.10, 5717)
        if 94 <= h <= 99 and n_ti > 0.66:
            return (MAT_COLOR, 0x303CF0FF), (MAT_COLOR, 0x70D4C190)
        if h >= 102 and abs(detail) <= 0.34:
            return (MAT_GRASS, 0x0000000A), (MAT_DIRT, P2_DIRT_LIVE)
        if h >= 106:
            c = 0x7066B86C if n_ti > 0.05 else 0x70B5A57E
            return (MAT_COLOR, c), (MAT_STONE, P2_ZERO)
        if h <= 96 and n_ti < -0.58:
            return (MAT_COLOR, 0x7062E8D8), (MAT_COLOR, 0x70D4C190)
        c = 0x70EFE0A8 if n_ti > -0.10 else 0x70DEC996
        return (MAT_COLOR, c), (MAT_COLOR, 0x70C4AE7A)

    if biome == "hub_outer":
        n_hub = _value_noise2d(wx * 0.11, wz * 0.11, 5611)
        if abs(detail) > 0.48:
            return (MAT_GRASS_STONE, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
        if n_hub > 0.64:
            return (MAT_MOSS_PATH, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
        p2_hub = P2_GRASS_WARM if (temp > 0.12 and n_hub > 0.0) else P2_GRASS_DIRT
        return (MAT_GRASS, p2_hub), (MAT_DIRT, P2_DIRT_LIVE)

    # Default: highlands
    n_hl = _value_noise2d(wx * 0.09, wz * 0.09, 5171)
    if h >= 113:
        c = 0x70EEF8FF if n_hl > -0.1 else 0x70DCEBF7
        return (MAT_COLOR, c), (MAT_STONE, P2_ZERO)
    if h >= 106 and abs(detail) > 0.34:
        p2s = P2_STONE_DEEP if n_hl > 0.0 else P2_ZERO
        return (MAT_STONE, p2s), (MAT_STONE, P2_STONE_DEEP)
    if temp > 0.25 and humid < -0.10:
        c = 0x70E6C97A if n_hl > 0.0 else 0x70D8B25C
        return (MAT_COLOR, c), (MAT_COLOR, 0x70C99E48)
    if temp < -0.22 and h >= 99:
        c = 0x7062C4B8 if humid >= 0.0 else 0x708B7CE8
        return (MAT_COLOR, c), (MAT_STONE, P2_ZERO)

    # Smooth organic Peaceful Hills grass + natural pebble/moss patches
    if detail > 0.42 or n_hl > 0.62:
        return (MAT_GRASS_STONE, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
    if n_hl < -0.60:
        return (MAT_MOSS_PATH, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
    if humid > 0.18:
        p2g = P2_GRASS_SHADE if n_hl < -0.1 else P2_GRASS_WARM
        return (MAT_GRASS, p2g), (MAT_DIRT, P2_DIRT_LIVE)
    if n_hl > 0.22:
        return (MAT_GRASS, P2_ZERO), (MAT_DIRT, P2_DIRT_LIVE)
    return (MAT_GRASS, P2_GRASS_DIRT), (MAT_DIRT, P2_DIRT_LIVE)


class ProceduralTerrainGenerator:
    """Fast deterministic procedural Trove v2 terrain + caves + lighting + multi-floor dungeon generator."""

    def __init__(self, world_seed: int = 20261113,
                 spawn_x: float = DEFAULT_SPAWN_X,
                 spawn_z: float = DEFAULT_SPAWN_Z,
                 biome: str = "highlands",
                 world_type: str | None = None):
        self.seed = int(world_seed) & 0x7FFFFFFF
        self.spawn_x = float(spawn_x)
        self.spawn_z = float(spawn_z)
        self.biome = str(biome or "highlands")
        self.world_type = str(world_type or WORLD_ARCHETYPE_BY_BIOME.get(self.biome, "prime_continent"))
        self._corpus = _get_terrain_corpus()
        self._structs = _get_world_structures()
        self._patch_atlas = _get_captured_terrain_patches()
        self._dungeon_cell_cache: dict[tuple[int, int], dict | None] = {}
        self._biome_cell_cache: dict[tuple[int, int], tuple[float, float, str]] = {}
        self._hex_biome_cache: dict[tuple[int, int], str] = {}
        self._cornerstone_cell_cache: dict[tuple[int, int], tuple[int, int, int] | None] = {}
        self._chunk_col_cache: OrderedDict[tuple[int, int], tuple] = OrderedDict()
        self._col_cache_lock = threading.Lock()
        self._spawn_hex = self.axial_hex_at(self.spawn_x, self.spawn_z)

    @staticmethod
    def axial_hex_at(wx: float, wz: float) -> tuple[int, int]:
        """Exact pointy-top axial hex (q, r) matching Client461 WorldConfig/worldmap_hex_axial (width=200)."""
        fq = (float(wx) - float(wz) / HEX_SQRT3) / HEX_WIDTH
        fr = float(wz) / (HEX_WIDTH * HEX_SQRT3 * 0.5)
        fs = -fq - fr
        q, r, s = round(fq), round(fr), round(fs)
        dq, dr, ds = abs(q - fq), abs(r - fr), abs(s - fs)
        if dq > dr and dq > ds:
            q = -r - s
        elif dr > ds:
            r = -q - s
        return int(q), int(r)

    @staticmethod
    def hex_center_xz(q: int, r: int) -> tuple[float, float]:
        """Exact world (x, z) center of pointy-top axial hex (q, r)."""
        hz = float(r) * (HEX_WIDTH * HEX_SQRT3 * 0.5)
        hx = float(q) * HEX_WIDTH + float(r) * (HEX_WIDTH * 0.5)
        return hx, hz

    @staticmethod
    def hex_ring_dist(dq: int, dr: int) -> int:
        return max(abs(dq), abs(dr), abs(dq + dr))

    def hex_biome_at(self, q: int, r: int) -> str:
        """Deterministic per-hex biome assignment matching 0x019F2382 WorldConfig regions."""
        key = (int(q), int(r))
        cached = self._hex_biome_cache.get(key)
        if cached is not None:
            return cached
        wt = self.world_type
        sq, sr = getattr(self, "_spawn_hex", self.axial_hex_at(self.spawn_x, self.spawn_z))
        ring = self.hex_ring_dist(q - sq, r - sr)
        b = self.biome
        if wt in ("hub_outer", "club_sanctuary", "shadow_arena", "geode_caverns"):
            res = b
        elif wt == "volcanic_islands":
            res = "dragonfire" if ring <= 8 else "lava_sea"
        elif wt == "floating_skylands":
            res = "spires" if ring <= 8 else "sky_void"
        elif wt == "drowned_archipelago":
            if ring <= 0:
                res = b
            elif ring > 8:
                res = "drowned"
            else:
                hv = ((q * 73856093) ^ (r * 19349663) ^ (self.seed * 49979687)) & 0x7FFFFFFF
                res = "treasure_isles" if (hv % 100) < 45 else "drowned"
        else:
            wname_l = str(getattr(self, "world_name", "") or "").lower()
            is_prime_multi = (
                b == "highlands"
                and (
                    self.seed == 37021
                    or "adv_live" in wname_l
                    or "主世界" in wname_l
                    or "实测主冒险" in wname_l
                    or "prime" in wname_l
                )
            )
            if ring <= 1:
                res = b
            elif is_prime_multi and ring == 8:
                res = "treasure_isles"
            elif is_prime_multi and ring >= 9:
                res = "drowned"
            else:
                comp = WORLD_BIOME_COMPOSITIONS.get(b)
                if b == "highlands" and not is_prime_multi:
                    comp = (("highlands", 100),)
                if not comp:
                    res = b
                else:
                    hv = ((q * 73856093) ^ (r * 19349663) ^ (self.seed * 49979687)) & 0x7FFFFFFF
                    total_w = sum(w for _, w in comp)
                    pick = (hv >> 8) % total_w
                    acc = 0
                    res = comp[0][0]
                    for b_name, w in comp:
                        acc += w
                        if pick < acc:
                            res = b_name
                            break
        self._hex_biome_cache[key] = res
        return res

    def get_world_hex_biome_map(self, max_ring: int = 8) -> list[tuple[int, int, str]]:
        """Enumerate all axial (q, r, biome) cells around spawn within hex_ring_dist <= max_ring."""
        sq, sr = getattr(self, "_spawn_hex", self.axial_hex_at(self.spawn_x, self.spawn_z))
        mr = max(0, int(max_ring))
        cells: list[tuple[int, int, str]] = []
        for dq in range(-mr, mr + 1):
            r_lo = max(-mr, -dq - mr)
            r_hi = min(mr, -dq + mr)
            for dr in range(r_lo, r_hi + 1):
                q, r = sq + dq, sr + dr
                cells.append((q, r, self.hex_biome_at(q, r)))
        return cells

    def _biome_site_for_cell(self, bx: int, bz: int) -> tuple[float, float, str]:
        """Legacy helper mapped onto axial hex center & biome for API compatibility."""
        key = (int(bx), int(bz))
        cached = self._biome_cell_cache.get(key)
        if cached is not None:
            return cached
        hx, hz = self.hex_center_xz(bx, bz)
        res = (hx, hz, self.hex_biome_at(bx, bz))
        self._biome_cell_cache[key] = res
        return res

    def biome_blend_at(self, wx: int, wz: int, warp_x: float | None = None, warp_z: float | None = None) -> tuple[str, str, float]:
        """Return (primary_biome, secondary_biome, blend_weight) aligned 1:1 with the axial hex grid."""
        b = self.biome
        if self.world_type in ("hub_outer", "club_sanctuary", "shadow_arena", "geode_caverns"):
            return b, b, 0.0
        dist_sp = math.hypot(wx - self.spawn_x, wz - self.spawn_z)
        if dist_sp <= 120.0:
            return b, b, 0.0
        if warp_x is None:
            warp_x = _value_noise2d(wx * 0.0042, wz * 0.0042, self.seed + 7103) * 14.0
        if warp_z is None:
            warp_z = _value_noise2d(wx * 0.0042, wz * 0.0042, self.seed + 7207) * 14.0
        wx_w = wx + warp_x
        wz_w = wz + warp_z
        q1, r1 = self.axial_hex_at(wx_w, wz_w)
        b1 = self.hex_biome_at(q1, r1)
        if dist_sp < 168.0 and b1 != b:
            t_sp = (dist_sp - 120.0) / 48.0
            s_sp = t_sp * t_sp * (3.0 - 2.0 * t_sp)
            return (b, b1, s_sp) if s_sp <= 0.5 else (b1, b, 1.0 - s_sp)
        cx1, cz1 = self.hex_center_xz(q1, r1)
        d1 = math.hypot(wx_w - cx1, wz_w - cz1)
        best_gap = 999.0
        b2 = b1
        for dq, dr in ((1, 0), (-1, 0), (0, 1), (0, -1), (1, -1), (-1, 1)):
            nq, nr = q1 + dq, r1 + dr
            nb = self.hex_biome_at(nq, nr)
            if nb == b1:
                continue
            cx2, cz2 = self.hex_center_xz(nq, nr)
            d2 = math.hypot(wx_w - cx2, wz_w - cz2)
            gap = d2 - d1
            if gap < best_gap:
                best_gap = gap
                b2 = nb
        if b1 == b2 or best_gap >= 24.0:
            return b1, b1, 0.0
        w2 = 0.5 * (1.0 - max(0.0, best_gap) / 24.0)
        return b1, b2, w2

    def effective_biome_at(self, wx: int, wz: int) -> str:
        """Return effective sub-biome at (wx, wz) for multi-biome Adventure exploration."""
        return self.biome_blend_at(wx, wz)[0]

    def _sample_captured_patch_dh(self, family: str, wx: int, wz: int) -> float | None:
        """Sample C1-continuous official terrain heightfield relief by smoothly quilting 64x64 captured patches."""
        atlas = getattr(self, "_patch_atlas", None)
        if not atlas:
            return None
        patches = atlas.get(family) or atlas.get("rolling")
        if not patches:
            return None
        n_p = len(patches)
        cell = 64
        gx = int(math.floor(wx / float(cell)))
        gz = int(math.floor(wz / float(cell)))
        fx = (wx - gx * cell) / float(cell)
        fz = (wz - gz * cell) / float(cell)
        sx = fx * fx * (3.0 - 2.0 * fx)
        sz = fz * fz * (3.0 - 2.0 * fz)
        seed = self.seed
        fam_salt = (sum(ord(c) for c in family) * 131) & 0x7FFFFFFF

        def _corner(ix: int, iz: int) -> float:
            hv = ((ix * 73856093) ^ (iz * 19349663) ^ ((seed + fam_salt) * 83492791)) & 0x7FFFFFFF
            grid = patches[hv % n_p]
            rot = (hv >> 12) & 7
            # Map [-64..+64] continuously into [0..1] centered on vertex (ix, iz) — zero modulo wrap!
            u_n = 0.5 + (wx - ix * cell) / 128.0
            v_n = 0.5 + (wz - iz * cell) / 128.0
            return _sample_patch32_sym(grid, max(0.0, min(1.0, u_n)), max(0.0, min(1.0, v_n)), rot)

        v00 = _corner(gx, gz)
        v10 = _corner(gx + 1, gz)
        v01 = _corner(gx, gz + 1)
        v11 = _corner(gx + 1, gz + 1)
        vx0 = v00 + (v10 - v00) * sx
        vx1 = v01 + (v11 - v01) * sx
        return vx0 + (vx1 - vx0) * sz

    def _sample_island_mask(self, kind: str, wx: float, wz: float) -> float:
        """Continuous multi-hex island mask (ZERO cliffs along hex Voronoi edges)."""
        q0, r0 = self.axial_hex_at(wx, wz)
        sq, sr = self._spawn_hex
        seed = self.seed
        best = 0.0
        for dq, dr in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1), (1, -1), (-1, 1)):
            nq, nr = q0 + dq, r0 + dr
            ring = self.hex_ring_dist(nq - sq, nr - sr)
            if ring > 8:
                continue
            if kind == "drowned" and self.hex_biome_at(nq, nr) != "treasure_isles":
                continue
            hx, hz = self.hex_center_xz(nq, nr)
            d_c = math.hypot(wx - hx, wz - hz)
            if kind == "volcanic":
                hv = ((nq * 73856093) ^ (nr * 19349663) ^ (seed * 991)) & 0x7FFFFFFF
                isl_r = 76.0 + (hv % 22)
                inner = isl_r * 0.62
                outer = isl_r * 1.06
            else:
                inner = 38.0
                outer = 74.0
            if d_c <= inner:
                return 1.0
            if d_c < outer:
                t = (d_c - inner) / (outer - inner)
                m = 1.0 - t * t * (3.0 - 2.0 * t)
                if m > best:
                    best = m
        return best

    def _biome_height_for(
        self, b: str, wx: int, wz: int,
        macro: float, base: float, detail: float, ridge: float, humid: float,
    ) -> float:
        """Evaluate height formula blending official captured terrain patches + authentic Trove stepped plateaus."""
        if b in ("dragonfire", "cursedvale", "shadow", "spires"):
            fam = "volcanic"
        elif b in ("desert", "candoria", "neoncity", "geode"):
            fam = "mesa"
        elif b in ("treasure_isles", "drowned"):
            fam = "coastal"
        else:
            fam = "rolling"
        cap_dh = self._sample_captured_patch_dh(fam, wx, wz)

        if b == "shadow":
            if cap_dh is not None:
                h = 98.0 + macro * 6.0 + cap_dh * 0.95
                return _terrace_height(h, step=3.0, sharpness=0.62)
            h = 91.0 + macro * 10.0 + base * 16.0 + detail * 2.8
            if ridge > 0.56:
                h += (ridge - 0.56) * 58.0
            return h
        if b == "neoncity":
            if cap_dh is not None:
                h = 97.0 + cap_dh * 0.75 + macro * 4.0
                return max(88.0, _terrace_height(h, step=3.0, sharpness=0.68))
            qbase = _fbm2d((wx >> 4) * 0.22, (wz >> 4) * 0.22, self.seed + 193, octaves=2)
            h = 97.0 + math.floor(qbase * 3.0) * 3.0
            if base < -0.34:
                h = 91.0
            return _terrace_height(h, step=3.0, sharpness=0.68)
        if b == "spires":
            if cap_dh is not None:
                return _terrace_height(96.0 + macro * 6.0 + cap_dh * 0.85, step=3.0, sharpness=0.65)
            h = 96.0 + macro * 9.0 + base * 11.0 + detail * 2.0
            if ridge > 0.52:
                h = 96.0 + round((ridge - 0.52) * 28.0) * 3.0
            return h
        if b == "dragonfire":
            if cap_dh is not None:
                # Official volcanic mesas + smooth calderas without sheer vertical cliff shear
                h = 101.0 + macro * 6.5 + cap_dh * 0.92
                if ridge > 0.62:
                    h += min(16.0, (ridge - 0.62) * 36.0)
                return _terrace_height(h, step=3.0, sharpness=0.60)
            h = 99.0 + macro * 11.0 + base * 13.0 + detail * 2.5
            if ridge > 0.54:
                h += (ridge - 0.54) * 42.0
            return _terrace_height(h, step=3.0, sharpness=0.55)
        if b == "desert":
            dune = math.sin(wx * 0.085 + wz * 0.038) * 2.2
            if cap_dh is not None:
                h = 97.0 + macro * 5.0 + cap_dh * 0.85 + dune * 0.6
                return _terrace_height(h, step=3.0, sharpness=0.64)
            h = 96.0 + macro * 8.0 + base * 10.0 + dune
            if ridge > 0.58:
                t_mesa = min(1.0, (ridge - 0.58) / 0.14)
                sm_m = t_mesa * t_mesa * (3.0 - 2.0 * t_mesa)
                h += 14.0 * sm_m + math.floor(max(0.0, ridge - 0.72) * 30.0)
            if base < -0.32 and humid > 0.06:
                h = 85.0
            return h
        if b == "tundra":
            if cap_dh is not None:
                return _terrace_height(98.0 + macro * 5.5 + cap_dh * 0.90, step=3.0, sharpness=0.64)
            h = 96.0 + macro * 8.0 + math.floor((base * 12.0) / 4.0) * 4.0 + detail * 1.4
            if ridge > 0.55:
                h += (ridge - 0.55) * 62.0
            elif base < -0.28:
                h = 89.0
            return h
        if b == "jurassic":
            if cap_dh is not None:
                return _terrace_height(95.0 + macro * 5.0 + cap_dh * 0.82, step=3.0, sharpness=0.60)
            h = 93.0 + macro * 7.0 + base * 8.0 + detail * 2.0
            if ridge > 0.60:
                t_k = min(1.0, (ridge - 0.60) / 0.12)
                h += 18.0 * (t_k * t_k * (3.0 - 2.0 * t_k)) + math.floor(max(0.0, ridge - 0.72) * 36.0)
            elif base < -0.24:
                h = 87.5
            return h
        if b in ("treasure_isles", "drowned"):
            if cap_dh is not None:
                return _terrace_height(95.0 + macro * 4.5 + cap_dh * 0.72, step=2.0, sharpness=0.58)
            h = 93.0 + macro * 6.0 + base * 9.0 + detail * 1.6
            if base < -0.18:
                h = 80.0 + base * 12.0
            return h
        if b == "candoria":
            if cap_dh is not None:
                return _terrace_height(97.0 + macro * 5.0 + cap_dh * 0.85, step=3.0, sharpness=0.68)
            h = 97.0 + macro * 8.0 + math.floor((base * 16.0) / 4.0) * 4.0 + detail * 1.3
            if base < -0.28:
                h = 86.0
            return h
        if b == "cursedvale":
            if cap_dh is not None:
                return _terrace_height(97.0 + macro * 5.5 + cap_dh * 0.90, step=3.0, sharpness=0.62)
            h = 96.0 + macro * 10.0 + base * 15.0 + detail * 3.0
            if ridge > 0.50:
                h += (ridge - 0.50) * 64.0
            if base < -0.24:
                h = 86.0
            return h
        if cap_dh is not None:
            h = 97.0 + macro * 6.0 + cap_dh * 0.95
            if ridge > 0.64:
                h += (ridge - 0.64) * 28.0
            return _terrace_height(h, step=3.0, sharpness=0.62)
        h = 97.0 + macro * 12.0 + base * 15.0 + detail * 3.2
        if ridge > 0.56:
            extra_r = (ridge - 0.56) * 52.0
            h += math.floor(extra_r * 0.5) * 2.0 + (extra_r % 2.0) * 0.35
        if base < -0.22 and humid > 0.0:
            h -= (-0.22 - base) * 22.0
        return h

    def _skyland_hex_center(self, q: int, r: int) -> tuple[float, float]:
        """Return deterministic island center (ox, oz) for axial hex (q, r)."""
        sq, sr = self._spawn_hex
        if q == sq and r == sr:
            return self.spawn_x, self.spawn_z
        hx, hz = self.hex_center_xz(q, r)
        hv = ((q * 73856093) ^ (r * 19349663) ^ (self.seed * 83492791)) & 0x7FFFFFFF
        return hx + ((hv % 33) - 16), hz + (((hv >> 6) % 33) - 16)

    def _chunk_skyland_elements(self, cx: int, cz: int):
        """Precompute disk/bridge primitives covering chunk [cx..cx+15] x [cz..cz+15] with symmetric hex ring<=2."""
        disks: list[tuple[float, float, float]] = []
        bridges: list[tuple[float, float, float, float, float]] = []
        q_c, r_c = self.axial_hex_at(cx + 8, cz + 8)
        sq, sr = self._spawn_hex
        seed = self.seed
        for dq in range(-2, 3):
            for dr in range(max(-2, -dq - 2), min(2, -dq + 2) + 1):
                q, r = q_c + dq, r_c + dr
                if self.hex_ring_dist(q - sq, r - sr) > 8:
                    continue
                ox, oz = self._skyland_hex_center(q, r)
                hv = ((q * 73856093) ^ (r * 19349663) ^ (seed * 83492791)) & 0x7FFFFFFF
                if q == sq and r == sr:
                    disks.append((ox, oz, 68.0))
                else:
                    rm = float(56 + ((hv >> 12) % 15))
                    disks.append((ox, oz, rm))
                    # 1-2 overlapping satellite islets matching official CursedSkylands coverage
                    ang1 = ((hv >> 17) % 628) * 0.01
                    disks.append((ox + math.cos(ang1) * 72.0, oz + math.sin(ang1) * 72.0, float(25 + ((hv >> 20) % 9))))
                    if (hv >> 24) & 1:
                        ang2 = ang1 + 2.35
                        disks.append((ox + math.cos(ang2) * 70.0, oz + math.sin(ang2) * 70.0, float(23 + ((hv >> 25) % 9))))
                for edq, edr in ((1, 0), (0, 1), (1, -1)):
                    nq, nr = q + edq, r + edr
                    if self.hex_ring_dist(nq - sq, nr - sr) > 8:
                        continue
                    hv_e = (((q + nq) * 19349663) ^ ((r + nr) * 73856093) ^ (seed * 2971)) & 0x7FFFFFFF
                    if (hv_e % 5) < 4 or (q == sq and r == sr) or (nq == sq and nr == sr):
                        nx, nz = self._skyland_hex_center(nq, nr)
                        bridges.append((ox, oz, nx - ox, nz - oz, (nx - ox) ** 2 + (nz - oz) ** 2))
        return disks, bridges

    def _compute_raw_chunk_columns(self, cx: int, cz: int) -> tuple:
        """Compute (y_bot_arr, h_arr, temp_arr, humid_arr, eff_b_arr, min_h, max_h, min_y_bot, det_arr) via 5x5 coarse noise lattice."""
        seed = self.seed
        wt = self.world_type
        b_self = self.biome
        s_t = seed + 11
        s_h = seed + 79
        s_m = seed + 53
        s_b = seed + 137
        s_r = seed + 419
        s_d = seed + 599
        s_wx = seed + 7103
        s_wz = seed + 7207
        s_rim = seed + 901
        s_stal = seed + 937

        # Early sky void check BEFORE evaluating 256 columns
        sky_disks_all = ()
        sky_bridges_all = ()
        sky_disks: list[tuple[float, float, float]] = []
        sky_bridges: list[tuple[float, float, float, float, float]] = []
        if wt == "floating_skylands":
            sky_disks_all, sky_bridges_all = self._chunk_skyland_elements(cx, cz)
            x0, x1 = float(cx), float(cx + 15)
            z0, z1 = float(cz), float(cz + 15)
            for ox_d, oz_d, rad_d in sky_disks_all:
                mr = rad_d * 1.18
                nx = x0 if x0 > ox_d else (x1 if x1 < ox_d else ox_d)
                nz = z0 if z0 > oz_d else (z1 if z1 < oz_d else oz_d)
                if (nx - ox_d) ** 2 + (nz - oz_d) ** 2 <= mr * mr:
                    sky_disks.append((ox_d, oz_d, rad_d))
            for br in sky_bridges_all:
                bx_a, bz_a, bvx, bvz, blen2 = br
                # quick AABB check expanded by 7.5m for widened 6m sky-bridges
                bxmin = min(bx_a, bx_a + bvx) - 7.5
                bxmax = max(bx_a, bx_a + bvx) + 7.5
                bzmin = min(bz_a, bz_a + bvz) - 7.5
                bzmax = max(bz_a, bz_a + bvz) + 7.5
                if x1 >= bxmin and x0 <= bxmax and z1 >= bzmin and z0 <= bzmax:
                    sky_bridges.append(br)
            if not sky_disks and not sky_bridges:
                void_z = [0] * 256
                void_h = [-1] * 256
                void_f = [0.0] * 256
                void_b = ["spires"] * 256
                return (void_z, void_h, void_f, void_f, void_b, -1, -1, 0, void_f)

        # 5x5 grid at step=4 -> indices 0..24
        g_t = [0.0] * 25
        g_hu = [0.0] * 25
        g_ma = [0.0] * 25
        g_ba = [0.0] * 25
        g_ri = [0.0] * 25
        g_det = [0.0] * 25
        g_wx = [0.0] * 25
        g_wz = [0.0] * 25
        g_rim = [1.0] * 25
        g_stal = [0.0] * 25
        need_warp = wt in ("prime_continent", "drowned_archipelago")
        is_sky_wt = (wt == "floating_skylands")
        for gz_i in range(5):
            wz = cz + gz_i * 4
            row5 = gz_i * 5
            for gx_i in range(5):
                wx = cx + gx_i * 4
                i5 = row5 + gx_i
                g_t[i5] = _value_noise2d(wx * 0.0045, wz * 0.0045, s_t)
                g_hu[i5] = _value_noise2d(wx * 0.0045, wz * 0.0045, s_h)
                g_ma[i5] = _value_noise2d(wx * 0.0038, wz * 0.0038, s_m)
                g_ba[i5] = _fbm2d(wx * 0.011, wz * 0.011, s_b, octaves=2)
                g_ri[i5] = 1.0 - abs(_value_noise2d(wx * 0.007, wz * 0.007, s_r))
                g_det[i5] = _value_noise2d(wx * 0.048, wz * 0.048, s_d)
                if need_warp:
                    g_wx[i5] = _value_noise2d(wx * 0.0042, wz * 0.0042, s_wx) * 14.0
                    g_wz[i5] = _value_noise2d(wx * 0.0042, wz * 0.0042, s_wz) * 14.0
                if is_sky_wt:
                    g_rim[i5] = 1.0 + 0.14 * _value_noise2d(wx * 0.045, wz * 0.045, s_rim)
                    g_stal[i5] = abs(_value_noise2d(wx * 0.085, wz * 0.085, s_stal))

        sq, sr = self._spawn_hex

        # Check padded chunk corners (accounting for +-14m domain warp) to avoid skipping boundary blends
        single_prime_b: str | None = None
        if wt == "prime_continent":
            c_blends = (
                self.biome_blend_at(cx - 16, cz - 16),
                self.biome_blend_at(cx + 31, cz - 16),
                self.biome_blend_at(cx - 16, cz + 31),
                self.biome_blend_at(cx + 31, cz + 31),
            )
            b_c0 = c_blends[0][0]
            if all(cb == (b_c0, b_c0, 0.0) for cb in c_blends):
                single_prime_b = b_c0

        drowned_chunk_b: str | None = None
        drowned_hx = 0.0
        drowned_hz = 0.0
        drowned_pure_ocean = False
        if wt == "drowned_archipelago":
            chx_pts = []
            all_far_sp = True
            for px_c, pz_c in ((cx, cz), (cx + 15, cz), (cx, cz + 15), (cx + 15, cz + 15)):
                if (px_c - self.spawn_x) ** 2 + (pz_c - self.spawn_z) ** 2 <= 48.0 * 48.0:
                    all_far_sp = False
                wx_c = px_c + _value_noise2d(px_c * 0.0042, pz_c * 0.0042, s_wx) * 14.0
                wz_c = pz_c + _value_noise2d(px_c * 0.0042, pz_c * 0.0042, s_wz) * 14.0
                qh, rh = self.axial_hex_at(wx_c, wz_c)
                chx_pts.append((qh, rh, self.hex_biome_at(qh, rh)))
            # Only pure ocean if corners AND all neighboring hexes (74m island reach) are drowned
            if all_far_sp and all(
                self.hex_biome_at(qh + dq, rh + dr) == "drowned"
                for (qh, rh, _) in chx_pts
                for dq in (-1, 0, 1)
                for dr in (-1, 0, 1)
                if abs(dq + dr) <= 1
            ):
                drowned_pure_ocean = True
                drowned_chunk_b = "drowned"
            elif all(pt[:2] == chx_pts[0][:2] for pt in chx_pts):
                drowned_chunk_b = chx_pts[0][2]
                drowned_hx, drowned_hz = self.hex_center_xz(chx_pts[0][0], chx_pts[0][1])

        volc_single_hex: tuple[int, int, float, float, int, float] | None = None
        if wt == "volcanic_islands":
            v_corners = [self.axial_hex_at(px_c, pz_c) for px_c, pz_c in ((cx, cz), (cx + 15, cz), (cx, cz + 15), (cx + 15, cz + 15))]
            if all(vc == v_corners[0] for vc in v_corners):
                qv0, rv0 = v_corners[0]
                hxv0, hzv0 = self.hex_center_xz(qv0, rv0)
                rng_v0 = self.hex_ring_dist(qv0 - sq, rv0 - sr)
                hvv0 = ((qv0 * 73856093) ^ (rv0 * 19349663) ^ (seed * 991)) & 0x7FFFFFFF
                volc_single_hex = (qv0, rv0, hxv0, hzv0, rng_v0, 66.0 + (hvv0 % 22))

        y_bot_arr = [0] * 256
        h_arr = [0] * 256
        temp_arr = [0.0] * 256
        humid_arr = [0.0] * 256
        eff_b_arr = [b_self] * 256
        det_arr = [0.0] * 256
        min_h = 255
        max_h = -1
        min_y_bot = 255

        sp_x = self.spawn_x
        sp_z = self.spawn_z

        for lz in range(16):
            wz = cz + lz
            gz_i = lz >> 2
            fz = (lz & 3) * 0.25
            oz1 = 1.0 - fz
            r0 = gz_i * 5
            r1 = r0 + 5
            dz = wz - sp_z
            dz2 = dz * dz
            row16 = lz << 4
            for lx in range(16):
                wx = cx + lx
                gx_i = lx >> 2
                fx = (lx & 3) * 0.25
                ox1 = 1.0 - fx
                w00 = ox1 * oz1
                w10 = fx * oz1
                w01 = ox1 * fz
                w11 = fx * fz
                i00 = r0 + gx_i
                i10 = i00 + 1
                i01 = r1 + gx_i
                i11 = i01 + 1

                temp = g_t[i00] * w00 + g_t[i10] * w10 + g_t[i01] * w01 + g_t[i11] * w11
                humid = g_hu[i00] * w00 + g_hu[i10] * w10 + g_hu[i01] * w01 + g_hu[i11] * w11
                macro = g_ma[i00] * w00 + g_ma[i10] * w10 + g_ma[i01] * w01 + g_ma[i11] * w11
                base = g_ba[i00] * w00 + g_ba[i10] * w10 + g_ba[i01] * w01 + g_ba[i11] * w11
                ridge = g_ri[i00] * w00 + g_ri[i10] * w10 + g_ri[i01] * w01 + g_ri[i11] * w11
                detail = g_det[i00] * w00 + g_det[i10] * w10 + g_det[i01] * w01 + g_det[i11] * w11

                dx = wx - sp_x
                dist2 = dx * dx + dz2
                idx2 = row16 + lx
                temp_arr[idx2] = temp
                humid_arr[idx2] = humid
                det_arr[idx2] = detail

                if wt == "hub_outer":
                    yi = max(65, min(72, 68 + int(round(detail * 1.2))))
                    h_arr[idx2] = yi
                    eff_b_arr[idx2] = "hub_outer"
                elif wt == "club_sanctuary":
                    dist = math.sqrt(dist2)
                    if dist <= 34.0:
                        h = 97.0
                    elif dist <= 58.0:
                        h = 97.0 - max(0.0, (dist - 36.0) / 22.0) * 9.0 + detail * 1.5
                    else:
                        h = 88.0 + macro * 10.0 + base * 14.0 + detail * 2.2
                    h_arr[idx2] = max(6, min(230, int(round(h))))
                    eff_b_arr[idx2] = "club"
                elif wt == "shadow_arena":
                    dist = math.sqrt(dist2)
                    if dist <= 28.0:
                        h = 97.0
                    elif dist <= 38.0 and (abs(dx) < 6.0 or abs(dz) < 6.0):
                        h = 97.0
                    else:
                        h = self._biome_height_for("shadow", wx, wz, macro, base, detail, ridge, humid)
                    if dist2 < 48.0 * 48.0:
                        if dist <= 22.5:
                            h, temp, humid = 97.0, 0.0, 0.0
                        else:
                            t = max(0.0, min(1.0, (dist - 22.5) / 25.5))
                            sm_t = t * t * (3.0 - 2.0 * t)
                            h = (97.0 + detail * 0.35) * (1.0 - sm_t) + h * sm_t
                            temp_arr[idx2] = temp * sm_t
                            humid_arr[idx2] = humid * sm_t
                    h_arr[idx2] = max(6, min(230, int(round(h))))
                    eff_b_arr[idx2] = "shadow"
                elif wt == "floating_skylands":
                    s_max = 0.0
                    on_bridge = False
                    rim_mod = g_rim[i00] * w00 + g_rim[i10] * w10 + g_rim[i01] * w01 + g_rim[i11] * w11
                    for ox_d, oz_d, rad_d in sky_disks:
                        r_eff = rad_d * (1.0 if (ox_d == sp_x and oz_d == sp_z and dist2 <= 576.0) else rim_mod)
                        dx_d = wx - ox_d
                        dz_d = wz - oz_d
                        d2_d = dx_d * dx_d + dz_d * dz_d
                        if d2_d < r_eff * r_eff:
                            s_cand = 1.0 - (math.sqrt(d2_d) / r_eff) ** 2.1
                            if s_cand > s_max:
                                s_max = s_cand
                    if s_max <= 0.15 and sky_bridges:
                        for bx_a, bz_a, bvx, bvz, blen2 in sky_bridges:
                            if blen2 <= 1.0:
                                continue
                            pt = ((wx - bx_a) * bvx + (wz - bz_a) * bvz) / blen2
                            if 0.0 <= pt <= 1.0:
                                d_p = math.hypot(wx - (bx_a + pt * bvx), wz - (bz_a + pt * bvz))
                                if d_p <= 6.0:
                                    on_bridge = True
                                    s_b = 0.28 * (1.0 - (d_p / 6.2) ** 2)
                                    if s_b > s_max:
                                        s_max = s_b
                    if s_max <= 0.0:
                        h_arr[idx2] = -1
                        eff_b_arr[idx2] = "spires"
                        if -1 < min_h:
                            min_h = -1
                        if 0 < min_y_bot:
                            min_y_bot = 0
                        continue
                    if dist2 <= 22.0 * 22.0:
                        yt = 97.0
                        temp_arr[idx2] = 0.0
                        humid_arr[idx2] = 0.0
                    elif on_bridge and s_max <= 0.25:
                        yt = 95.0 + round(detail * 0.6)
                    else:
                        yt = self._biome_height_for("spires", wx, wz, macro, base, detail, ridge, humid)
                        if s_max < 0.25:
                            yt = 93.0 + (yt - 93.0) * (s_max / 0.25)
                    yi_t = max(28, min(160, int(round(yt))))
                    if on_bridge and s_max <= 0.25:
                        yb = yi_t - 5
                    else:
                        stal = g_stal[i00] * w00 + g_stal[i10] * w10 + g_stal[i01] * w01 + g_stal[i11] * w11
                        yb = max(18, min(yi_t - 4, int(round(yi_t - 4 - (58.0 * (s_max ** 0.72) + 9.0 * stal)))))
                    y_bot_arr[idx2] = yb
                    h_arr[idx2] = yi_t
                    eff_b_arr[idx2] = "spires"
                    if yi_t < min_h: min_h = yi_t
                    if yi_t > max_h: max_h = yi_t
                    if yb < min_y_bot: min_y_bot = yb
                    continue
                elif wt == "volcanic_islands":
                    land_h = self._biome_height_for("dragonfire", wx, wz, macro, base, detail, ridge, humid)
                    isl_m = self._sample_island_mask("volcanic", float(wx), float(wz))
                    d_sp = math.sqrt(dist2)
                    if d_sp <= 42.0:
                        sp_m = 1.0
                    elif d_sp < 78.0:
                        u_sp = (d_sp - 42.0) / 36.0
                        sp_m = 1.0 - (u_sp * u_sp * (3.0 - 2.0 * u_sp))
                    else:
                        sp_m = 0.0
                    eff_m = isl_m if isl_m >= sp_m else sp_m
                    sea_h = 80.0 + detail * 1.5
                    dry_h = max(90.0, land_h)
                    world_h = sea_h * (1.0 - eff_m) + dry_h * eff_m
                    if d_sp <= 22.5:
                        h, temp_arr[idx2], humid_arr[idx2] = 97.0, 0.0, 0.0
                    elif d_sp < 48.0:
                        t = (d_sp - 22.5) / 25.5
                        sm_t = t * t * (3.0 - 2.0 * t)
                        h = (97.0 + detail * 0.35) * (1.0 - sm_t) + world_h * sm_t
                    else:
                        h = world_h
                    h_arr[idx2] = max(6, min(230, int(round(h))))
                    eff_b_arr[idx2] = "dragonfire"
                elif wt == "drowned_archipelago":
                    ocean_h = 71.0 + macro * 5.0 + base * 6.0 + detail * 1.8
                    d_sp = math.sqrt(dist2)
                    if drowned_pure_ocean:
                        outer_h = ocean_h
                        eff_b_col = "drowned"
                    else:
                        warpx = g_wx[i00] * w00 + g_wx[i10] * w10 + g_wx[i01] * w01 + g_wx[i11] * w11
                        warpz = g_wz[i00] * w00 + g_wz[i10] * w10 + g_wz[i01] * w01 + g_wz[i11] * w11
                        isl_m = self._sample_island_mask("drowned", wx + warpx, wz + warpz)
                        if d_sp <= 52.0:
                            isl_m = 0.0
                        elif d_sp < 84.0:
                            u_d = (d_sp - 52.0) / 32.0
                            isl_m *= (u_d * u_d * (3.0 - 2.0 * u_d))
                        if isl_m > 0.0:
                            isl_h = self._biome_height_for("treasure_isles", wx, wz, macro, base, detail, ridge, humid)
                            outer_h = ocean_h * (1.0 - isl_m) + max(95.0, isl_h) * isl_m
                            eff_b_col = "treasure_isles" if isl_m >= 0.35 else "drowned"
                        else:
                            outer_h = ocean_h
                            eff_b_col = "drowned"
                    if d_sp <= 22.5:
                        h = 97.0
                        temp_arr[idx2] = 0.0
                        humid_arr[idx2] = 0.0
                        eff_b_col = "treasure_isles"
                    elif d_sp < 64.0:
                        t_dr = (d_sp - 22.5) / 41.5
                        sm_dr = t_dr * t_dr * (3.0 - 2.0 * t_dr)
                        h = 97.0 * (1.0 - sm_dr) + outer_h * sm_dr
                        if sm_dr < 0.65:
                            eff_b_col = "treasure_isles"
                    else:
                        h = outer_h
                    h_arr[idx2] = max(6, min(230, int(round(h))))
                    eff_b_arr[idx2] = eff_b_col
                else:
                    if single_prime_b is not None:
                        b1, b2, w2 = single_prime_b, single_prime_b, 0.0
                    else:
                        warpx = g_wx[i00] * w00 + g_wx[i10] * w10 + g_wx[i01] * w01 + g_wx[i11] * w11
                        warpz = g_wz[i00] * w00 + g_wz[i10] * w10 + g_wz[i01] * w01 + g_wz[i11] * w11
                        b1, b2, w2 = self.biome_blend_at(wx, wz, warp_x=warpx, warp_z=warpz)
                    h = self._biome_height_for(b1, wx, wz, macro, base, detail, ridge, humid)
                    if w2 > 0.0 and b2 != b1:
                        h2 = self._biome_height_for(b2, wx, wz, macro, base, detail, ridge, humid)
                        h = h * (1.0 - w2) + h2 * w2
                        if b1 not in ("geode",) and w2 > 0.24 and dist2 > 140.0 * 140.0:
                            chan_t = min(1.0, (w2 - 0.24) / 0.26)
                            chan_s = chan_t * chan_t * (3.0 - 2.0 * chan_t)
                            h = h * (1.0 - chan_s) + float(SEA_LEVEL - 5) * chan_s
                    if dist2 < 48.0 * 48.0:
                        dist = math.sqrt(dist2)
                        if dist <= 22.5:
                            h = 97.0
                            temp_arr[idx2] = 0.0
                            humid_arr[idx2] = 0.0
                        else:
                            t = max(0.0, min(1.0, (dist - 22.5) / 25.5))
                            smooth_t = t * t * (3.0 - 2.0 * t)
                            target_spawn_y = 97.0 + (0.0 if b1 == "neoncity" else detail * 0.35)
                            h = target_spawn_y * (1.0 - smooth_t) + h * smooth_t
                            temp_arr[idx2] *= smooth_t
                            humid_arr[idx2] *= smooth_t
                    elif dist2 > (WORLD_BORDER_RADIUS - 260.0) ** 2:
                        dist = math.sqrt(dist2)
                        t_o = max(0.0, min(1.0, (dist - (WORLD_BORDER_RADIUS - 260.0)) / 260.0))
                        s_o = t_o * t_o * (3.0 - 2.0 * t_o)
                        h = h * (1.0 - s_o) + float(SEA_LEVEL - 8) * s_o
                    h_arr[idx2] = max(6, min(230, int(round(h))))
                    eff_b_arr[idx2] = b1

                yi_c = h_arr[idx2]
                if yi_c < min_h: min_h = yi_c
                if yi_c > max_h: max_h = yi_c
                if 0 < min_y_bot: min_y_bot = 0

        return (y_bot_arr, h_arr, temp_arr, humid_arr, eff_b_arr, min_h, max_h, min_y_bot, det_arr)

    def _raw_col_single(self, wx: int, wz: int) -> tuple[int, int, float, float, str]:
        """Compute ONE single column (y_bot, y_top, temp, humid, eff_b) without allocating a 256-col chunk."""
        seed = self.seed
        wt = self.world_type
        temp = _value_noise2d(wx * 0.0045, wz * 0.0045, seed + 11)
        humid = _value_noise2d(wx * 0.0045, wz * 0.0045, seed + 79)
        macro = _value_noise2d(wx * 0.0038, wz * 0.0038, seed + 53)
        base = _fbm2d(wx * 0.011, wz * 0.011, seed + 137, octaves=2)
        ridge = 1.0 - abs(_value_noise2d(wx * 0.007, wz * 0.007, seed + 419))
        detail = _value_noise2d(wx * 0.048, wz * 0.048, seed + 599)
        dx = wx - self.spawn_x
        dz = wz - self.spawn_z
        dist2 = dx * dx + dz * dz

        if wt == "hub_outer":
            return 0, max(65, min(72, 68 + int(round(detail * 1.2)))), temp, humid, "hub_outer"
        if wt == "club_sanctuary":
            dist = math.sqrt(dist2)
            h = 97.0 if dist <= 34.0 else (97.0 - max(0.0, (dist - 36.0) / 22.0) * 9.0 + detail * 1.5 if dist <= 58.0 else 88.0 + macro * 10.0 + base * 14.0 + detail * 2.2)
            return 0, max(6, min(230, int(round(h)))), temp, humid, "club"
        if wt == "shadow_arena":
            dist = math.sqrt(dist2)
            h = 97.0 if (dist <= 28.0 or (dist <= 38.0 and (abs(dx) < 6.0 or abs(dz) < 6.0))) else self._biome_height_for("shadow", wx, wz, macro, base, detail, ridge, humid)
            if dist2 < 48.0 * 48.0:
                if dist <= 22.5:
                    h, temp, humid = 97.0, 0.0, 0.0
                else:
                    sm_t = ((dist - 22.5) / 25.5)
                    sm_t = sm_t * sm_t * (3.0 - 2.0 * sm_t)
                    h = (97.0 + detail * 0.35) * (1.0 - sm_t) + h * sm_t
            return 0, max(6, min(230, int(round(h)))), temp, humid, "shadow"
        if wt == "floating_skylands":
            disks, bridges = self._chunk_skyland_elements((wx >> 4) << 4, (wz >> 4) << 4)
            s_max = 0.0
            on_b = False
            rim_mod = 1.0 + 0.14 * _value_noise2d(wx * 0.045, wz * 0.045, seed + 901)
            for ox_d, oz_d, rad_d in disks:
                r_eff = rad_d * (1.0 if (ox_d == self.spawn_x and oz_d == self.spawn_z and dist2 <= 576.0) else rim_mod)
                d2_d = (wx - ox_d) ** 2 + (wz - oz_d) ** 2
                if d2_d < r_eff * r_eff:
                    s_max = max(s_max, 1.0 - (math.sqrt(d2_d) / r_eff) ** 2.1)
            if s_max <= 0.15:
                for bx_a, bz_a, bvx, bvz, blen2 in bridges:
                    if blen2 <= 1.0: continue
                    pt = ((wx - bx_a) * bvx + (wz - bz_a) * bvz) / blen2
                    if 0.05 <= pt <= 0.95:
                        d_p = math.hypot(wx - (bx_a + pt * bvx), wz - (bz_a + pt * bvz))
                        if d_p <= 4.6:
                            on_b = True
                            s_max = max(s_max, 0.24 * (1.0 - (d_p / 4.8) ** 2))
            if s_max <= 0.0:
                return 0, -1, temp, humid, "spires"
            yt = 97.0 if dist2 <= 484.0 else (95.0 + round(detail * 0.6) if (on_b and s_max <= 0.25) else self._biome_height_for("spires", wx, wz, macro, base, detail, ridge, humid))
            if s_max < 0.25 and not (dist2 <= 484.0 or (on_b and s_max <= 0.25)):
                yt = 93.0 + (yt - 93.0) * (s_max / 0.25)
            yi_t = max(28, min(160, int(round(yt))))
            yb = yi_t - 5 if (on_b and s_max <= 0.25) else max(18, min(yi_t - 4, int(round(yi_t - 4 - (58.0 * (s_max ** 0.72) + 9.0 * abs(_value_noise2d(wx * 0.085, wz * 0.085, seed + 937)))))))
            return yb, yi_t, temp, humid, "spires"
        if wt == "volcanic_islands":
            land_h = self._biome_height_for("dragonfire", wx, wz, macro, base, detail, ridge, humid)
            isl_m = self._sample_island_mask("volcanic", float(wx), float(wz))
            d_sp = math.sqrt(dist2)
            if d_sp <= 42.0:
                sp_m = 1.0
            elif d_sp < 78.0:
                u_sp = (d_sp - 42.0) / 36.0
                sp_m = 1.0 - (u_sp * u_sp * (3.0 - 2.0 * u_sp))
            else:
                sp_m = 0.0
            eff_m = isl_m if isl_m >= sp_m else sp_m
            sea_h = 80.0 + detail * 1.5
            world_h = sea_h * (1.0 - eff_m) + max(90.0, land_h) * eff_m
            if d_sp <= 22.5:
                h = 97.0
            elif d_sp < 48.0:
                t_s = (d_sp - 22.5) / 25.5
                sm_t = t_s * t_s * (3.0 - 2.0 * t_s)
                h = (97.0 + detail * 0.35) * (1.0 - sm_t) + world_h * sm_t
            else:
                h = world_h
            return 0, max(6, min(230, int(round(h)))), temp, humid, "dragonfire"
        if wt == "drowned_archipelago":
            ocean_h = 71.0 + macro * 5.0 + base * 6.0 + detail * 1.8
            d_sp = math.sqrt(dist2)
            warpx = _value_noise2d(wx * 0.0042, wz * 0.0042, seed + 7103) * 14.0
            warpz = _value_noise2d(wx * 0.0042, wz * 0.0042, seed + 7207) * 14.0
            isl_m = self._sample_island_mask("drowned", wx + warpx, wz + warpz)
            if d_sp <= 52.0:
                isl_m = 0.0
            elif d_sp < 84.0:
                u_d = (d_sp - 52.0) / 32.0
                isl_m *= (u_d * u_d * (3.0 - 2.0 * u_d))
            if isl_m > 0.0:
                isl_h = self._biome_height_for("treasure_isles", wx, wz, macro, base, detail, ridge, humid)
                outer_h = ocean_h * (1.0 - isl_m) + max(95.0, isl_h) * isl_m
                eb_sp = "treasure_isles" if isl_m >= 0.35 else "drowned"
            else:
                outer_h = ocean_h
                eb_sp = "drowned"
            if d_sp <= 22.5:
                h = 97.0
                eb_sp = "treasure_isles"
            elif d_sp < 64.0:
                t_dr = (d_sp - 22.5) / 41.5
                sm_dr = t_dr * t_dr * (3.0 - 2.0 * t_dr)
                h = 97.0 * (1.0 - sm_dr) + outer_h * sm_dr
                if sm_dr < 0.65:
                    eb_sp = "treasure_isles"
            else:
                h = outer_h
            return 0, max(6, min(230, int(round(h)))), temp, humid, eb_sp

        b1, b2, w2 = self.biome_blend_at(wx, wz)
        h = self._biome_height_for(b1, wx, wz, macro, base, detail, ridge, humid)
        if w2 > 0.0 and b2 != b1:
            h = h * (1.0 - w2) + self._biome_height_for(b2, wx, wz, macro, base, detail, ridge, humid) * w2
            if b1 not in ("geode",) and w2 > 0.24 and dist2 > 140.0 * 140.0:
                chan_s = min(1.0, (w2 - 0.24) / 0.26)
                chan_s = chan_s * chan_s * (3.0 - 2.0 * chan_s)
                h = h * (1.0 - chan_s) + float(SEA_LEVEL - 5) * chan_s
        if dist2 < 48.0 * 48.0:
            dist = math.sqrt(dist2)
            if dist <= 22.5:
                h = 97.0
            else:
                sm_t = ((dist - 22.5) / 25.5)
                sm_t = sm_t * sm_t * (3.0 - 2.0 * sm_t)
                h = (97.0 + (0.0 if b1 == "neoncity" else detail * 0.35)) * (1.0 - sm_t) + h * sm_t
        elif dist2 > (WORLD_BORDER_RADIUS - 260.0) ** 2:
            t_o = max(0.0, min(1.0, (math.sqrt(dist2) - (WORLD_BORDER_RADIUS - 260.0)) / 260.0))
            s_o = t_o * t_o * (3.0 - 2.0 * t_o)
            h = h * (1.0 - s_o) + float(SEA_LEVEL - 8) * s_o
        return 0, max(6, min(230, int(round(h)))), temp, humid, b1

    def _get_raw_chunk_columns(self, cx: int, cz: int) -> tuple:
        """LRU-cached 16x16 raw column block lookup."""
        key = ((int(cx) >> 4) << 4, (int(cz) >> 4) << 4)
        with self._col_cache_lock:
            hit = self._chunk_col_cache.get(key)
            if hit is not None:
                self._chunk_col_cache.move_to_end(key)
                return hit
        cols = self._compute_raw_chunk_columns(key[0], key[1])
        with self._col_cache_lock:
            self._chunk_col_cache[key] = cols
            if len(self._chunk_col_cache) > 1024:
                self._chunk_col_cache.popitem(last=False)
        return cols

    def _raw_col_at(self, wx: int, wz: int) -> tuple[int, int, float, float, str]:
        """Return (y_bot, y_top, temp, humid, eff_b) from cached chunk if present, else O(1) single-column eval."""
        cx = (int(wx) >> 4) << 4
        cz = (int(wz) >> 4) << 4
        with self._col_cache_lock:
            hit = self._chunk_col_cache.get((cx, cz))
        if hit is not None:
            idx2 = ((int(wz) & 15) << 4) | (int(wx) & 15)
            return hit[0][idx2], hit[1][idx2], hit[2][idx2], hit[3][idx2], hit[4][idx2]
        return self._raw_col_single(int(wx), int(wz))

    def _find_raw_dry_spot(self, wx: int, wz: int, max_radius: int = 28) -> tuple[int, int, int, str] | None:
        """Recursion-free dry solid island spot finder using single-column lookups."""
        sea = self.local_sea_level()
        _, y0, _, _, b0 = self._raw_col_at(wx, wz)
        if y0 > sea + 1 and y0 >= 0:
            return wx, y0, wz, b0
        dirs = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
        for rad in range(8, max(8, int(max_radius)) + 1, 8):
            for dx, dz in dirs:
                tx = wx + dx * rad
                tz = wz + dz * rad
                _, ty, _, _, tb = self._raw_col_at(tx, tz)
                if ty > sea + 1 and ty >= 0:
                    return tx, ty, tz, tb
        return None

    def _raw_height_and_biome_at(self, wx: int, wz: int) -> tuple[int, float, float, str]:
        """Compute base terrain height Y, (temp, humid), and primary biome before dungeon flatten."""
        _, yi, temp, humid, eff_b = self._raw_col_at(wx, wz)
        return yi, temp, humid, eff_b

    def _raw_height_at(self, wx: int, wz: int) -> tuple[int, float, float]:
        """Compute base procedural terrain height Y and biome scalars (temp, humid) before dungeon pad flatten."""
        _, yi, temp, humid, _ = self._raw_col_at(wx, wz)
        return yi, temp, humid

    def _spawn_structure_for_biome(self) -> dict | None:
        """Return baked official Spawn Outpost / Shadow Sanctum / Geode Sanctuary or bespoke Biome Sanctuary."""
        if self.biome == "hub_outer":
            return None
        ss_map = self._structs.get("spawn_structures") or {}
        if self.biome == "shadow":
            return ss_map.get("shadow_sanctum")
        if self.biome == "geode":
            return ss_map.get("geode_sanctuary")
        custom_ss = ss_map.get(f"spawn_{self.biome}")
        if custom_ss is not None:
            return custom_ss
        if self.biome == "club":
            return None
        return ss_map.get("adventure_outpost")

    def _outpost_tower_center(self) -> tuple[int, int] | None:
        if self.biome in ("hub_outer", "club", "shadow", "geode"):
            return None
        if self._spawn_structure_for_biome() is not None:
            return None
        return int(round(self.spawn_x)) + 14, int(round(self.spawn_z)) - 13

    def get_dungeon_in_cell(self, dx_cell: int, dz_cell: int) -> dict | None:
        """Deterministically place a captured official dungeon or multi-floor modular dungeon inside macro cell."""
        key = (int(dx_cell), int(dz_cell))
        if key in self._dungeon_cell_cache:
            return self._dungeon_cell_cache[key]

        hval = ((dx_cell * 73856093) ^ (dz_cell * 19349663) ^ (self.seed * 83492791)) & 0x7FFFFFFF
        margin = 48
        span = DUNGEON_GRID - margin * 2  # [48 .. 80] -> center +/-16; neighbor center dist >= 96m (zero overlap)
        ox = dx_cell * DUNGEON_GRID + margin + (hval % max(1, span))
        oz = dz_cell * DUNGEON_GRID + margin + ((hval >> 8) % max(1, span))

        dist_spawn = math.hypot(ox - self.spawn_x, oz - self.spawn_z)
        near_spawn_cell = False
        if dist_spawn < 62.0:
            near_spawn_cell = True
            ang = math.atan2(oz - self.spawn_z, ox - self.spawn_x)
            if dist_spawn < 1.0:
                ang = 0.785398
            ox = int(round(self.spawn_x + math.cos(ang) * 72.0))
            oz = int(round(self.spawn_z + math.sin(ang) * 72.0))
            if not (dx_cell * DUNGEON_GRID + (margin - 8) <= ox <= dx_cell * DUNGEON_GRID + (DUNGEON_GRID - margin + 8) and
                    dz_cell * DUNGEON_GRID + (margin - 8) <= oz <= dz_cell * DUNGEON_GRID + (DUNGEON_GRID - margin + 8)):
                self._dungeon_cell_cache[key] = None
                return None
            dist_spawn = math.hypot(ox - self.spawn_x, oz - self.spawn_z)

        if self.biome == "hub_outer":
            self._dungeon_cell_cache[key] = None
            return None

        if self.biome not in ("hub_outer", "club", "shadow") and dist_spawn > WORLD_BORDER_RADIUS - 140.0:
            self._dungeon_cell_cache[key] = None
            return None

        # Outer cells have ~83% dungeon density; near-spawn cells are always active
        if dist_spawn > 220.0 and (hval % 6) == 0:
            self._dungeon_cell_cache[key] = None
            return None

        # Evaluate 9-point footprint around (ox, oz) so dungeons never cut through steep cliffs or lava seas
        sea = self.local_sea_level()
        fp_hs: list[int] = []
        eff_b = self.effective_biome_at(ox, oz)
        for dx_f in (-18, 0, 18):
            for dz_f in (-18, 0, 18):
                fy_f, _, _ = self._raw_height_at(ox + dx_f, oz + dz_f)
                fp_hs.append(int(fy_f))
        raw_y = fp_hs[4]
        dry_fp = sorted(h for h in fp_hs if h > sea + 1)
        if self.world_type in ("floating_skylands", "volcanic_islands", "drowned_archipelago"):
            if len(dry_fp) < 6:
                dry_hit = self._find_raw_dry_spot(ox, oz, max_radius=24)
                if dry_hit is None:
                    self._dungeon_cell_cache[key] = None
                    return None
                ox, raw_y, oz, eff_b = dry_hit
                dist_spawn = math.hypot(ox - self.spawn_x, oz - self.spawn_z)
                if dist_spawn < 62.0:
                    self._dungeon_cell_cache[key] = None
                    return None
                fp_hs = [int(self._raw_height_at(ox + dx_f, oz + dz_f)[0]) for dx_f in (-18, 0, 18) for dz_f in (-18, 0, 18)]
                dry_fp = sorted(h for h in fp_hs if h > sea + 1)
        if not dry_fp or (len(dry_fp) < 5 and dist_spawn > 140.0):
            self._dungeon_cell_cache[key] = None
            return None
        if dry_fp and (dry_fp[-1] - dry_fp[0]) > 24:
            self._dungeon_cell_cache[key] = None
            return None
        cc = getattr(self, "_chunk_cache", None)
        if cc is not None and cc.captured_chunks:
            for dch_x in (-48, -32, -16, 0, 16, 32, 48):
                for dch_z in (-48, -32, -16, 0, 16, 32, 48):
                    if cc.has_captured_chunk(((ox + dch_x) // 16) * 16, ((oz + dch_z) // 16) * 16):
                        self._dungeon_cell_cache[key] = None
                        return None
        med_y = dry_fp[len(dry_fp) // 2] if dry_fp else max(sea + 4, int(raw_y))
        floor_y = max(sea + 3, min(142, int(med_y)))
        if abs(ox - self.spawn_x) >= abs(oz - self.spawn_z):
            entry_side = 3 if ox > self.spawn_x else 2  # 3:-X (west), 2:+X
        else:
            entry_side = 1 if oz > self.spawn_z else 0  # 1:-Z (north), 0:+Z

        is_tier3 = ((dx_cell & 1) == 0 and (dz_cell & 1) == 0)
        tier = 3 if (is_tier3 and dist_spawn >= 78.0) else 1
        rot = (hval >> 16) & 3

        recipe_pool = self._structs.get("recipe_dungeons") or []
        want_recipe = bool(
            recipe_pool
            and self.biome not in ("hub_outer", "club")
            and dist_spawn >= 74.0
            and ((hval >> 20) % 10) == 0
        )

        def _pick_seam_safe(cands: list[dict]) -> dict | None:
            if not cands:
                return None
            n_m = len(cands)
            start_i = (hval >> 23) % n_m
            for step_i in range(n_m):
                cand = cands[(start_i + step_i) % n_m]
                t_rx = int(cand["rx"])
                t_rz = int(cand["rz"])
                w_rx, w_rz = (t_rz, t_rx) if (rot & 1) else (t_rx, t_rz)
                if dist_spawn >= max(w_rx, w_rz) + 22.0 and (not near_spawn_cell or max(w_rx, w_rz) <= 22):
                    seam_ok = True
                    if cc is not None and cc.captured_chunks:
                        cx0 = ((ox - w_rx - 4) // 16) * 16
                        cx1 = ((ox + w_rx + 4) // 16) * 16
                        cz0 = ((oz - w_rz - 4) // 16) * 16
                        cz1 = ((oz + w_rz + 4) // 16) * 16
                        for scx in range(cx0, cx1 + 1, 16):
                            for scz in range(cz0, cz1 + 1, 16):
                                if cc.has_captured_chunk(scx, scz):
                                    seam_ok = False
                                    break
                            if not seam_ok:
                                break
                    if seam_ok:
                        return cand
            return None

        picked_cap = None
        if want_recipe:
            matching_recipe = [
                c for c in recipe_pool if not c.get("biomes") or eff_b in c.get("biomes", ())
            ] or list(recipe_pool)
            picked_cap = _pick_seam_safe(matching_recipe)
            if picked_cap is not None:
                tier = 1

        dng_by_biome = self._structs.get("dungeons_by_biome") or {}
        cap_pool = dng_by_biome.get(eff_b) or []
        all_t1 = self._structs.get("all_captured_t1") or []
        all_t3 = self._structs.get("all_captured_t3") or []
        all_caps = list((self._structs.get("dungeons_by_id") or {}).values())
        _TIER_AFFINITY = {
            "candoria": ("spires", "highlands"),
            "dragonfire": ("desert", "shadow", "cursedvale"),
            "faeforest": ("highlands", "spires"),
            "neoncity": ("desert", "cursedvale", "shadow"),
            "tundra": ("highlands", "spires", "cursedvale"),
            "jurassic": ("highlands", "desert", "faeforest"),
        }
        if picked_cap is None:
            if tier >= 3:
                t3_local = [c for c in cap_pool if int(c["tier"]) >= 3 and not c.get("is_recipe")]
                t3_aff = [
                    c
                    for ab in _TIER_AFFINITY.get(eff_b, ())
                    for c in (dng_by_biome.get(ab) or ())
                    if int(c["tier"]) >= 3 and not c.get("is_recipe")
                ]
                matching_caps = (
                    t3_local
                    or t3_aff
                    or [c for c in all_t3 if not c.get("is_recipe")]
                )
            else:
                t1_local = [c for c in cap_pool if int(c["tier"]) == 1 and not c.get("is_recipe")]
                t1_compact = [c for c in t1_local if max(int(c["rx"]), int(c["rz"])) <= 24]
                t1_aff = [
                    c
                    for ab in _TIER_AFFINITY.get(eff_b, ())
                    for c in (dng_by_biome.get(ab) or ())
                    if int(c["tier"]) == 1 and not c.get("is_recipe")
                ]
                matching_caps = (
                    t1_compact
                    or t1_local
                    or t1_aff
                    or [c for c in all_t1 if max(int(c["rx"]), int(c["rz"])) <= 24 and not c.get("is_recipe")]
                    or [c for c in all_t1 if not c.get("is_recipe")]
                )
            picked_cap = _pick_seam_safe(matching_caps)
        if picked_cap is None and all_caps:
            self._dungeon_cell_cache[key] = None
            return None

        def _tx_pt(pt_tuple) -> tuple[float, float, float]:
            pdx, pdy, pdz = pt_tuple
            rx_p, rz_p = _rot_dx_dz(int(pdx), int(pdz), rot)
            return float(ox + rx_p) + 0.5, float(floor_y + int(pdy)), float(oz + rz_p) + 0.5

        if picked_cap is not None:
            t_rx = int(picked_cap["rx"])
            t_rz = int(picked_cap["rz"])
            w_rx, w_rz = (t_rz, t_rx) if (rot & 1) else (t_rx, t_rz)
            boss_pos = _tx_pt(picked_cap["boss_point"])
            mini_pos = [_tx_pt(pt) for pt in picked_cap["miniboss_points"]]
            eff_tier = int(picked_cap["tier"])
            if eff_tier >= 3:
                if len(mini_pos) > 2:
                    mini_pos = mini_pos[:2]
                else:
                    wing_off = max(8, w_rx // 2)
                    wing_cands = ((-wing_off, 0), (wing_off, 0))
                    while len(mini_pos) < 2:
                        dx_w, dz_w = wing_cands[len(mini_pos)]
                        mini_pos.append((float(ox + dx_w) + 0.5, float(floor_y + 2), float(oz + dz_w) + 0.5))
            else:
                mini_pos = []
            guard_pos = [_tx_pt(pt) for pt in picked_cap["guard_points"]]
            trap_pos = [_tx_pt(pt) for pt in picked_cap["trap_points"]]
            min_y = max(4, floor_y + int(picked_cap["dy_min"]))
            max_y = min(252, floor_y + int(picked_cap["dy_max"]))
            res = {
                "dungeon_id": f"{eff_b}_{dx_cell}_{dz_cell}",
                "gx": dx_cell,
                "gz": dz_cell,
                "cx": int(ox),
                "cy": int(floor_y),
                "cz": int(oz),
                "rx": int(w_rx),
                "rz": int(w_rz),
                "radius": int(max(w_rx, w_rz)),
                "entry_side": entry_side,
                "rot": rot,
                "tier": eff_tier,
                "biome": eff_b,
                "style": "captured",
                "template_id": str(picked_cap["id"]),
                "is_recipe": bool(picked_cap.get("is_recipe", False)),
                "boss_pos": boss_pos,
                "miniboss_positions": mini_pos,
                "guard_positions": guard_pos,
                "trap_positions": trap_pos,
                "min_y": int(min_y),
                "max_y": int(max_y),
            }
        else:
            # Multi-floor modular biome fortress/temple (Tier 1: 31x31 2-floor; Tier 3: 45x45 Basement+3-floor)
            r_mod = 22 if tier >= 3 else 15
            if tier >= 3:
                boss_pos = (float(ox) + 0.5, float(floor_y + 22), float(oz) + 0.5)
                mini_pos = [
                    (float(ox) + 0.5, float(floor_y - 10), float(oz - 4) + 0.5),
                    (float(ox - 6) + 0.5, float(floor_y + 11), float(oz - 6) + 0.5),
                ]
                guard_pos = [
                    (float(ox - 8) + 0.5, float(floor_y), float(oz - 8) + 0.5),
                    (float(ox + 8) + 0.5, float(floor_y), float(oz + 8) + 0.5),
                    (float(ox + 6) + 0.5, float(floor_y + 11), float(oz - 6) + 0.5),
                    (float(ox - 5) + 0.5, float(floor_y + 22), float(oz + 5) + 0.5),
                ]
                trap_pos = [
                    (float(ox - 6) + 0.5, float(floor_y - 10), float(oz + 2) + 0.5),
                    (float(ox + 6) + 0.5, float(floor_y - 10), float(oz - 2) + 0.5),
                    (float(ox) + 0.5, float(floor_y), float(oz) + 0.5),
                ]
                min_y = max(4, floor_y - 11)
                max_y = min(252, floor_y + 45)
            else:
                boss_pos = (float(ox) + 0.5, float(floor_y + 10), float(oz) + 0.5)
                mini_pos = []
                guard_pos = [
                    (float(ox - 6) + 0.5, float(floor_y), float(oz + 6) + 0.5),
                    (float(ox + 6) + 0.5, float(floor_y), float(oz - 6) + 0.5),
                ]
                trap_pos = [
                    (float(ox - 4) + 0.5, float(floor_y), float(oz) + 0.5),
                    (float(ox + 4) + 0.5, float(floor_y), float(oz) + 0.5),
                ]
                min_y = max(4, floor_y - 1)
                max_y = min(252, floor_y + 29)

            res = {
                "dungeon_id": f"{eff_b}_{dx_cell}_{dz_cell}",
                "gx": dx_cell,
                "gz": dz_cell,
                "cx": int(ox),
                "cy": int(floor_y),
                "cz": int(oz),
                "rx": int(r_mod),
                "rz": int(r_mod),
                "radius": int(r_mod),
                "entry_side": entry_side,
                "rot": rot,
                "tier": tier,
                "biome": eff_b,
                "style": "modular",
                "template_id": f"modular_{eff_b}_t{tier}",
                "boss_pos": boss_pos,
                "miniboss_positions": mini_pos,
                "guard_positions": guard_pos,
                "trap_positions": trap_pos,
                "min_y": int(min_y),
                "max_y": int(max_y),
            }

        self._dungeon_cell_cache[key] = res
        return res

    def _cornerstone_in_cell(self, cgx: int, cgz: int) -> tuple[int, int, int] | None:
        """Deterministically place a chunk-aligned 16x16 Cornerstone plot inside 128x128 cell (cgx, cgz)."""
        key = (int(cgx), int(cgz))
        if key in self._cornerstone_cell_cache:
            return self._cornerstone_cell_cache[key]
        if self.biome in ("hub_outer", "club", "shadow"):
            self._cornerstone_cell_cache[key] = None
            return None

        spawn_cgx = int(math.floor(self.spawn_x)) // CORNERSTONE_GRID
        spawn_cgz = int(math.floor(self.spawn_z)) // CORNERSTONE_GRID
        is_spawn_cell = (cgx == spawn_cgx and cgz == spawn_cgz)

        def _try_candidate(cx_cand: int, cz_cand: int, *, min_dist: float = 42.0) -> tuple[int, int, int] | None:
            dist_spawn = math.hypot(cx_cand - self.spawn_x, cz_cand - self.spawn_z)
            if dist_spawn < min_dist or dist_spawn > WORLD_BORDER_RADIUS - 180.0:
                return None
            dng = self._nearest_dungeon(cx_cand, cz_cand)
            if dng is not None and (
                abs(cx_cand - dng["cx"]) <= int(dng.get("rx", DUNGEON_RADIUS)) + 16
                and abs(cz_cand - dng["cz"]) <= int(dng.get("rz", DUNGEON_RADIUS)) + 16
            ):
                return None
            cc = getattr(self, "_chunk_cache", None)
            if cc is not None and cc.captured_chunks:
                if cc.has_captured_chunk((cx_cand // 16) * 16, (cz_cand // 16) * 16):
                    col = cc.captured_column_info(cx_cand, cz_cand)
                    sea_thr = cc.captured_sea_threshold()
                    if col is None or col[0] <= sea_thr or col[1] in (MAT_AIR, MAT_WATER, MAT_WATER_DEEP, 21):
                        return None
                    for cdx, cdz in ((-6, -6), (6, -6), (-6, 6), (6, 6)):
                        ccol = cc.captured_column_info(cx_cand + cdx, cz_cand + cdz)
                        if ccol is None or abs(int(ccol[0]) - int(col[0])) > 4:
                            return None
                    return (int(cx_cand), int(col[0]), int(cz_cand))
                for dch_x in (-16, 0, 16):
                    for dch_z in (-16, 0, 16):
                        if cc.has_captured_chunk(((cx_cand + dch_x) // 16) * 16, ((cz_cand + dch_z) // 16) * 16):
                            return None
            _, raw_y, _, _, _ = self._raw_col_at(cx_cand, cz_cand)
            sea_l = self.local_sea_level()
            if raw_y < 0 or raw_y <= sea_l + 2:
                return None
            if self.world_type in ("floating_skylands", "volcanic_islands", "drowned_archipelago"):
                for cdx, cdz in ((-7, -7), (7, -7), (-7, 7), (7, 7)):
                    _, cy_c, _, _, _ = self._raw_col_at(cx_cand + cdx, cz_cand + cdz)
                    if cy_c < 0 or cy_c <= sea_l + 1:
                        return None
            return (int(cx_cand), int(raw_y), int(cz_cand))

        hval = ((cgx * 73856093) ^ (cgz * 19349663) ^ ((self.seed + 9137) * 2654435761)) & 0x7FFFFFFF
        if is_spawn_cell:
            # Always provide a starter 16x16 Cornerstone plot close to spawn (aligned to 16x16 chunk center = k*16 + 8)
            sp_ch_x = (int(math.floor(self.spawn_x)) // 16) * 16
            sp_ch_z = (int(math.floor(self.spawn_z)) // 16) * 16
            for dchx, dchz in ((2, 0), (-2, 0), (0, 2), (0, -2), (3, 0), (-3, 0), (0, 3), (0, -3), (2, 2), (-2, 2), (2, -2), (-2, -2), (4, 0), (-4, 0)):
                res_s = _try_candidate(sp_ch_x + dchx * 16 + 8, sp_ch_z + dchz * 16 + 8, min_dist=22.0)
                if res_s is not None:
                    self._cornerstone_cell_cache[key] = res_s
                    return res_s

        if (hval % 100) >= 55:
            self._cornerstone_cell_cache[key] = None
            return None
        # Choose chunk-aligned center inside [32..96] of 128m cell so plot spans exact chunk [cx-8 .. cx+7]
        ch_x = (cgx * (CORNERSTONE_GRID // 16) + 2 + ((hval >> 2) % max(1, (CORNERSTONE_GRID // 16) - 4))) * 16 + 8
        ch_z = (cgz * (CORNERSTONE_GRID // 16) + 2 + ((hval >> 10) % max(1, (CORNERSTONE_GRID // 16) - 4))) * 16 + 8
        res = _try_candidate(ch_x, ch_z, min_dist=42.0)
        self._cornerstone_cell_cache[key] = res
        return res

    def _nearest_cornerstone(self, wx: int, wz: int) -> tuple[int, int, int] | None:
        """Return any cornerstone center overlapping or adjacent to (wx, wz) across 3x3 macro cells."""
        cgx0 = wx // CORNERSTONE_GRID
        cgz0 = wz // CORNERSTONE_GRID
        best = None
        best_d2 = 1e18
        for dcgx in (-1, 0, 1):
            for dcgz in (-1, 0, 1):
                cs = self._cornerstone_in_cell(cgx0 + dcgx, cgz0 + dcgz)
                if cs is not None:
                    d2 = (wx - cs[0]) ** 2 + (wz - cs[2]) ** 2
                    if d2 < best_d2:
                        best_d2 = d2
                        best = cs
        return best

    def get_cornerstones_near(self, px: float, pz: float, radius: float = 160.0) -> list[tuple[int, int, int]]:
        """Return all cornerstone plot centers (cx, gy, cz) within radius of (px, pz)."""
        cgx_min = int(math.floor((px - radius) / CORNERSTONE_GRID)) - 1
        cgx_max = int(math.floor((px + radius) / CORNERSTONE_GRID)) + 1
        cgz_min = int(math.floor((pz - radius) / CORNERSTONE_GRID)) - 1
        cgz_max = int(math.floor((pz + radius) / CORNERSTONE_GRID)) + 1
        out: list[tuple[int, int, int]] = []
        r2 = float(radius) * float(radius)
        for cgx in range(cgx_min, cgx_max + 1):
            for cgz in range(cgz_min, cgz_max + 1):
                cs = self._cornerstone_in_cell(cgx, cgz)
                if cs is not None and ((cs[0] - px) ** 2 + (cs[2] - pz) ** 2) <= r2:
                    out.append(cs)
        return out

    def _nearest_dungeon(self, wx: int, wz: int) -> dict | None:
        """Return dungeon overlapping block (wx, wz) within pad-blend margin (rx+18, rz+18), else None."""
        gx0 = wx // DUNGEON_GRID
        gz0 = wz // DUNGEON_GRID
        for dgx in (-1, 0, 1):
            for dgz in (-1, 0, 1):
                dng = self.get_dungeon_in_cell(gx0 + dgx, gz0 + dgz)
                if dng is not None:
                    if (abs(wx - dng["cx"]) <= int(dng.get("rx", DUNGEON_RADIUS)) + 18 and
                            abs(wz - dng["cz"]) <= int(dng.get("rz", DUNGEON_RADIUS)) + 18):
                        return dng
        return None

    def get_dungeon_sites_near(self, px: float, pz: float, radius: float = 160.0) -> list[dict]:
        """Return all deterministic biome dungeons within `radius` of (px, pz), nearest-first."""
        r = max(16.0, float(radius))
        gx_min = math.floor((px - r) / DUNGEON_GRID) - 1
        gx_max = math.floor((px + r) / DUNGEON_GRID) + 1
        gz_min = math.floor((pz - r) / DUNGEON_GRID) - 1
        gz_max = math.floor((pz + r) / DUNGEON_GRID) + 1
        found: list[tuple[float, dict]] = []
        for gx in range(gx_min, gx_max + 1):
            for gz in range(gz_min, gz_max + 1):
                dng = self.get_dungeon_in_cell(gx, gz)
                if dng is None:
                    continue
                d = math.hypot(dng["cx"] - px, dng["cz"] - pz)
                if d <= r:
                    found.append((d, dng))
        found.sort(key=lambda item: item[0])
        return [dng for _, dng in found]

    def has_captured_chunk(self, cx: int, cz: int) -> bool:
        cc = getattr(self, "_chunk_cache", None)
        return cc.has_captured_chunk(cx, cz) if cc is not None else False

    def height_at(self, wx: int, wz: int) -> tuple[int, float, float]:
        """Compute deterministic surface height Y and biome scalars (temp, humid), honoring captured chunks."""
        cc = getattr(self, "_chunk_cache", None)
        if cc is not None:
            col = cc.captured_column_info(int(wx), int(wz))
            if col is not None:
                top_y, _ = col
                temp = _value_noise2d(wx * 0.0045, wz * 0.0045, self.seed + 11)
                humid = _value_noise2d(wx * 0.0045, wz * 0.0045, self.seed + 79)
                return int(top_y), temp, humid
        yi, temp, humid = self._raw_height_at(wx, wz)
        if yi < 0:
            yi = 0
        ss = self._spawn_structure_for_biome()
        if ss is not None:
            dx_s = wx - int(round(self.spawn_x))
            dz_s = wz - int(round(self.spawn_z))
            f_dy = ss["floor_map"].get((dx_s, dz_s))
            if f_dy is not None:
                return max(yi, 97 + min(int(f_dy), 1)), temp, humid
        col_cap_d = 999.0
        if cc is not None and cc.captured_chunks:
            yi, col_cap_d = cc.blend_height_at_point(int(wx), int(wz), yi)
        dng = self._nearest_dungeon(wx, wz)
        if dng is not None:
            dng_near_cap = False
            if cc is not None and cc.captured_chunks:
                dc_x = int(dng["cx"]) >> 4
                dc_z = int(dng["cz"]) >> 4
                for ox_c in range(-3, 4):
                    for oz_c in range(-3, 4):
                        if cc.has_captured_chunk((dc_x + ox_c) << 4, (dc_z + oz_c) << 4):
                            dng_near_cap = True
                            break
                    if dng_near_cap:
                        break
            cap_fade = 1.0
            if col_cap_d <= 12.0:
                cap_fade = 0.0
            elif col_cap_d < 36.0:
                t_cf = (col_cap_d - 12.0) / 24.0
                cap_fade = t_cf * t_cf * (3.0 - 2.0 * t_cf)
            if (not dng_near_cap) and cap_fade > 0.0:
                ex_pos = max(0, abs(wx - dng["cx"]) - int(dng.get("rx", DUNGEON_RADIUS)))
                ez_pos = max(0, abs(wz - dng["cz"]) - int(dng.get("rz", DUNGEON_RADIUS)))
                over_e = math.hypot(ex_pos, ez_pos)
                cy = dng["cy"]
                if over_e <= 1.5:
                    if cap_fade >= 0.999:
                        return cy, temp, humid
                    yi = max(6, min(230, int(round(yi * (1.0 - cap_fade) + cy * cap_fade))))
                elif over_e <= 13.5:
                    t = (over_e - 1.5) / 12.0
                    s = t * t * (3.0 - 2.0 * t)
                    pad_h = cy * (1.0 - s) + yi * s
                    yi = max(6, min(230, int(round(yi * (1.0 - cap_fade) + pad_h * cap_fade))))
        return yi, temp, humid

    def local_sea_level(self) -> int:
        wt = getattr(self, "world_type", "")
        if wt == "hub_outer" or self.biome == "hub_outer":
            return 74
        if wt == "volcanic_islands":
            return 88
        if wt == "drowned_archipelago":
            return 94
        if wt == "floating_skylands":
            return 0
        return SEA_LEVEL

    def _is_dungeon_obstacle(self, dng: dict, wx: int, wz: int) -> bool:
        """Collision footprint for dungeon outer perimeter walls (leaving entrance doorways open)."""
        dx = wx - dng["cx"]
        dz = wz - dng["cz"]
        rx = int(dng.get("rx", DUNGEON_RADIUS))
        rz = int(dng.get("rz", DUNGEON_RADIUS))
        adx, adz = abs(dx), abs(dz)
        if adx > rx + 1 or adz > rz + 1:
            return False
        if dng.get("style") == "captured":
            # Avoid perimeter edges where walls stand; keep outer approach margin clean
            return (adx >= rx - 1 and adz >= rz - 1)
        side = int(dng["entry_side"])
        on_door_face = (
            (side == 0 and dz >= rx and adx <= 2)
            or (side == 1 and dz <= -rx and adx <= 2)
            or (side == 2 and dx >= rx and adz <= 2)
            or (side == 3 and dx <= -rx and adz <= 2)
        )
        if on_door_face:
            return False
        if adx == rx or adz == rz:
            return True
        if adx >= rx - 2 and adz >= rz - 2:
            return True
        return False

    def _landmark_for_cell(self, gx: int, gz: int) -> tuple[int, int, int, dict | None]:
        """Deterministically pick an official e_*.blueprint landmark for 24x24 macro cell (gx, gz)."""
        hval = ((gx * 73856093) ^ (gz * 19349663) ^ (self.seed * 2654435761)) & 0x7FFFFFFF
        if (hval % 100) < 42:
            return 0, 0, 0, None
        ox = gx * 24 + 5 + ((hval >> 3) % 14)
        oz = gz * 24 + 5 + ((hval >> 9) % 14)
        eff_b = self.effective_biome_at(ox, oz)
        use_grand = ((hval >> 16) % 100) < 16
        pool_map = (
            self._structs.get("grand_landmarks_by_biome" if use_grand else "normal_landmarks_by_biome")
            or {}
        )
        pool = pool_map.get(eff_b) or (self._structs.get("landmarks_by_biome") or {}).get(eff_b)
        if not pool:
            return 0, 0, 0, None
        lm = pool[(hval >> 20) % len(pool)]
        rot = (hval >> 24) & 3
        return ox, oz, rot, lm

    def is_feature_obstacle(self, wx: int, wz: int) -> bool:
        """Deterministic obstacle check matching baked landmarks, spawn structure, cornerstones & dungeon walls."""
        ss = self._spawn_structure_for_biome()
        if ss is not None:
            dx_s = wx - int(round(self.spawn_x))
            dz_s = wz - int(round(self.spawn_z))
            if (dx_s, dz_s) in ss["obstacles"]:
                return True
            if (dx_s, dz_s) in ss["floor_map"]:
                return False
        tc = self._outpost_tower_center()
        if tc is not None and abs(wx - tc[0]) <= 4 and abs(wz - tc[1]) <= 4:
            return True
        dng = self._nearest_dungeon(wx, wz)
        if dng is not None and abs(wx - dng["cx"]) <= int(dng.get("rx", DUNGEON_RADIUS)) + 4 and abs(wz - dng["cz"]) <= int(dng.get("rz", DUNGEON_RADIUS)) + 4:
            return self._is_dungeon_obstacle(dng, wx, wz)

        b = self.biome
        local_sea = self.local_sea_level()
        gx0 = wx // 24
        gz0 = wz // 24
        for gx in range(gx0 - 1, gx0 + 2):
            for gz in range(gz0 - 1, gz0 + 2):
                ox, oz, _, lm = self._landmark_for_cell(gx, gz)
                if lm is None:
                    continue
                obs_r = int(lm.get("obs_r", 4))
                if abs(wx - ox) > obs_r or abs(wz - oz) > obs_r:
                    continue
                sdist2 = (ox - self.spawn_x) ** 2 + (oz - self.spawn_z) ** 2
                lm_r = max(int(lm.get("rx", 6)), int(lm.get("rz", 6)))
                if sdist2 < (24.0 + lm_r) ** 2:
                    continue
                if b == "hub_outer" and (-96 <= ox <= 224 and -128 <= oz <= 240):
                    continue
                if b == "club" and sdist2 < (26.0 + lm_r) ** 2:
                    continue
                if b == "shadow" and sdist2 < (24.0 + lm_r) ** 2:
                    continue
                odng = self._nearest_dungeon(ox, oz)
                if odng is not None and (
                    abs(ox - odng["cx"]) <= int(odng.get("rx", DUNGEON_RADIUS)) + lm_r + 6
                    and abs(oz - odng["cz"]) <= int(odng.get("rz", DUNGEON_RADIUS)) + lm_r + 6
                ):
                    continue
                ocs = self._nearest_cornerstone(ox, oz)
                if ocs is not None and abs(ox - ocs[0]) <= 11 + lm_r and abs(oz - ocs[2]) <= 11 + lm_r:
                    continue
                base_y, _, _ = self.height_at(ox, oz)
                if base_y <= local_sea + 1:
                    continue
                return True
        return False

    def surface_info_at(self, wx: int, wz: int) -> dict:
        """Return terrain height, dryness, slope, landmark obstacle & walkability at (wx, wz)."""
        cc = getattr(self, "_chunk_cache", None)
        cap_col = cc.captured_column_info(int(wx), int(wz)) if cc is not None else None
        sea = self.local_sea_level()
        if cap_col is None and getattr(self, "world_type", "") == "floating_skylands":
            _, raw_y, temp_r, humid_r, _ = self._raw_col_at(wx, wz)
            dng_chk = self._nearest_dungeon(wx, wz)
            if raw_y < 0 and dng_chk is None:
                return {
                    "y": 0, "mat": MAT_AIR, "temp": temp_r, "humid": humid_r,
                    "sea": sea, "dry": False, "slope": 99, "obstacle": False, "walkable": False,
                }
        gy, temp, humid = self.height_at(wx, wz)
        top_mat = int(cap_col[1]) if cap_col is not None else (MAT_WATER if (sea > 0 and gy < sea) else MAT_GRASS)
        if cap_col is not None:
            sea_thr = cc.captured_sea_threshold() if cc is not None else 4
            dry = (gy > sea_thr) and (top_mat not in (MAT_AIR, MAT_WATER, MAT_WATER_DEEP, 21))
            obs = False
        else:
            dry = (gy > 0) if sea == 0 else (gy > sea + 1)
            obs = self.is_feature_obstacle(wx, wz)
        slope = max(
            abs(self.height_at(wx + dx, wz + dz)[0] - gy)
            for dx, dz in ((2, 0), (-2, 0), (0, 2), (0, -2))
        )
        return {
            "y": gy,
            "mat": top_mat,
            "temp": temp,
            "humid": humid,
            "sea": sea,
            "dry": dry,
            "slope": slope,
            "obstacle": obs,
            "walkable": bool(dry and slope <= 2 and not obs),
        }

    def find_walkable_spot(
        self,
        x: float,
        z: float,
        *,
        max_radius: int = 10,
        min_y: int | None = None,
        avoid_obstacles: bool = True,
    ) -> tuple[float, float, float] | None:
        """Find nearest dry, gentle-slope, obstacle-free ground coordinate near (x, z)."""
        bx = int(math.floor(x))
        bz = int(math.floor(z))

        def _ok(cx: int, cz: int) -> tuple[float, float, float] | None:
            info = self.surface_info_at(cx, cz)
            if not info["dry"] or info["slope"] > 2:
                return None
            if avoid_obstacles and info["obstacle"]:
                return None
            if min_y is not None and info["y"] <= min_y:
                return None
            return float(cx) + 0.5, float(info["y"]), float(cz) + 0.5

        hit = _ok(bx, bz)
        if hit is not None:
            return hit
        dirs = (
            (1, 0), (-1, 0), (0, 1), (0, -1),
            (1, 1), (1, -1), (-1, 1), (-1, -1),
            (2, 1), (2, -1), (-2, 1), (-2, -1),
            (1, 2), (-1, 2), (1, -2), (-1, -2),
        )
        for rad in range(2, max(2, int(max_radius)) + 1, 2):
            for dx, dz in dirs:
                sx = int(round(dx * rad / max(abs(dx), abs(dz))))
                sz = int(round(dz * rad / max(abs(dx), abs(dz))))
                hit = _ok(bx + sx, bz + sz)
                if hit is not None:
                    return hit
        return None

    def _collect_captured_dungeon_voxels(
        self,
        cx: int,
        cz: int,
        dng: dict,
        voxels: list,
        carve_voxels: set,
        scnts: list,
        occupied_scnt: set,
    ) -> None:
        """Emit rotated captured official dungeon voxels, carved underground cavities & safe scnt deco."""
        tpl = (self._structs.get("dungeons_by_id") or {}).get(str(dng.get("template_id") or ""))
        if tpl is None:
            return
        ox = int(dng["cx"])
        oy = int(dng["cy"])
        oz = int(dng["cz"])
        rot = int(dng.get("rot", 0))

        # Transform chunk corners into template local coordinate bounding box
        rx0, rx1 = cx - ox, (cx + 15) - ox
        rz0, rz1 = cz - oz, (cz + 15) - oz
        c_pts = (
            _rot_inv_dx_dz(rx0, rz0, rot),
            _rot_inv_dx_dz(rx1, rz0, rot),
            _rot_inv_dx_dz(rx0, rz1, rot),
            _rot_inv_dx_dz(rx1, rz1, rot),
        )
        dx_lo = min(p[0] for p in c_pts)
        dx_hi = max(p[0] for p in c_pts)
        dz_lo = min(p[1] for p in c_pts)
        dz_hi = max(p[1] for p in c_pts)

        carve_b = tpl["carve_buckets"]
        vox_b = tpl["vox_buckets"]
        scnt_b = tpl["scnt_buckets"]
        w_rx = int(dng.get("rx", DUNGEON_RADIUS))
        w_rz = int(dng.get("rz", DUNGEON_RADIUS))

        for bx in range(dx_lo // 16, dx_hi // 16 + 1):
            for bz in range(dz_lo // 16, dz_hi // 16 + 1):
                for dx, dz, ylo, yhi in carve_b.get((bx, bz), ()):
                    rx_w, rz_w = _rot_dx_dz(dx, dz, rot)
                    lx = (ox + rx_w) - cx
                    lz = (oz + rz_w) - cz
                    if 0 <= lx < 16 and 0 <= lz < 16:
                        # Prevent perimeter carve_spans from gouging 90-deg craters below ground floor into hillsides/lava
                        on_outer_rim = (abs(rx_w) >= w_rx - 2) or (abs(rz_w) >= w_rz - 2)
                        eff_ylo = max(ylo, 1) if on_outer_rim else ylo
                        for dy in range(eff_ylo, yhi + 1):
                            wy = oy + dy
                            if 4 <= wy < 256:
                                carve_voxels.add((lx, wy, lz))

                for dx, dy, dz, m, p2 in vox_b.get((bx, bz), ()):
                    rx_w, rz_w = _rot_dx_dz(dx, dz, rot)
                    lx = (ox + rx_w) - cx
                    lz = (oz + rz_w) - cz
                    wy = oy + dy
                    if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy < 256:
                        voxels.append((lx, wy, lz, m, p2))

                for dx, dy, dz, sd in scnt_b.get((bx, bz), ()):
                    rx_w, rz_w = _rot_dx_dz(dx, dz, rot)
                    lx = (ox + rx_w) - cx
                    lz = (oz + rz_w) - cz
                    wy = oy + dy
                    if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy < 256:
                        k = (lx, wy, lz)
                        if k not in occupied_scnt:
                            occupied_scnt.add(k)
                            scnts.append((lx, wy, lz, sd))

    def _collect_modular_dungeon_voxels(
        self,
        cx: int,
        cz: int,
        dng: dict,
        voxels: list,
        carve_voxels: set,
        scnts: list,
        occupied_scnt: set,
    ) -> None:
        """Emit multi-floor Trove fortress/crypt dungeon (0x28 unbreakable masonry + stairs + jump pads)."""
        b = str(dng.get("biome") or self.biome)
        pal = DUNGEON_BIOME_PALETTES.get(b, DUNGEON_BIOME_PALETTES["highlands"])
        c_wall = (0x28 << 24) | (pal["wall"] & 0x00FFFFFF)
        c_walt = (0x28 << 24) | (pal["wall_alt"] & 0x00FFFFFF)
        c_trim = (0x28 << 24) | (pal["trim"] & 0x00FFFFFF)
        c_flr = (0x28 << 24) | (pal["floor"] & 0x00FFFFFF)
        c_falt = (0x28 << 24) | (pal["floor_alt"] & 0x00FFFFFF)
        c_roof = (0x28 << 24) | (pal["roof"] & 0x00FFFFFF)
        c_glow = (0x30 << 24) | (pal["glow"] & 0x00FFFFFF)

        ox = int(dng["cx"])
        oy = int(dng["cy"])
        oz = int(dng["cz"])
        r = int(dng.get("rx", DUNGEON_RADIUS))
        side = int(dng["entry_side"])
        tier = int(dng["tier"])

        dx_lo = max(-(r + 2), cx - ox)
        dx_hi = min(r + 2, cx + 15 - ox)
        dz_lo = max(-(r + 2), cz - oz)
        dz_hi = min(r + 2, cz + 15 - oz)
        if dx_lo > dx_hi or dz_lo > dz_hi:
            return

        jump_sd = self._structs.get("jump_pad_scnt") or b""
        torch_pool = (self._structs.get("torches") or {}).get(b) or (self._structs.get("torches") or {}).get("highlands") or []
        deco_pool = (self._structs.get("deco") or {}).get(b) or (self._structs.get("deco") or {}).get("highlands") or []
        t_sd = torch_pool[0] if torch_pool else b""
        d_sd = deco_pool[0] if deco_pool else b""

        def _put(wx_a: int, wy_a: int, wz_a: int, col_c: int):
            lx = wx_a - cx
            lz = wz_a - cz
            if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy_a < 256:
                voxels.append((lx, wy_a, lz, MAT_COLOR, col_c))

        def _carve(wx_a: int, wy_a: int, wz_a: int):
            lx = wx_a - cx
            lz = wz_a - cz
            if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy_a < 256:
                carve_voxels.add((lx, wy_a, lz))

        def _put_sc(wx_a: int, wy_a: int, wz_a: int, sd: bytes):
            if not sd:
                return
            lx = wx_a - cx
            lz = wz_a - cz
            if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy_a < 256:
                k = (lx, wy_a, lz)
                if k not in occupied_scnt:
                    occupied_scnt.add(k)
                    scnts.append((lx, wy_a, lz, sd))

        def _roof_crown(dx: int, dz: int, wx: int, wz: int, roof_base_dy: int, roof_r: int, spire_h: int):
            adx, adz = abs(dx), abs(dz)
            ring = max(adx, adz)
            if ring > roof_r:
                return
            if b == "desert":
                step = roof_r - ring
                for sdy in range(0, min(6, step + 1)):
                    _put(wx, oy + roof_base_dy + sdy, wz, c_trim if ring <= 1 else (c_roof if sdy == step else c_wall))
            elif b == "spires":
                cur_dy = roof_base_dy + max(0, (roof_r - ring) // 2)
                _put(wx, oy + cur_dy, wz, c_roof if (ring & 1) else c_trim)
                if ring == roof_r and (adx == roof_r and adz == roof_r):
                    _put(wx, oy + cur_dy + 1, wz, c_glow)
            else:
                if adx == 0 or adz == 0 or adx == adz or ring == roof_r:
                    arch_dy = roof_base_dy + max(0, (roof_r - ring) * 4 // max(1, roof_r))
                    _put(wx, oy + arch_dy, wz, c_trim if ring in (1, roof_r) else c_roof)
                if ring <= 2:
                    _put(wx, oy + roof_base_dy + 4, wz, c_roof)
            if adx == 0 and adz == 0:
                for sy in range(roof_base_dy + 4, roof_base_dy + 4 + spire_h + 1):
                    _put(wx, oy + sy, wz, c_glow if sy >= roof_base_dy + 2 + spire_h else c_trim)

        wall_h = 10
        for dx in range(dx_lo, dx_hi + 1):
            wx = ox + dx
            adx = abs(dx)
            for dz in range(dz_lo, dz_hi + 1):
                wz = oz + dz
                adz = abs(dz)
                ring = max(adx, adz)

                # A. Exterior grand stairs/braziers just outside perimeter
                if ring > r:
                    is_app = (
                        (side == 0 and dz in (r + 1, r + 2) and adx <= 2)
                        or (side == 1 and dz in (-(r + 1), -(r + 2)) and adx <= 2)
                        or (side == 2 and dx in (r + 1, r + 2) and adz <= 2)
                        or (side == 3 and dx in (-(r + 1), -(r + 2)) and adz <= 2)
                    )
                    if is_app:
                        _put(wx, oy, wz, c_trim if ring == r + 1 else c_flr)
                        continue
                    is_br = (
                        (side == 0 and dz == r + 1 and adx == 3)
                        or (side == 1 and dz == -(r + 1) and adx == 3)
                        or (side == 2 and dx == r + 1 and adz == 3)
                        or (side == 3 and dx == -(r + 1) and adz == 3)
                    )
                    if is_br:
                        _put(wx, oy, wz, c_trim)
                        _put(wx, oy + 1, wz, c_wall)
                        _put(wx, oy + 2, wz, c_trim)
                        _put(wx, oy + 3, wz, c_glow)
                    continue

                # B. Tier 3 Basement Crypt (dy = -10 .. -1, carved underground!)
                if tier >= 3 and adx <= 14 and adz <= 14:
                    in_stair = (-2 <= dx <= 2) and (5 <= dz <= 14)
                    in_shaft = (abs(dx) <= 1) and (abs(dz + 11) <= 1)
                    if adx == 14 or adz == 14:
                        for dy in range(-10, 0):
                            _put(wx, oy + dy, wz, c_trim if dy in (-10, -2) else (c_wall if ((dx + dz + dy) & 1) == 0 else c_walt))
                    else:
                        for dy in range(-9, 0):
                            _carve(wx, oy + dy, wz)
                        _put(wx, oy - 10, wz, c_trim if (adx >= 12 or adz >= 12 or (adx <= 2 and adz <= 2)) else c_flr)
                        # Interior crypt pillars & torches
                        if adx in (6, 10) and adz in (6, 10):
                            for dy in range(-9, 0):
                                _put(wx, oy + dy, wz, c_glow if dy == -5 else c_wall)
                        elif adx == 12 and adz == 12:
                            _put_sc(wx, oy - 9, wz, t_sd)
                        elif dx == 0 and dz == -11:
                            _put_sc(wx, oy - 9, wz, jump_sd)
                        if in_stair:
                            step_dy = -(14 - dz)
                            for sdy in range(-10, step_dy + 1):
                                _put(wx, oy + sdy, wz, c_trim if sdy == step_dy else c_wall)
                            for sdy in range(step_dy + 1, 1):
                                _carve(wx, oy + sdy, wz)

                # C. Ground Floor slab (skip openings for Tier 3 basement stairwell/jump shaft)
                skip_gf = (tier >= 3) and (((-2 <= dx <= 2) and (5 <= dz <= 14)) or (abs(dx) <= 1 and abs(dz + 11) <= 1))
                if not skip_gf:
                    d2 = dx * dx + dz * dz
                    if d2 <= 2:
                        fl_c = c_glow if (adx + adz) <= 1 else c_trim
                    elif 12 <= d2 <= 18:
                        fl_c = c_glow
                    else:
                        fl_c = c_trim if ring >= r - 2 else c_flr
                    _put(wx, oy, wz, fl_c)

                # D. Ground Floor Outer Perimeter Walls & Watchtowers
                in_door = (
                    (side == 0 and dz == r and adx <= 2)
                    or (side == 1 and dz == -r and adx <= 2)
                    or (side == 2 and dx == r and adz <= 2)
                    or (side == 3 and dx == -r and adz <= 2)
                )
                is_turret = (adx >= r - 2 and adz >= r - 2)
                if is_turret:
                    tw_h = wall_h + (5 if tier >= 3 else 4)
                    hollow_top = (adx == r - 1 and adz == r - 1)
                    for dy in range(1, tw_h + 1):
                        if hollow_top and dy == tw_h:
                            continue
                        col = c_glow if (dy == tw_h and adx == r and adz == r) else (c_trim if dy in (1, wall_h, tw_h - 1) else (c_wall if ((dy + adx + adz) & 1) == 0 else c_walt))
                        _put(wx, oy + dy, wz, col)
                elif ring == r:
                    par = adx if adz == r else adz
                    for dy in range(1, wall_h + 2):
                        if in_door and dy <= 6:
                            continue
                        if dy == wall_h + 1:
                            if (par & 1) == 0:
                                _put(wx, oy + dy, wz, c_trim)
                            continue
                        if in_door and dy in (7, 8):
                            _put(wx, oy + dy, wz, c_glow if adx <= 1 and adz <= 1 and dy == 7 else c_trim)
                        elif dy in (1, wall_h) or (dy == 5 and par % 4 == 0):
                            _put(wx, oy + dy, wz, c_glow if (dy == 5 and par % 4 == 0) else c_trim)
                        else:
                            _put(wx, oy + dy, wz, c_wall if ((par + dy) & 1) == 0 else c_walt)

                # E. Ground Floor Interior Pillars, Staircase to Floor 2, Jump Pad & Torches
                inner_p = 10 if tier >= 3 else 6
                if adx == inner_p and adz == inner_p:
                    for dy in range(1, wall_h + 2):
                        _put(wx, oy + dy, wz, c_glow if dy == wall_h // 2 + 1 else (c_trim if dy in (1, wall_h) else c_wall))
                # Staircase along West inner flank (-10..-8 for Tier1; -17..-15 for Tier3) ascending Z: -10..0 -> dy 1..11
                st_x = (-17 <= dx <= -15) if tier >= 3 else (-11 <= dx <= -9)
                if st_x and -10 <= dz <= 0:
                    step_y = dz + 11 if tier >= 3 else dz + 10
                    for sdy in range(1, step_y + 1):
                        _put(wx, oy + sdy, wz, c_trim if sdy == step_y else c_wall)
                # Ground -> Floor2 jump pad on East flank
                jp1_x = 12 if tier >= 3 else 8
                if dx == jp1_x and dz == 0:
                    _put_sc(wx, oy + 1, wz, jump_sd)
                if ((adx == r - 2 and adz == 4) or (adz == r - 2 and adx == 4)):
                    _put_sc(wx, oy + 2, wz, t_sd)
                if tier >= 3 and adx == 16 and adz == 16:
                    _put_sc(wx, oy + 1, wz, d_sd)

                # F. Floor 2 (dy = 10 for Tier 1 -> Boss Sanctum; dy = 11..21 for Tier 3 -> Keep Hall)
                f2_y = 11 if tier >= 3 else 10
                f2_r = 15 if tier >= 3 else 12
                if ring <= f2_r:
                    cut_stair = st_x and (-9 <= dz <= 1)
                    cut_jp1 = (abs(dx - jp1_x) <= 1 and abs(dz) <= 1)
                    if not (cut_stair or cut_jp1):
                        f2_c = c_glow if (dx * dx + dz * dz <= 4) else (c_trim if ring >= f2_r - 2 else c_flr)
                        _put(wx, oy + f2_y, wz, f2_c)
                    if ring == f2_r:
                        is_open = (adx <= 2 or adz <= 2)
                        top_wall = f2_y + (9 if tier >= 3 else 8)
                        for dy in range(f2_y + 1, top_wall + 1):
                            if is_open and dy <= f2_y + 5:
                                continue
                            if (dy == top_wall) and ((adx + adz) & 1) == 1 and not (adx >= f2_r - 1 and adz >= f2_r - 1):
                                continue
                            _put(wx, oy + dy, wz, c_glow if (dy == f2_y + 5 and not is_open and ((adx + adz) % 4 == 0)) else (c_trim if dy in (f2_y + 1, top_wall - 1) else c_wall))
                    if adx == f2_r - 2 and adz == f2_r - 2:
                        _put_sc(wx, oy + f2_y + 2, wz, t_sd)

                # G. Tier 1 Roof above Floor 2 OR Tier 3 Stair -> Crown Boss Hall (dy = 22..32 + Roof + Spire)
                if tier < 3:
                    _roof_crown(dx, dz, wx, wz, f2_y + 8, 8, 9)
                else:
                    # Floor 2 -> Crown stair on East-North inner wall (dx in 9..11, dz in -11..0 -> dy 12..22)
                    if 9 <= dx <= 11 and -11 <= dz <= 0:
                        s_y2 = 22 + dz + 1
                        if s_y2 <= 22:
                            for sdy in range(f2_y + 1, s_y2 + 1):
                                _put(wx, oy + sdy, wz, c_trim if sdy == s_y2 else c_wall)
                    # Floor 2 -> Crown jump pad
                    if dx == -8 and dz == 8:
                        _put_sc(wx, oy + f2_y + 1, wz, jump_sd)
                    crown_r = 11
                    if ring <= crown_r:
                        cut_st2 = (9 <= dx <= 11 and -10 <= dz <= 0)
                        cut_jp2 = (abs(dx + 8) <= 1 and abs(dz - 8) <= 1)
                        if not (cut_st2 or cut_jp2):
                            d2c = dx * dx + dz * dz
                            cr_c = c_glow if (d2c <= 2 or 8 <= d2c <= 13) else (c_trim if (adx >= crown_r - 2 or adz >= crown_r - 2) else c_flr)
                            _put(wx, oy + 22, wz, cr_c)
                        if ring == crown_r:
                            is_arch3 = (adx <= 2 or adz <= 2)
                            for dy in range(23, 33):
                                if is_arch3 and dy <= 27:
                                    continue
                                _put(wx, oy + dy, wz, c_glow if dy == 32 and adx >= crown_r - 1 and adz >= crown_r - 1 else (c_trim if dy in (23, 30, 32) else c_walt))
                        if adx == 9 and adz == 9:
                            _put_sc(wx, oy + 24, wz, t_sd)
                        _roof_crown(dx, dz, wx, wz, 31, 9, 10)

    def _collect_dungeon_voxels(
        self, cx: int, cz: int, voxels: list, carve_voxels: set, scnts: list, occupied_scnt: set
    ) -> None:
        """Emit nearby captured official or multi-floor modular dungeons clipped to chunk [cx..cx+15] x [cz..cz+15]."""
        sites = self.get_dungeon_sites_near(cx + 8.0, cz + 8.0, radius=78.0)
        if not sites:
            return
        for dng in sites:
            ox = int(dng["cx"])
            oz = int(dng["cz"])
            rx = int(dng.get("rx", DUNGEON_RADIUS))
            rz = int(dng.get("rz", DUNGEON_RADIUS))
            if ox + rx + 3 < cx or ox - (rx + 3) > cx + 15:
                continue
            if oz + rz + 3 < cz or oz - (rz + 3) > cz + 15:
                continue
            if dng.get("style") == "captured":
                self._collect_captured_dungeon_voxels(cx, cz, dng, voxels, carve_voxels, scnts, occupied_scnt)
            else:
                self._collect_modular_dungeon_voxels(cx, cz, dng, voxels, carve_voxels, scnts, occupied_scnt)

    def outpost_surface_y(self, wx: int, wz: int) -> int:
        """Return solid outpost platform top Y at (wx, wz), ignoring non-solid vtype=5 light/trigger markers."""
        cc = getattr(self, "_chunk_cache", None)
        if cc is not None and cc.has_captured_chunk(snap_chunk(wx), snap_chunk(wz)):
            hy, _, _ = self.height_at(int(wx), int(wz))
            return int(hy)
        ss = self._spawn_structure_for_biome()
        if ss is not None:
            ox = int(round(self.spawn_x))
            oz = int(round(self.spawn_z))
            dx = int(wx) - ox
            dz = int(wz) - oz
            if abs(dx) <= int(ss.get("rx", 20)) and abs(dz) <= int(ss.get("rz", 20)):
                bx, bz = dx // 16, dz // 16
                best_solid_dy = None
                for vdx, vdy, vdz, mat, _p2 in ss.get("vox_buckets", {}).get((bx, bz), ()):
                    if vdx == dx and vdz == dz and mat not in (MAT_AIR, 5) and vdy <= 3:
                        if best_solid_dy is None or vdy > best_solid_dy:
                            best_solid_dy = vdy
                if best_solid_dy is not None:
                    return 97 + int(best_solid_dy)
        hy, _, _ = self.height_at(int(wx), int(wz))
        return int(hy)

    def _collect_spawn_structure_voxels(
        self, cx: int, cz: int, voxels: list, carve_voxels: set, scnts: list, occupied_scnt: set
    ) -> None:
        """Emit real captured official Spawn Outpost / Shadow Sanctum / Geode Sanctuary voxels, air carve & scnts."""
        ss = self._spawn_structure_for_biome()
        if ss is not None:
            ox = int(round(self.spawn_x))
            oy = 97
            oz = int(round(self.spawn_z))
            dx0, dx1 = cx - ox, (cx + 15) - ox
            dz0, dz1 = cz - oz, (cz + 15) - oz
            carve_b = ss["carve_buckets"]
            vox_b = ss["vox_buckets"]
            scnt_b = ss["scnt_buckets"]
            retheme = (self.biome not in ("highlands", "hub_outer") and ss.get("id") == "adventure_outpost")
            if retheme:
                pal = DUNGEON_BIOME_PALETTES.get(self.biome, DUNGEON_BIOME_PALETTES["highlands"])
                p2_out_map = {
                    0x72958860: (0x72 << 24) | (pal["floor"] & 0x00FFFFFF),
                    0x728B8060: (0x72 << 24) | (pal["floor_alt"] & 0x00FFFFFF),
                    0x70FFFBE9: (0x70 << 24) | (pal["wall"] & 0x00FFFFFF),
                    0x70E8DFC1: (0x70 << 24) | (pal["wall"] & 0x00FFFFFF),
                    0x71B0620F: (0x71 << 24) | (pal["trim"] & 0x00FFFFFF),
                }
            for bx in range(dx0 // 16, dx1 // 16 + 1):
                for bz in range(dz0 // 16, dz1 // 16 + 1):
                    for dx, dz, ylo, yhi in carve_b.get((bx, bz), ()):
                        lx = (ox + dx) - cx
                        lz = (oz + dz) - cz
                        if 0 <= lx < 16 and 0 <= lz < 16:
                            for dy in range(ylo, yhi + 1):
                                wy = oy + dy
                                if 4 <= wy < 256:
                                    carve_voxels.add((lx, wy, lz))
                    for dx, dy, dz, m, p2 in vox_b.get((bx, bz), ()):
                        if m in (0, 5) or (m == 59 and dy >= 15):
                            continue
                        lx = (ox + dx) - cx
                        lz = (oz + dz) - cz
                        wy = oy + dy
                        if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy < 256:
                            if retheme:
                                if m == 3:
                                    surf_t, sub_t = _biome_color(
                                        ox + dx, oz + dz, wy, 0.0, 0.0, 0.0,
                                        self.spawn_x, self.spawn_z, biome=self.biome,
                                    )
                                    m, p2 = surf_t if dy >= 0 else sub_t
                                elif m == 23 and p2 in p2_out_map:
                                    p2 = p2_out_map[p2]
                            voxels.append((lx, wy, lz, m, p2))
                    for dx, dy, dz, sd in scnt_b.get((bx, bz), ()):
                        lx = (ox + dx) - cx
                        lz = (oz + dz) - cz
                        wy = oy + dy
                        if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy < 256:
                            k = (lx, wy, lz)
                            if k not in occupied_scnt:
                                occupied_scnt.add(k)
                                scnts.append((lx, wy, lz, sd))
            if ss.get("include_beam"):
                beam_sd = self._structs.get("outpost_beam_scnt") or b""
                if beam_sd:
                    lx = ox - cx
                    lz = oz - cz
                    wy_beam = oy + 26
                    if 0 <= lx < 16 and 0 <= lz < 16 and 4 <= wy_beam < 256:
                        k = (lx, wy_beam, lz)
                        if k not in occupied_scnt:
                            occupied_scnt.add(k)
                            scnts.append((lx, wy_beam, lz, beam_sd))
            return

        # Fallback simple tower when world_structures.json.gz lacks spawn_structures
        tc = self._outpost_tower_center()
        if tc is None:
            return
        tx, tz = tc
        if tx + 4 < cx or tx - 4 > cx + 15 or tz + 4 < cz or tz - 4 > cz + 15:
            return
        pal = DUNGEON_BIOME_PALETTES.get(self.biome, DUNGEON_BIOME_PALETTES["highlands"])
        c_wall = (0x28 << 24) | (pal["wall"] & 0x00FFFFFF)
        c_trim = (0x28 << 24) | (pal["trim"] & 0x00FFFFFF)
        c_glow = (0x30 << 24) | (pal["glow"] & 0x00FFFFFF)
        c_roof = (0x28 << 24) | (pal["roof"] & 0x00FFFFFF)
        by = 97
        for dx in range(-3, 4):
            lx = (tx + dx) - cx
            if not (0 <= lx < 16):
                continue
            adx = abs(dx)
            for dz in range(-3, 4):
                lz = (tz + dz) - cz
                if not (0 <= lz < 16):
                    continue
                adz = abs(dz)
                ring = max(adx, adz)
                if ring <= 3:
                    voxels.append((lx, by, lz, MAT_COLOR, c_trim if ring == 3 else c_wall))
                if adx == 2 and adz == 2:
                    for dy in range(1, 20):
                        voxels.append((lx, by + dy, lz, MAT_COLOR, c_glow if dy == 19 else (c_trim if dy in (1, 10, 18) else c_wall)))
                if ring <= 2:
                    voxels.append((lx, by + 18, lz, MAT_COLOR, c_roof if ring == 2 else c_trim))
                if adx <= 1 and adz <= 1:
                    for dy in range(19, 28):
                        if adx == 0 and adz == 0:
                            voxels.append((lx, by + dy, lz, MAT_COLOR, c_glow if dy >= 25 else c_trim))
                        elif dy == 23:
                            voxels.append((lx, by + dy, lz, MAT_COLOR, c_roof))
        beam_sd = self._structs.get("outpost_beam_scnt") or b""
        if beam_sd:
            lx = tx - cx
            lz = tz - cz
            if 0 <= lx < 16 and 0 <= lz < 16:
                k = (lx, by + 28, lz)
                if k not in occupied_scnt:
                    occupied_scnt.add(k)
                    scnts.append((lx, by + 28, lz, beam_sd))

    def _collect_cornerstone_voxels(
        self, cx: int, cz: int, voxels: list, carve_voxels: set
    ) -> None:
        """Emit 16x16 Cornerstone plot foundation pads & signpost pillar clipped to chunk [cx..cx+15] x [cz..cz+15]."""
        if self.biome in ("hub_outer", "club", "shadow"):
            return
        cgx_min = (cx - 8) // CORNERSTONE_GRID
        cgx_max = (cx + 23) // CORNERSTONE_GRID
        cgz_min = (cz - 8) // CORNERSTONE_GRID
        cgz_max = (cz + 23) // CORNERSTONE_GRID
        for cgx in range(cgx_min, cgx_max + 1):
            for cgz in range(cgz_min, cgz_max + 1):
                cs = self._cornerstone_in_cell(cgx, cgz)
                if cs is None:
                    continue
                cs_x, cs_y, cs_z = cs
                if cs_x + 7 < cx or cs_x - 8 > cx + 15 or cs_z + 7 < cz or cs_z - 8 > cz + 15:
                    continue
                x_lo = max(cx, cs_x - 8)
                x_hi = min(cx + 15, cs_x + 7)
                z_lo = max(cz, cs_z - 8)
                z_hi = min(cz + 15, cs_z + 7)
                for wx in range(x_lo, x_hi + 1):
                    dx = wx - cs_x
                    lx = wx - cx
                    for wz in range(z_lo, z_hi + 1):
                        dz = wz - cs_z
                        lz = wz - cz
                        is_border = (dx in (-8, 7) or dz in (-8, 7))
                        is_corner = (dx in (-8, 7) and dz in (-8, 7))
                        for uy in (cs_y - 2, cs_y - 1):
                            if uy >= 4:
                                voxels.append((lx, uy, lz, MAT_STONE, P2_STONE_DEEP))
                        if is_corner:
                            voxels.append((lx, cs_y, lz, MAT_COLOR, 0x28D4AF37))
                        elif is_border:
                            col_b = 0x286B7482 if ((dx + dz) & 1) == 0 else 0x284D5561
                            voxels.append((lx, cs_y, lz, MAT_COLOR, col_b))
                        else:
                            voxels.append((lx, cs_y, lz, MAT_STONE, P2_ZERO))
                        for ay in range(cs_y + 1, cs_y + 6):
                            if ay < 255:
                                carve_voxels.add((lx, ay, lz))

    def _collect_features(
        self, cx: int, cz: int, h_map, temp_map, humid_map,
        eff_biomes=None, chunk_dngs=None, cap_border_min_dist: float = 999.0,
    ):
        """Return deterministic structures (dungeons, outpost tower, cornerstones, official e_* landmarks) + air carve + safe scnt."""
        voxels = []       # list of (lx, wy, lz, mat, p2)
        carve_voxels = set()  # set of (lx, wy, lz) to carve to MAT_AIR
        scnts = []        # list of (lx, wy, lz, sdata_bytes)
        occupied_scnt = set()

        # 0. Captured Spawn Outpost / Sanctum near spawn + Multi-Floor Captured/Modular Biome Dungeons + 16x16 Cornerstones
        self._collect_spawn_structure_voxels(cx, cz, voxels, carve_voxels, scnts, occupied_scnt)
        allow_seam_structures = (cap_border_min_dist > 32.0)
        if allow_seam_structures:
            self._collect_dungeon_voxels(cx, cz, voxels, carve_voxels, scnts, occupied_scnt)
            self._collect_cornerstone_voxels(cx, cz, voxels, carve_voxels)

        # 1. Macro 24x24 grid placement of baked official e_*.blueprint biome landmarks (rotation-aware bucket query)
        cell_min_x = (cx - 40) // 24
        cell_max_x = (cx + 55) // 24
        cell_min_z = (cz - 40) // 24
        cell_max_z = (cz + 55) // 24
        local_sea = self.local_sea_level()
        b = self.biome
        if allow_seam_structures:
            for gx in range(cell_min_x, cell_max_x + 1):
                for gz in range(cell_min_z, cell_max_z + 1):
                    ox, oz, rot, lm = self._landmark_for_cell(gx, gz)
                    if lm is None:
                        continue
                    lm_rx = int(lm["rz"] if (rot & 1) else lm["rx"])
                    lm_rz = int(lm["rx"] if (rot & 1) else lm["rz"])
                    if ox + lm_rx + 1 < cx or ox - (lm_rx + 1) > cx + 15:
                        continue
                    if oz + lm_rz + 1 < cz or oz - (lm_rz + 1) > cz + 15:
                        continue

                    lm_r = max(lm_rx, lm_rz)
                    sdist2 = (ox - self.spawn_x) ** 2 + (oz - self.spawn_z) ** 2
                    if sdist2 < (24.0 + lm_r) ** 2:
                        continue
                    if b == "hub_outer" and (-96 <= ox <= 224 and -128 <= oz <= 240):
                        continue
                    if b == "club" and sdist2 < (26.0 + lm_r) ** 2:
                        continue
                    if b == "shadow" and sdist2 < (24.0 + lm_r) ** 2:
                        continue
                    odng = self._nearest_dungeon(ox, oz)
                    if odng is not None and (
                        abs(ox - odng["cx"]) <= int(odng.get("rx", DUNGEON_RADIUS)) + lm_r + 6
                        and abs(oz - odng["cz"]) <= int(odng.get("rz", DUNGEON_RADIUS)) + lm_r + 6
                    ):
                        continue
                    ocs = self._nearest_cornerstone(ox, oz)
                    if ocs is not None and abs(ox - ocs[0]) <= 11 + lm_r and abs(oz - ocs[2]) <= 11 + lm_r:
                        continue
                    _, raw_base_y, _, _, _ = self._raw_col_at(ox, oz)
                    if raw_base_y < 0 or raw_base_y <= local_sea + 1:
                        continue
                    base_y, _, _ = self.height_at(ox, oz)
                    if base_y <= local_sea + 1:
                        continue

                    # Query ONLY template buckets intersecting [cx..cx+15] x [cz..cz+15]
                    rx0, rx1 = cx - ox, (cx + 15) - ox
                    rz0, rz1 = cz - oz, (cz + 15) - oz
                    c_pts = (
                        _rot_inv_dx_dz(rx0, rz0, rot),
                        _rot_inv_dx_dz(rx1, rz0, rot),
                        _rot_inv_dx_dz(rx0, rz1, rot),
                        _rot_inv_dx_dz(rx1, rz1, rot),
                    )
                    dx_lo = min(p[0] for p in c_pts)
                    dx_hi = max(p[0] for p in c_pts)
                    dz_lo = min(p[1] for p in c_pts)
                    dz_hi = max(p[1] for p in c_pts)
                    vb = lm["vox_buckets"]
                    for bx in range(dx_lo // 16, dx_hi // 16 + 1):
                        for bz in range(dz_lo // 16, dz_hi // 16 + 1):
                            for dx_l, dy_l, dz_l, fm, fp2 in vb.get((bx, bz), ()):
                                rx_w, rz_w = _rot_dx_dz(dx_l, dz_l, rot)
                                lx = (ox + rx_w) - cx
                                lz = (oz + rz_w) - cz
                                if 0 <= lx < 16 and 0 <= lz < 16:
                                    wy = base_y + 1 + dy_l
                                    if 4 <= wy < 256:
                                        voxels.append((lx, wy, lz, fm, fp2))

        # 2. Ground scnt surface flora & captured 461 biome torches/deco
        flora_pool = self._corpus.get("flora_scnt") or []
        deco_fallback = self._corpus.get("deco_scnt") or []
        deco_by_biome = self._structs.get("deco") or {}
        torch_by_biome = self._structs.get("torches") or {}
        ss = self._spawn_structure_for_biome()
        ss_ox = int(round(self.spawn_x))
        ss_oz = int(round(self.spawn_z))
        ss_rx = int(ss["rx"]) + 2 if ss is not None else 0
        ss_rz = int(ss["rz"]) + 2 if ss is not None else 0
        vox_occupied = {(lx, wy, lz) for lx, wy, lz, _, _ in voxels}
        chunk_cs = self._nearest_cornerstone(cx + 8, cz + 8)
        local_dngs = (
            [d for d in chunk_dngs if abs((cx + 8) - d["cx"]) <= int(d.get("rx", DUNGEON_RADIUS)) + 14 and abs((cz + 8) - d["cz"]) <= int(d.get("rz", DUNGEON_RADIUS)) + 14]
            if chunk_dngs is not None
            else self.get_dungeon_sites_near(cx + 8.0, cz + 8.0, radius=36.0)
        )
        if flora_pool or deco_fallback or deco_by_biome or torch_by_biome:
            for lz in range(0, 16, 2):
                wz = cz + lz
                row_off = lz * 16
                for lx in range(0, 16, 2):
                    wx = cx + lx
                    idx2 = row_off + lx
                    h = h_map[idx2]
                    if h <= max(1, local_sea) or h >= 122:
                        continue
                    if ss is not None and abs(wx - ss_ox) <= ss_rx and abs(wz - ss_oz) <= ss_rz:
                        continue
                    if chunk_cs is not None and (chunk_cs[0] - 8 <= wx <= chunk_cs[0] + 7 and chunk_cs[2] - 8 <= wz <= chunk_cs[2] + 7):
                        continue
                    in_dng_f = False
                    for dd_s in local_dngs:
                        if (
                            abs(wx - dd_s["cx"]) <= int(dd_s.get("rx", DUNGEON_RADIUS)) + 4
                            and abs(wz - dd_s["cz"]) <= int(dd_s.get("rz", DUNGEON_RADIUS)) + 4
                        ):
                            in_dng_f = True
                            break
                    if in_dng_f:
                        continue
                    wy = h + 1
                    key = (lx, wy, lz)
                    if key in occupied_scnt or key in vox_occupied or key in carve_voxels:
                        continue
                    pdx = wx - (self.spawn_x + 3.0)
                    pdz = wz - self.spawn_z
                    pdist2 = pdx * pdx + pdz * pdz
                    col_b = b if pdist2 < 120.0 * 120.0 else (eff_biomes[idx2] if eff_biomes is not None else self.effective_biome_at(wx, wz))
                    b_deco = deco_by_biome.get(col_b) or deco_fallback
                    b_torches = torch_by_biome.get(col_b) or []
                    if ss is None and 8.5 * 8.5 <= pdist2 <= 10.2 * 10.2 and (b_torches or b_deco) and h == 97:
                        rh = _hash2d(wx, wz, self.seed + 1303)
                        if rh > 0.68:
                            pool = b_torches or b_deco
                            sd = pool[abs(wx * 13 + wz * 7) % len(pool)]
                            occupied_scnt.add(key)
                            scnts.append((lx, wy, lz, sd))
                        continue
                    if pdist2 < 12.0 * 12.0:
                        continue
                    rh = _hash2d(wx, wz, self.seed + 1409)
                    non_foliage = col_b in ("shadow", "geode", "neoncity", "dragonfire")
                    if rh > 0.84:
                        if not non_foliage and flora_pool:
                            sd = flora_pool[int(abs(rh * 9973)) % len(flora_pool)]
                            occupied_scnt.add(key)
                            scnts.append((lx, wy, lz, sd))
                        elif non_foliage and (b_deco or b_torches):
                            pool = b_deco or b_torches
                            sd = pool[int(abs(rh * 9973)) % len(pool)]
                            occupied_scnt.add(key)
                            scnts.append((lx, wy, lz, sd))
                    elif rh < -0.92 and (b_deco or b_torches):
                        pool = b_torches if (b_torches and (int(abs(rh * 997)) & 3) == 0) else (b_deco or b_torches)
                        sd = pool[int(abs(rh * 9949)) % len(pool)]
                        occupied_scnt.add(key)
                        scnts.append((lx, wy, lz, sd))

        if allow_seam_structures:
            self._append_corpus_stamps(
                cx, cz, h_map, local_sea, eff_biomes,
                ss, ss_ox, ss_oz, ss_rx, ss_rz, chunk_cs, local_dngs,
                voxels, carve_voxels, occupied_scnt, scnts,
            )
            self._append_ore_veins(
                cx, cz, h_map, local_sea, eff_biomes,
                ss, ss_ox, ss_oz, ss_rx, ss_rz, chunk_cs, local_dngs,
                voxels, carve_voxels, occupied_scnt,
            )

        return voxels, carve_voxels, scnts

    def _append_corpus_stamps(
        self, cx: int, cz: int, h_map, local_sea: int, eff_biomes,
        ss, ss_ox: int, ss_oz: int, ss_rx: int, ss_rz: int,
        chunk_cs, local_dngs: list,
        voxels: list, carve_voxels: set, occupied_scnt: set, scnts: list,
    ) -> None:
        """Emit grounded terrain_corpus.json.gz voxel stamps on dry obstacle-free 32x32 micro-cells."""
        if self.biome in ("hub_outer", "club"):
            return
        stamps_by_cat = (self._corpus or {}).get("stamps_by_cat") or {}
        if not stamps_by_cat:
            return
        cn_mode = (os.environ.get("TROVE_COMP40_FORMAT", "1044") != "461")
        vox_occ = {(lx, wy, lz) for lx, wy, lz, _, _ in voxels}
        gx0 = (cx >> 5) - 1
        gx1 = (cx >> 5) + 1
        gz0 = (cz >> 5) - 1
        gz1 = (cz >> 5) + 1
        for gx in range(gx0, gx1 + 1):
            for gz in range(gz0, gz1 + 1):
                sh = ((gx * 73856093) ^ (gz * 19349663) ^ (self.seed * 2654435761)) & 0x7FFFFFFF
                if (sh % 13) >= 5:
                    continue
                sx = gx * 32 + 6 + ((sh >> 4) % 20)
                sz = gz * 32 + 6 + ((sh >> 10) % 20)
                if sx + 16 < cx or sx - 16 > cx + 15 or sz + 16 < cz or sz - 16 > cz + 15:
                    continue
                if ((sx - self.spawn_x) ** 2 + (sz - self.spawn_z) ** 2) < 18.0 * 18.0:
                    continue
                if ss is not None and abs(sx - ss_ox) <= ss_rx + 8 and abs(sz - ss_oz) <= ss_rz + 8:
                    continue
                if chunk_cs is not None and abs(sx - chunk_cs[0]) <= 12 and abs(sz - chunk_cs[2]) <= 12:
                    continue
                in_dng = False
                for dd_s in local_dngs:
                    if (
                        abs(sx - dd_s["cx"]) <= int(dd_s.get("rx", DUNGEON_RADIUS)) + 8
                        and abs(sz - dd_s["cz"]) <= int(dd_s.get("rz", DUNGEON_RADIUS)) + 8
                    ):
                        in_dng = True
                        break
                if in_dng or self.is_feature_obstacle(sx, sz):
                    continue
                # Also avoid overlapping 24x24 macro landmarks
                near_lm = False
                lgx0, lgz0 = sx // 24, sz // 24
                for lgx in range(lgx0 - 1, lgx0 + 2):
                    for lgz in range(lgz0 - 1, lgz0 + 2):
                        lox, loz, _, llm = self._landmark_for_cell(lgx, lgz)
                        if llm is not None:
                            lm_rad = max(int(llm.get("rx", 6)), int(llm.get("rz", 6))) + 5
                            if abs(sx - lox) <= lm_rad and abs(sz - loz) <= lm_rad:
                                near_lm = True
                                break
                    if near_lm:
                        break
                if near_lm:
                    continue

                base_y = int(self._raw_height_at(sx, sz)[0])
                if base_y <= local_sea + 1 or base_y >= 122:
                    continue
                c_hs = [
                    base_y,
                    int(self._raw_height_at(sx - 5, sz - 5)[0]),
                    int(self._raw_height_at(sx + 5, sz - 5)[0]),
                    int(self._raw_height_at(sx - 5, sz + 5)[0]),
                    int(self._raw_height_at(sx + 5, sz + 5)[0]),
                ]
                if max(c_hs) - min(c_hs) > 5:
                    continue

                col_b = self.effective_biome_at(sx, sz)
                if col_b in ("geode", "shadow", "neoncity"):
                    cat_order = ("crystal", "ruin_or_rock", "outpost", "detail")
                elif col_b in ("highlands", "faeforest", "jurassic", "tundra", "spires"):
                    cat_order = ("tree", "ruin_or_rock", "outpost", "detail")
                else:
                    cat_order = ("outpost", "ruin_or_rock", "detail", "crystal")
                cat_pick = cat_order[(sh >> 14) % len(cat_order)]
                pool = stamps_by_cat.get(cat_pick)
                if not pool:
                    for alt_c in cat_order:
                        if stamps_by_cat.get(alt_c):
                            pool = stamps_by_cat[alt_c]
                            break
                if not pool:
                    continue
                st = pool[(sh >> 20) % len(pool)]
                rot = (sh >> 18) & 3

                for dx_l, dy_l, dz_l, m_raw, p2_raw in st["voxels"]:
                    rx_w, rz_w = _rot_dx_dz(dx_l, dz_l, rot)
                    wx = sx + rx_w
                    wz = sz + rz_w
                    if not (cx <= wx < cx + 16 and cz <= wz < cz + 16):
                        continue
                    wy = base_y + 1 + dy_l
                    if not (2 <= wy < 252):
                        continue
                    lx = wx - cx
                    lz = wz - cz
                    m = int(m_raw)
                    p2 = int(p2_raw)
                    if cn_mode and m in _CN1044_UNSUPPORTED_MATS:
                        m = MAT_COLOR if p2 != 0 else MAT_STONE
                    k = (lx, wy, lz)
                    if k not in vox_occ and k not in carve_voxels:
                        voxels.append((lx, wy, lz, m, p2))
                        vox_occ.add(k)
                    if dy_l == 0:
                        col_h = int(h_map[(lz << 4) + lx])
                        if 0 < (base_y - col_h) <= 3:
                            for sy in range(col_h + 1, base_y + 1):
                                if 2 <= sy < 252:
                                    sk = (lx, sy, lz)
                                    if sk not in vox_occ and sk not in carve_voxels:
                                        voxels.append((lx, sy, lz, m, p2))
                                        vox_occ.add(sk)

                for dx_s, dy_s, dz_s, sd in st.get("scnts", ()):
                    rx_s, rz_s = _rot_dx_dz(dx_s, dz_s, rot)
                    wx_s = sx + rx_s
                    wz_s = sz + rz_s
                    if not (cx <= wx_s < cx + 16 and cz <= wz_s < cz + 16):
                        continue
                    wy_s = base_y + 1 + dy_s
                    if not (2 <= wy_s < 252):
                        continue
                    k_s = (wx_s - cx, wy_s, wz_s - cz)
                    if k_s not in occupied_scnt and k_s not in carve_voxels:
                        occupied_scnt.add(k_s)
                        scnts.append((k_s[0], k_s[1], k_s[2], sd))

        return voxels, carve_voxels, scnts

    def _append_ore_veins(
        self, cx: int, cz: int, h_map, local_sea: int, eff_biomes,
        ss, ss_ox: int, ss_oz: int, ss_rx: int, ss_rz: int,
        chunk_cs, local_dngs: list,
        voxels: list, carve_voxels: set, occupied_scnt: set,
    ) -> None:
        """Scatter natural surface & cliffside MAT_ORE veins across outdoor adventure terrain."""
        if self.biome in ("hub_outer", "club"):
            return
        existing_vox = {(lx, wy, lz) for lx, wy, lz, _, _ in voxels}
        cluster_offsets = (
            (0, 0, 0), (0, -1, 0), (1, 0, 0), (0, 0, 1),
            (0, 1, 0), (-1, 0, 0), (1, -1, 0),
        )
        for slot_i in range(2):
            h_gate = _hash2d(cx + slot_i * 37, cz + slot_i * 59, self.seed + 9173)
            thr = 0.15 if slot_i == 0 else 0.58
            if h_gate <= thr:
                continue
            hx = _hash2d(cx + slot_i * 71, cz + slot_i * 19, self.seed + 9281)
            hz = _hash2d(cx + slot_i * 29, cz + slot_i * 83, self.seed + 9397)
            lx0 = 1 + (abs(int(round(hx * 100003))) % 14)
            lz0 = 1 + (abs(int(round(hz * 100033))) % 14)
            wx0 = cx + lx0
            wz0 = cz + lz0
            if (wx0 - self.spawn_x) ** 2 + (wz0 - self.spawn_z) ** 2 < 24.0 * 24.0:
                continue
            if ss is not None and abs(wx0 - ss_ox) <= ss_rx + 2 and abs(wz0 - ss_oz) <= ss_rz + 2:
                continue
            if chunk_cs is not None and (chunk_cs[0] - 9 <= wx0 <= chunk_cs[0] + 8 and chunk_cs[2] - 9 <= wz0 <= chunk_cs[2] + 8):
                continue
            in_dng = False
            for dd_s in local_dngs:
                if (
                    abs(wx0 - dd_s["cx"]) <= int(dd_s.get("rx", DUNGEON_RADIUS)) + 6
                    and abs(wz0 - dd_s["cz"]) <= int(dd_s.get("rz", DUNGEON_RADIUS)) + 6
                ):
                    in_dng = True
                    break
            if in_dng:
                continue
            idx2 = (lz0 << 4) + lx0
            h0 = h_map[idx2]
            if h0 <= max(4, local_sea) or h0 >= 132:
                continue
            col_b = eff_biomes[idx2] if eff_biomes is not None else self.effective_biome_at(wx0, wz0)
            r01 = (abs(hx) + abs(hz)) * 0.5
            if col_b in ("highlands", "spires") and h0 >= 108 and h_gate > 0.72:
                ore_p2 = ORE_P2_SKY
            else:
                ore_p2 = _pick_biome_ore_p2(col_b, r01)
            max_cnt = 4 + (abs(int(round(h_gate * 997))) % 4)
            placed = 0
            for dx, dy, dz in cluster_offsets:
                if placed >= max_cnt:
                    break
                lx = lx0 + dx
                lz = lz0 + dz
                if not (0 <= lx < 16 and 0 <= lz < 16):
                    continue
                col_h = h_map[(lz << 4) + lx]
                if col_h <= max(4, local_sea):
                    continue
                wy = h0 + dy
                if wy < 4 or wy > min(252, col_h + 1):
                    continue
                k = (lx, wy, lz)
                if k in carve_voxels or k in occupied_scnt or k in existing_vox:
                    continue
                voxels.append((lx, wy, lz, MAT_ORE, ore_p2))
                existing_vox.add(k)
                placed += 1

    def _carve_caves_in_subchunk(
        self, cx: int, y_lo: int, cz: int, h_map, local_sea: int, p1, p2
    ) -> bool:
        """Carve winding 3D worm tunnels in underground strata Y=16..79; returns True if any block was carved."""
        seed = self.seed
        # Fast 3x3x3 coarse probe (step=8, only 27 evaluations) -> skips ~65% of solid subchunks quickly
        s_cave = seed + 6101
        s_cave2 = seed + 6203
        c_n1 = []
        c_n2 = []
        for gy in (0, 8, 16):
            wy = y_lo + gy
            fy1 = wy * 0.085
            fy2 = wy * 0.10
            for gz in (0, 8, 16):
                wz = cz + gz
                fz1 = wz * 0.055
                fz2 = wz * 0.072 - 9.3
                for gx in (0, 8, 16):
                    wx = cx + gx
                    c_n1.append(_value_noise3d(wx * 0.055, fy1, fz1, s_cave))
                    c_n2.append(_value_noise3d(wx * 0.072 + 13.7, fy2, fz2, s_cave2))

        may_hit = False
        for cy_i in (0, 1):
            y0 = cy_i * 9
            for cz_i in (0, 1):
                z0 = cz_i * 3
                for cx_i in (0, 1):
                    b_i = y0 + z0 + cx_i
                    oct_i = (b_i, b_i + 1, b_i + 3, b_i + 4, b_i + 9, b_i + 10, b_i + 12, b_i + 13)
                    v1_l = [c_n1[k] for k in oct_i]
                    if min(v1_l) <= 0.28 and max(v1_l) >= -0.28:
                        v2_l = [c_n2[k] for k in oct_i]
                        if min(v2_l) <= 0.28 and max(v2_l) >= -0.28:
                            may_hit = True
                            break
                if may_hit:
                    break
            if may_hit:
                break
        if not may_hit:
            return False

        # Expand 5x5x5 lattice (reusing the 27 values we just computed!)
        n1_vals = [0.0] * 125
        n2_vals = [0.0] * 125
        for gy_i in range(5):
            wy = y_lo + gy_i * 4
            fy1 = wy * 0.085
            fy2 = wy * 0.10
            row_y = gy_i * 25
            even_y = (gy_i & 1) == 0
            for gz_i in range(5):
                wz = cz + gz_i * 4
                fz1 = wz * 0.055
                fz2 = wz * 0.072 - 9.3
                row_yz = row_y + gz_i * 5
                even_yz = even_y and ((gz_i & 1) == 0)
                for gx_i in range(5):
                    idx125 = row_yz + gx_i
                    if even_yz and ((gx_i & 1) == 0):
                        idx27 = (gy_i >> 1) * 9 + (gz_i >> 1) * 3 + (gx_i >> 1)
                        n1_vals[idx125] = c_n1[idx27]
                        n2_vals[idx125] = c_n2[idx27]
                    else:
                        wx = cx + gx_i * 4
                        n1_vals[idx125] = _value_noise3d(wx * 0.055, fy1, fz1, s_cave)
                        n2_vals[idx125] = _value_noise3d(wx * 0.072 + 13.7, fy2, fz2, s_cave2)

        active_cells = []
        for cy_i in range(4):
            y0 = cy_i * 25
            for cz_i in range(4):
                z0 = cz_i * 5
                for cx_i in range(4):
                    base_i = y0 + z0 + cx_i
                    idxs = (
                        base_i, base_i + 1, base_i + 5, base_i + 6,
                        base_i + 25, base_i + 26, base_i + 30, base_i + 31,
                    )
                    mn1 = min(n1_vals[k] for k in idxs)
                    mx1 = max(n1_vals[k] for k in idxs)
                    if mn1 > 0.14 or mx1 < -0.14:
                        continue
                    mn2 = min(n2_vals[k] for k in idxs)
                    mx2 = max(n2_vals[k] for k in idxs)
                    if mn2 > 0.15 or mx2 < -0.15:
                        continue
                    active_cells.append((cx_i, cy_i, cz_i, idxs))

        if not active_cells:
            return False

        carved = False
        inv4 = 0.25
        for cx_i, cy_i, cz_i, idxs in active_cells:
            c000, c100, c010, c110, c001, c101, c011, c111 = (n1_vals[k] for k in idxs)
            d000, d100, d010, d110, d001, d101, d011, d111 = (n2_vals[k] for k in idxs)
            bx0, by0, bz0 = cx_i * 4, cy_i * 4, cz_i * 4
            for dy in range(4):
                wy = y_lo + by0 + dy
                if wy < 8:
                    continue
                ty = dy * inv4
                sy = 1.0 - ty
                n1_y00 = c000 * sy + c001 * ty
                n1_y10 = c100 * sy + c101 * ty
                n1_y01 = c010 * sy + c011 * ty
                n1_y11 = c110 * sy + c111 * ty
                n2_y00 = d000 * sy + d001 * ty
                n2_y10 = d100 * sy + d101 * ty
                n2_y01 = d010 * sy + d011 * ty
                n2_y11 = d110 * sy + d111 * ty
                ly_off = (by0 + dy) << 8
                for dz in range(4):
                    lz = bz0 + dz
                    tz = dz * inv4
                    sz = 1.0 - tz
                    a0 = n1_y00 * sz + n1_y01 * tz
                    a1 = n1_y10 * sz + n1_y11 * tz
                    b0 = n2_y00 * sz + n2_y01 * tz
                    b1 = n2_y10 * sz + n2_y11 * tz
                    xz_row = (lz << 4) + bx0
                    row16 = lz << 4
                    for dx in range(4):
                        lx = bx0 + dx
                        col_h = h_map[row16 + lx]
                        if wy >= min(col_h - 4, local_sea - 4):
                            continue
                        tx = dx * inv4
                        v1 = a0 + (a1 - a0) * tx
                        if -0.13 < v1 < 0.13:
                            v2 = b0 + (b1 - b0) * tx
                            if -0.14 < v2 < 0.14:
                                v_idx = ly_off + xz_row + dx
                                p1[v_idx] = 0
                                p2[v_idx] = 0
                                carved = True
                                if by0 + dy >= 1 and _hash3d(cx + lx, wy, cz + lz, seed + 6337) > 0.89:
                                    below_idx = v_idx - 256
                                    if p1[below_idx] == MAT_STONE:
                                        p1[below_idx] = MAT_CRYSTAL_STONE
                                        p2[below_idx] = 0
                                elif by0 + dy >= 1 and _hash3d(cx + lx, wy, cz + lz, seed + 6449) > 0.82:
                                    cave_p2 = _pick_biome_ore_p2(
                                        self.biome,
                                        (_hash3d(cx + lx, wy, cz + lz, seed + 6551) + 1.0) * 0.5,
                                    )
                                    below_idx = v_idx - 256
                                    if p1[below_idx] == MAT_STONE:
                                        p1[below_idx] = MAT_ORE
                                        p2[below_idx] = cave_p2
                                    if lx + 1 < 16 and p1[below_idx + 1] == MAT_STONE:
                                        p1[below_idx + 1] = MAT_ORE
                                        p2[below_idx + 1] = cave_p2
                                    if by0 + dy >= 2 and p1[below_idx - 256] == MAT_STONE:
                                        p1[below_idx - 256] = MAT_ORE
                                        p2[below_idx - 256] = cave_p2
        return carved

    def _compute_subchunk_lighting(
        self, sub_i: int, y_lo: int, sky_top, p1, p2, p3, sub_scnts,
        has_interior_cavity: bool, has_glow_mats: bool
    ) -> None:
        """Populate authentic 0..15 skylight + torch/emissive block halo lighting for air voxels."""
        if not has_interior_cavity and not sub_scnts and not has_glow_mats:
            return

        queue = deque()
        has_shadowed_air = False
        for idx2 in range(256):
            st_y = sky_top[idx2]
            if y_lo > st_y:
                continue
            max_ly = min(15, st_y - y_lo)
            lz = idx2 >> 4
            lx = idx2 & 15
            xz = (lz << 4) + lx
            for ly in range(max_ly + 1):
                v_idx = (ly << 8) + xz
                if p1[v_idx] == 0:
                    p3[v_idx] = 0
                    has_shadowed_air = True
                    wy = y_lo + ly
                    if (
                        (lx > 0 and wy > sky_top[idx2 - 1])
                        or (lx < 15 and wy > sky_top[idx2 + 1])
                        or (lz > 0 and wy > sky_top[idx2 - 16])
                        or (lz < 15 and wy > sky_top[idx2 + 16])
                    ):
                        p3[v_idx] = 13
                        queue.append((v_idx, 13))
            if max_ly < 15:
                v_top = ((max_ly + 1) << 8) + xz
                if p1[v_top] == 0:
                    queue.append((v_top, 15))

        if not has_shadowed_air and not has_glow_mats and not sub_scnts:
            return

        if sub_scnts:
            for lx, ly, lz, sd in sub_scnts:
                if _is_emissive_scnt(sd):
                    v_idx = (ly << 8) + (lz << 4) + lx
                    if p1[v_idx] == 0 and p3[v_idx] < 14:
                        p3[v_idx] = 14
                        queue.append((v_idx, 14))

        if has_glow_mats:
            for v_idx in range(4096):
                m = p1[v_idx]
                if m and (m == MAT_CRYSTAL_STONE or ((p2[v_idx] >> 24) in (0x30, 0x31, 0x38))):
                    ly = v_idx >> 8
                    lz = (v_idx >> 4) & 15
                    lx = v_idx & 15
                    if lx < 15 and p1[v_idx + 1] == 0 and p3[v_idx + 1] < 13:
                        p3[v_idx + 1] = 13
                        queue.append((v_idx + 1, 13))
                    if lx > 0 and p1[v_idx - 1] == 0 and p3[v_idx - 1] < 13:
                        p3[v_idx - 1] = 13
                        queue.append((v_idx - 1, 13))
                    if lz < 15 and p1[v_idx + 16] == 0 and p3[v_idx + 16] < 13:
                        p3[v_idx + 16] = 13
                        queue.append((v_idx + 16, 13))
                    if lz > 0 and p1[v_idx - 16] == 0 and p3[v_idx - 16] < 13:
                        p3[v_idx - 16] = 13
                        queue.append((v_idx - 16, 13))
                    if ly < 15 and p1[v_idx + 256] == 0 and p3[v_idx + 256] < 13:
                        p3[v_idx + 256] = 13
                        queue.append((v_idx + 256, 13))
                    if ly > 0 and p1[v_idx - 256] == 0 and p3[v_idx - 256] < 13:
                        p3[v_idx - 256] = 13
                        queue.append((v_idx - 256, 13))

        while queue:
            cur_idx, cur_lvl = queue.popleft()
            nxt_lvl = cur_lvl - 2
            if nxt_lvl <= 1:
                continue
            ly = cur_idx >> 8
            lz = (cur_idx >> 4) & 15
            lx = cur_idx & 15
            if lx < 15:
                nb = cur_idx + 1
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))
            if lx > 0:
                nb = cur_idx - 1
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))
            if lz < 15:
                nb = cur_idx + 16
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))
            if lz > 0:
                nb = cur_idx - 16
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))
            if ly < 15:
                nb = cur_idx + 256
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))
            if ly > 0:
                nb = cur_idx - 256
                if p1[nb] == 0 and p3[nb] < nxt_lvl:
                    p3[nb] = nxt_lvl
                    queue.append((nb, nxt_lvl))

    def generate_kiwid_v23(self, cx: int, cz: int) -> bytes:
        """Generate a complete kiwid v23 binary chunk with caves, dungeons, blueprints & 0..15 lighting."""
        raw_yb, raw_h, temp_map, humid_map, eff_biomes, min_h_raw, max_h_raw, min_yb_raw, raw_det = self._get_raw_chunk_columns(cx, cz)
        y_bot_map = list(raw_yb)
        h_map = list(raw_h)
        cc_self = getattr(self, "_chunk_cache", None)
        cap_border_min_dist = 999.0
        cap_dists = [999.0] * 256
        if cc_self is not None and cc_self.captured_chunks and self.world_type != "floating_skylands":
            _ret_dist = cc_self.blend_chunk_heights(cx, cz, h_map, dist_out=cap_dists)
            cap_border_min_dist = float(_ret_dist) if _ret_dist is not None else 999.0
        surf_m = [MAT_GRASS] * 256
        surf_p2 = [P2_GRASS_DIRT] * 256
        sub_m = [MAT_DIRT] * 256
        sub_p2 = [P2_DIRT_LIVE] * 256

        min_solid_top = 255
        max_occ_top = -1
        has_void_cols = False
        dry_col_count = 0
        local_sea = self.local_sea_level()
        chunk_dngs = self.get_dungeon_sites_near(cx + 8.0, cz + 8.0, radius=104.0)

        def _dng_is_clear_of_captured(d_item: dict) -> bool:
            if cc_self is None or not cc_self.captured_chunks:
                return True
            dc_x = int(d_item["cx"]) >> 4
            dc_z = int(d_item["cz"]) >> 4
            for ox_c in range(-3, 4):
                for oz_c in range(-3, 4):
                    if cc_self.has_captured_chunk((dc_x + ox_c) << 4, (dc_z + oz_c) << 4):
                        return False
            return True

        pad_dngs = [
            d for d in chunk_dngs
            if abs((cx + 8) - d["cx"]) <= int(d.get("rx", DUNGEON_RADIUS)) + 30
            and abs((cz + 8) - d["cz"]) <= int(d.get("rz", DUNGEON_RADIUS)) + 30
            and _dng_is_clear_of_captured(d)
        ]
        sp_x3 = self.spawn_x + 3.0
        sp_z = self.spawn_z
        sp_b = self.biome
        is_sky = (self.world_type == "floating_skylands")

        for lz in range(16):
            wz = cz + lz
            row_off = lz * 16
            pdz = wz - sp_z
            pdz2 = pdz * pdz
            for lx in range(16):
                wx = cx + lx
                idx2 = row_off + lx
                h = h_map[idx2]
                yb = y_bot_map[idx2]
                if pad_dngs:
                    col_d = cap_dists[idx2]
                    if col_d <= 12.0:
                        cap_fade = 0.0
                    elif col_d < 36.0:
                        t_cf = (col_d - 12.0) / 24.0
                        cap_fade = t_cf * t_cf * (3.0 - 2.0 * t_cf)
                    else:
                        cap_fade = 1.0
                    if cap_fade > 0.0:
                        h_orig = h
                        for dng in pad_dngs:
                            if is_sky:
                                r_core = float(max(int(dng.get("rx", DUNGEON_RADIUS)), int(dng.get("rz", DUNGEON_RADIUS)))) + 4.0
                                rim_w = 1.0 + 0.10 * raw_det[idx2]
                                r_skirt = (r_core + 16.0) * rim_w
                                r_d = math.hypot(wx - dng["cx"], wz - dng["cz"])
                                if r_d <= r_core:
                                    h = dng["cy"]
                                    yb = max(18, min(yb if yb > 0 else 999, h - 22))
                                    break
                                if r_d < r_skirt:
                                    u = (r_d - r_core) / max(1.0, r_skirt - r_core)
                                    su = u * u * (3.0 - 2.0 * u)
                                    if h >= 0:
                                        h = max(24, min(230, int(round(dng["cy"] * (1.0 - su) + h * su))))
                                        thk = int(round(22.0 * (1.0 - su) + 6.0 * su))
                                        yb = max(18, min(yb if yb > 0 else 999, h - thk))
                                    else:
                                        h = max(24, min(230, int(round(dng["cy"] - 5.0 * su))))
                                        thk = max(2, int(round(22.0 * ((1.0 - u) ** 0.78))))
                                        yb = max(18, h - thk)
                                    break
                                continue
                            ex_pos = max(0, abs(wx - dng["cx"]) - int(dng.get("rx", DUNGEON_RADIUS)))
                            ez_pos = max(0, abs(wz - dng["cz"]) - int(dng.get("rz", DUNGEON_RADIUS)))
                            over_e = math.hypot(ex_pos, ez_pos)
                            if over_e <= 1.5:
                                h = max(6, min(230, int(round(h_orig * (1.0 - cap_fade) + dng["cy"] * cap_fade)))) if (cap_fade < 0.999 and h_orig >= 0) else dng["cy"]
                                break
                            if over_e <= 13.5:
                                if h < 0:
                                    h = dng["cy"] - 6
                                t_p = (over_e - 1.5) / 12.0
                                s_p = t_p * t_p * (3.0 - 2.0 * t_p)
                                pad_h = dng["cy"] * (1.0 - s_p) + h * s_p
                                if cap_fade < 0.999 and h_orig >= 0:
                                    pad_h = h_orig * (1.0 - cap_fade) + pad_h * cap_fade
                                h = max(6, min(230, int(round(pad_h))))
                                if over_e <= 4.5 and cap_fade >= 0.5 and local_sea > 0 and h <= local_sea:
                                    h = max(h, local_sea + 1)
                                break
                    h_map[idx2] = h
                    y_bot_map[idx2] = yb
                if h < 0:
                    has_void_cols = True
                    continue
                det = raw_det[idx2]
                eff_b = eff_biomes[idx2]
                t = temp_map[idx2]
                hu = humid_map[idx2]
                pdx = wx - sp_x3
                col_b = sp_b if (pdx * pdx + pdz2 <= 14.0 * 14.0) else eff_b
                (sm, sp2), (um, up2) = _biome_color(
                    wx, wz, h, t, hu, det, self.spawn_x, self.spawn_z, biome=col_b
                )
                eff_sea_col = local_sea if local_sea > 0 else 0
                if eff_sea_col > 0 and h < eff_sea_col:
                    spec = BIOME_SPECS.get(eff_b, BIOME_SPECS["highlands"])
                    liq_kind = spec.get("liquid", "water")
                    if liq_kind == "water":
                        sm = MAT_WATER_DEEP if h < local_sea - 2 else MAT_COLOR
                        sp2 = P2_ZERO if sm == MAT_WATER_DEEP else 0x70B9AE7E
                        um, up2 = MAT_DIRT, P2_DIRT_LIVE
                    else:
                        sm = MAT_COLOR
                        sp2 = 0x70261B20 if eff_b == "dragonfire" else spec["liquid_p2"]
                        um, up2 = MAT_STONE, P2_STONE_DEEP
                    if h - 3 < min_solid_top:
                        min_solid_top = h - 3
                    if local_sea > max_occ_top:
                        max_occ_top = local_sea
                else:
                    dry_col_count += 1
                    if h - 3 < min_solid_top:
                        min_solid_top = h - 3
                    if h > max_occ_top:
                        max_occ_top = h
                surf_m[idx2] = sm
                surf_p2[idx2] = sp2
                sub_m[idx2] = um
                sub_p2[idx2] = up2

        min_yb = 0 if (has_void_cols or not is_sky) else min(y_bot_map)
        can_use_solid_fast = (not has_void_cols) and (not is_sky or min_yb == 0)

        features, carve_voxels, scnts = self._collect_features(
            cx, cz, h_map, temp_map, humid_map, eff_biomes=eff_biomes, chunk_dngs=chunk_dngs,
            cap_border_min_dist=cap_border_min_dist,
        )
        if is_sky and max_occ_top < 0 and not features and not carve_voxels and not scnts:
            return _KIWID_HEADER_V23_EMPTY + (_SUB_EMPTY * 16)

        cc_self = getattr(self, "_chunk_cache", None)
        adj_cap = bool(
            cc_self is not None
            and cc_self.captured_chunks
            and (
                cc_self.has_captured_chunk(cx - 16, cz)
                or cc_self.has_captured_chunk(cx + 16, cz)
                or cc_self.has_captured_chunk(cx, cz - 16)
                or cc_self.has_captured_chunk(cx, cz + 16)
            )
        )
        can_carve_caves = (
            not is_sky
            and not adj_cap
            and self.world_type != "drowned_archipelago"
            and dry_col_count >= 48
            and math.hypot((cx + 8) - self.spawn_x, (cz + 8) - self.spawn_z) >= 38.0
            and not chunk_dngs
        )
        sky_top = [h if h >= 0 else 0 for h in h_map]
        feat_by_sub = {}
        glow_feat_subs = set()
        for lx, wy, lz, fm, fp2 in features:
            if 0 <= wy < 256:
                if wy > max_occ_top:
                    max_occ_top = wy
                idx2 = (lz << 4) + lx
                if fm != MAT_WATER and wy > sky_top[idx2]:
                    sky_top[idx2] = wy
                si = wy >> 4
                feat_by_sub.setdefault(si, []).append((lx, wy & 15, lz, fm, fp2))
                if fm == MAT_CRYSTAL_STONE or ((fp2 >> 24) in (0x30, 0x31, 0x38)):
                    glow_feat_subs.add(si)

        carve_by_sub = {}
        for lx, wy, lz in carve_voxels:
            if 0 <= wy < 256:
                carve_by_sub.setdefault(wy >> 4, []).append((lx, wy & 15, lz))

        scnt_by_sub = {}
        for lx, wy, lz, sd in scnts:
            if 0 <= wy < 256:
                scnt_by_sub.setdefault(wy >> 4, []).append((lx, wy & 15, lz, sd))

        max_h_val = max(h_map)
        max_cave_y = min(max_h_val - 4, local_sea - 4) if (can_carve_caves and max_h_val > 16 and local_sea > 20) else -1
        allow_sea_fill = (local_sea > 0)
        water_fill_uniform = (local_sea > 0 and allow_sea_fill and not has_void_cols and dry_col_count == 0 and all(BIOME_SPECS.get(eb, BIOME_SPECS["highlands"]).get("liquid", "water") == "water" for eb in eff_biomes) and "tundra" not in eff_biomes)
        eff_sea_fill = local_sea if allow_sea_fill else 0
        chunks_out = [_KIWID_HEADER_V23_EMPTY]

        for sub_i in range(16):
            y_lo = sub_i * 16
            y_hi = y_lo + 15
            sub_feats = feat_by_sub.get(sub_i)
            sub_carves = carve_by_sub.get(sub_i)
            sub_scnts = scnt_by_sub.get(sub_i)
            may_have_caves = can_carve_caves and (1 <= sub_i <= 4) and (y_lo <= max_cave_y)

            if can_use_solid_fast and not sub_feats and not sub_carves and not sub_scnts and not may_have_caves and min_solid_top >= y_hi:
                if sub_i == 0:
                    chunks_out.append(_SUB_BEDROCK)
                elif sub_i <= 4:
                    chunks_out.append(_SUB_SOLID_DEEP)
                else:
                    chunks_out.append(_SUB_SOLID_UPPER)
                continue

            if not sub_feats and not sub_carves and (max_occ_top < y_lo or (is_sky and not has_void_cols and y_hi < min_yb)):
                if not sub_scnts:
                    chunks_out.append(_SUB_EMPTY)
                else:
                    chunks_out.append(
                        _KIWIC_SUB_PREFIX + b"\x00\x00\x00\x00" + _encode_sub_tail(sub_scnts)
                    )
                continue

            p1 = array.array("H", _ROW_ZERO_U16)
            p2 = array.array("I", _ROW_ZERO_U32)
            p3 = array.array("H", _ROW_AIR_P3)

            stone_p2 = P2_STONE_DEEP if sub_i <= 4 else P2_ZERO
            u_end = y_lo
            if can_use_solid_fast and min_solid_top > y_lo:
                u_end = min(y_hi + 1, min_solid_top)
                sl_p2 = _SLICE_STONE_DEEP_P2 if sub_i <= 4 else _SLICE_ZERO_U32
                for wy in range(y_lo, u_end):
                    off_y = (wy - y_lo) << 8
                    if wy <= 1:
                        p1[off_y:off_y + 256] = _SLICE_BEDROCK_P1
                        p2[off_y:off_y + 256] = _SLICE_ZERO_U32
                    elif wy == 2:
                        p1[off_y:off_y + 256] = _SLICE_CRUST_P1
                        p2[off_y:off_y + 256] = _SLICE_ZERO_U32
                    else:
                        p1[off_y:off_y + 256] = _SLICE_STONE_P1
                        p2[off_y:off_y + 256] = sl_p2
                    p3[off_y:off_y + 256] = _SLICE_ZERO_P3

            w_slice_start = y_hi + 1
            if water_fill_uniform and max_h_val < y_hi:
                w_lo_u = max(y_lo, max_h_val + 1)
                w_hi_u = min(y_hi, local_sea)
                if w_lo_u <= w_hi_u:
                    w_slice_start = w_lo_u
                    for wy in range(w_lo_u, w_hi_u + 1):
                        off_y = (wy - y_lo) << 8
                        p1[off_y:off_y + 256] = _SLICE_WATER_P1
                        p2[off_y:off_y + 256] = _SLICE_WATER_P2
                        p3[off_y:off_y + 256] = _SLICE_ZERO_P3

            for idx2 in range(256):
                h = h_map[idx2]
                if h < 0:
                    continue
                col_top = max(h, eff_sea_fill) if (eff_sea_fill > 0 and h < eff_sea_fill) else h
                yb = y_bot_map[idx2]
                if y_lo > col_top or y_hi < yb:
                    continue
                y_start = max(u_end if yb == 0 else y_lo, yb)
                y_end = min(y_hi, col_top, w_slice_start - 1) if w_slice_start <= y_hi else min(y_hi, col_top)
                if y_start > y_end:
                    continue
                sm = surf_m[idx2]
                sp2 = surf_p2[idx2]
                um = sub_m[idx2]
                up2 = sub_p2[idx2]
                col_b = eff_biomes[idx2]
                liq_spec = BIOME_SPECS.get(col_b, BIOME_SPECS["highlands"])
                is_water_liq = (liq_spec.get("liquid", "water") == "water")
                liq_p2_val = P2_WATER if is_water_liq else liq_spec["liquid_p2"]
                liq_m_val = MAT_WATER if is_water_liq else MAT_COLOR
                if col_b == "tundra":
                    liq_m_val = MAT_COLOR
                    liq_p2_val = 0x709EE8FF

                for wy in range(y_start, y_end + 1):
                    v_idx = ((wy - y_lo) << 8) + idx2
                    if yb == 0 and wy <= 1:
                        p1[v_idx] = MAT_BEDROCK
                        p2[v_idx] = P2_ZERO
                    elif yb == 0 and wy == 2:
                        p1[v_idx] = MAT_CRUST
                        p2[v_idx] = P2_ZERO
                    elif wy < yb + 2 and yb > 0:
                        p1[v_idx] = MAT_STONE
                        p2[v_idx] = P2_STONE_DEEP
                    elif wy < h - 3:
                        p1[v_idx] = MAT_STONE
                        p2[v_idx] = stone_p2
                    elif wy < h:
                        p1[v_idx] = um
                        p2[v_idx] = up2
                    elif wy == h:
                        p1[v_idx] = sm
                        p2[v_idx] = sp2
                    else:
                        p1[v_idx] = liq_m_val
                        p2[v_idx] = liq_p2_val
                    p3[v_idx] = 0

            carved_caves = False
            if may_have_caves:
                carved_caves = self._carve_caves_in_subchunk(cx, y_lo, cz, h_map, local_sea, p1, p2)

            if sub_carves:
                for lx, ly, lz in sub_carves:
                    v_idx = (ly << 8) + (lz << 4) + lx
                    p1[v_idx] = 0
                    p2[v_idx] = 0

            if sub_feats:
                for lx, ly, lz, fm, fp2 in sub_feats:
                    v_idx = (ly << 8) + (lz << 4) + lx
                    p1[v_idx] = fm
                    p2[v_idx] = fp2
                    p3[v_idx] = 0

            has_emissive_scnt = bool(sub_scnts and any(_is_emissive_scnt(sd) for _, _, _, sd in sub_scnts))
            if sub_carves or carved_caves or (sub_i in glow_feat_subs) or has_emissive_scnt:
                self._compute_subchunk_lighting(
                    sub_i, y_lo, sky_top, p1, p2, p3, sub_scnts,
                    has_interior_cavity=bool(sub_carves or carved_caves),
                    has_glow_mats=(carved_caves or (sub_i in glow_feat_subs)),
                )

            flag = 4096 - p1.count(0)
            tail = _encode_sub_tail(sub_scnts)
            if flag == 0:
                chunks_out.append(
                    _SUB_EMPTY if not sub_scnts else _KIWIC_SUB_PREFIX + b"\x00\x00\x00\x00" + tail
                )
            else:
                chunks_out.append(
                    _KIWIC_SUB_PREFIX
                    + struct.pack("<I", flag)
                    + p1.tobytes()
                    + p2.tobytes()
                    + p3.tobytes()
                    + tail
                )

        return b"".join(chunks_out)


# =========================================================================
# 4. LRU 区块缓存 + 坐标驱动 AOI 会话调度器 + 全局会话坐标桥
# =========================================================================
def snap_chunk(coord: float) -> int:
    return (math.floor(coord) >> 4) << 4


def spiral_chunk_coords(center_cx: int, center_cz: int, radius_chunks: int):
    """Return chunk coordinates inside Chebyshev radius sorted nearest-first."""
    coords = []
    for dz in range(-radius_chunks, radius_chunks + 1):
        for dx in range(-radius_chunks, radius_chunks + 1):
            d2 = dx * dx + dz * dz
            coords.append((d2, center_cx + dx * 16, center_cz + dz * 16))
    coords.sort(key=lambda t: t[0])
    return [(cx, cz) for _, cx, cz in coords]


_CAPTURED_AUX_CACHE = {}
_CAPTURED_AUX_LOCK = threading.Lock()
_CAPTURED_AUX_KEY_LOCKS: dict[tuple[str, str], threading.Lock] = {}
_CHUNK_GEN_POOL: concurrent.futures.ThreadPoolExecutor | None = None
_CHUNK_GEN_POOL_LOCK = threading.Lock()


def _get_chunk_gen_pool() -> concurrent.futures.ThreadPoolExecutor:
    """Return persistent shared thread pool for chunk generation and asset adaptation."""
    global _CHUNK_GEN_POOL
    if _CHUNK_GEN_POOL is None:
        with _CHUNK_GEN_POOL_LOCK:
            if _CHUNK_GEN_POOL is None:
                _CHUNK_GEN_POOL = concurrent.futures.ThreadPoolExecutor(
                    max_workers=4, thread_name_prefix="chunk-gen"
                )
    return _CHUNK_GEN_POOL


def _captured_aux_disk_cache_path(mode_tag: str, paths: list[str]) -> str:
    h = hashlib.sha1()
    h.update(f"v3:{mode_tag}:".encode("ascii"))
    for p in paths:
        st = os.stat(p) if os.path.isfile(p) else None
        h.update(f"{os.path.abspath(p)}|{st.st_size if st else -1}|{st.st_mtime_ns if st else -1};".encode("utf-8", "ignore"))
    cache_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "captured_aux_cache")
    os.makedirs(cache_dir, exist_ok=True)
    return os.path.join(cache_dir, f"cap_{mode_tag}_{h.hexdigest()[:16]}.pkl")


def _decode_chunk_xz(body: bytes) -> tuple[int, int]:
    pos = 0
    cx = cz = 0
    while pos < len(body):
        tag = body[pos]
        pos += 1
        fid = tag >> 3
        wire = tag & 7
        if tag == 0x0F or fid > 1:
            break
        if wire == 0:
            v = 0
        elif wire == 1:
            v = 1
        elif wire == 2:
            raw, pos = _read_uleb(body, pos)
            v = -((raw + 1) // 2)
        elif wire == 3:
            v, pos = _read_uleb(body, pos)
        else:
            break
        if fid == 0:
            cx = v
        elif fid == 1:
            cz = v
    return cx, cz


def _is_valid_captured_chunk_body(body: bytes) -> bool:
    """Reject corrupt/truncated or empty captured chunks before caching or merging streams."""
    try:
        surf = ChunkCache._decode_captured_surface(body)
        return surf is not None and max(surf[0]) > 4
    except Exception:
        return False


def _filter_cn1044_comp_list_blob(eblob: bytes, allow_cids: frozenset[int]) -> tuple[bytes, int]:
    """Filter `[cid_zz, clen, cdata]*` in a kiwic dcnt entry against CN 1.0.1044 CIDs."""
    kept = bytearray()
    dropped = 0
    p = 0
    n = len(eblob)
    while p < n:
        zz_v, p = _read_uleb(eblob, p)
        cid = (zz_v >> 1) ^ -(zz_v & 1)
        clen, p = _read_uleb(eblob, p)
        cdata = eblob[p:p + clen]
        p += clen
        if cid in allow_cids:
            zz_c = (cid << 1) if cid >= 0 else ((-cid << 1) - 1)
            kept += uleb_enc(zz_c) + uleb_enc(clen) + cdata
        else:
            dropped += 1
    return bytes(kept), dropped


def _dcnt_eblob_valid_for_cn1044(eblob: bytes) -> bool:
    """Return True if a kiwic dcnt entry's prefab exists in CN 1.0.1044."""
    if not eblob:
        return True
    if os.environ.get("TROVE_COMP40_FORMAT", "1044") == "461":
        return True
    valid = _cn1044_valid_prefabs_set()
    if valid:
        try:
            p = 0
            zz_v, p = _read_uleb(eblob, p)
            cid = (zz_v >> 1) ^ -(zz_v & 1)
            clen, p = _read_uleb(eblob, p)
            if cid == 0 and clen >= 2 and eblob[p] == 0x08:
                plen, sp = _read_uleb(eblob, p + 1)
                if plen > 0 and sp + plen <= p + clen:
                    pf = eblob[sp:sp + plen].decode("ascii", "ignore").lower().strip("/")
                    if pf.startswith("prefabs/"):
                        pf = pf[8:]
                    if pf.endswith(".binfab"):
                        pf = pf[:-7]
                    if pf and pf not in valid:
                        return False
        except Exception:
            pass
    return _scnt_sdata_valid(eblob)


def adapt_cn1044_kiwid_blob(
    vox: bytes,
    *,
    allow_cids: frozenset[int] | None = None,
) -> tuple[bytes, bool, int]:
    """Convert kiwid v29 chunk blobs to CN 1.0.1044 kiwid/kiwic v23 and sanitize materials, scnt, and dcnt."""
    if len(vox) < 21 or vox[:5] != b"kiwid":
        return vox, False, 0
    ver = struct.unpack_from("<I", vox, 5)[0]
    eff_cids = _CN1044_VALID_CIDS if allow_cids is None else allow_cids

    cnt = struct.unpack_from("<I", vox, 17)[0]
    off = 21
    for _ in range(cnt):
        for _ in range(4):
            _, off = _read_uleb(vox, off)
    extra_cnt = struct.unpack_from("<I", vox, off)[0]
    if extra_cnt != 0:
        raise ValueError(f"unsupported kiwid extra_cnt={extra_cnt}")
    off += 4

    out = bytearray()
    out += b"kiwid" + struct.pack("<I", 23) + vox[9:off]
    dyn_dropped = 0
    changed = (ver > 23)

    for sub_i in range(16):
        if off + 5 > len(vox) or vox[off:off + 5] != b"kiwic":
            raise ValueError(f"missing kiwic magic at sub={sub_i} off={off}")
        sver = struct.unpack_from("<I", vox, off + 5)[0]
        out += b"kiwic" + struct.pack("<I", 23)
        out += vox[off + 9:off + 73]
        off += 73
        if sver >= 29:
            off += 10  # strip v29 10B extension
            changed = True
        flag = struct.unpack_from("<I", vox, off)[0]
        out += vox[off:off + 4]
        off += 4
        if flag != 0:
            arr = vox[off:off + 0x8000]
            off += 0x8000
            p1 = array.array("H")
            p1.frombytes(arr[:0x2000])
            need_remap = any(m in _CN1044_UNSUPPORTED_MATS for m in p1)
            if need_remap:
                p2 = array.array("I")
                p2.frombytes(arr[0x2000:0x6000])
                for vi in range(4096):
                    if p1[vi] in _CN1044_UNSUPPORTED_MATS:
                        p1[vi] = MAT_COLOR if p2[vi] != 0 else MAT_STONE
                arr = p1.tobytes() + p2.tobytes() + arr[0x6000:]
                changed = True
            out += arr

        nxt = vox.find(b"kiwic", off) if sub_i < 15 else len(vox)
        if nxt < 0:
            raise ValueError(f"next kiwic not found after sub={sub_i}")
        tail = vox[off:nxt]
        off = nxt

        tp = 0
        scnt, tp = _read_uleb(tail, tp)
        kept_scnts: list[tuple[bytes, bytes]] = []
        for _ in range(scnt):
            coord3 = tail[tp:tp + 3]
            tp += 3
            sln, tp = _read_uleb(tail, tp)
            sdata = tail[tp:tp + sln]
            tp += sln
            if _scnt_sdata_valid(sdata):
                kept_scnts.append((coord3, sdata))
            else:
                changed = True
        out += uleb_enc(len(kept_scnts))
        for coord3, sdata in kept_scnts:
            out += coord3 + uleb_enc(len(sdata)) + sdata

        dcnt, tp = _read_uleb(tail, tp)
        kept_dcnts: list[tuple[bytes, bytes]] = []
        for _ in range(dcnt):
            hdr_start = tp
            tp += 1  # tag byte (e.g. 0x4e / 0x50 / 0x58)
            _, tp = _read_uleb(tail, tp)
            entry_hdr = tail[hdr_start:tp]
            dlen, tp = _read_uleb(tail, tp)
            eblob = tail[tp:tp + dlen]
            tp += dlen
            if not _dcnt_eblob_valid_for_cn1044(eblob):
                changed = True
                continue
            nb, dd = _filter_cn1044_comp_list_blob(eblob, eff_cids)
            dyn_dropped += dd
            if dd:
                changed = True
            kept_dcnts.append((entry_hdr, nb))
        out += uleb_enc(len(kept_dcnts))
        for entry_hdr, nb in kept_dcnts:
            out += entry_hdr + uleb_enc(len(nb)) + nb

        if tp != len(tail):
            raise ValueError(f"kiwic tail trailing bytes {tp}/{len(tail)} at sub={sub_i}")

    if off != len(vox):
        raise ValueError(f"kiwid trailing bytes {off}/{len(vox)}")
    return bytes(out), changed, dyn_dropped


def adapt_captured_chunk_for_cn1044(
    body: bytes,
    *,
    allow_cids: frozenset[int] | None = None,
) -> bytes:
    """Rewrite a captured 0x0744d098 chunk body into CN 1.0.1044-safe kiwid v23."""
    if not body:
        return body
    out = bytearray()
    p = 0
    n = len(body)
    replaced = False
    while p < n:
        tag = body[p]
        p += 1
        out.append(tag)
        if tag == 0x0F:
            out += body[p:]
            break
        wt = tag & 7
        fid = tag >> 3
        if wt in (0, 1):
            pass
        elif wt in (2, 3):
            start = p
            _, p = _read_uleb(body, p)
            out += body[start:p]
        elif wt == 4:
            out += body[p:p + 4]
            p += 4
        elif wt == 5:
            out += body[p:p + 8]
            p += 8
        elif wt == 6:
            ln, p = _read_uleb(body, p)
            blob = body[p:p + ln]
            p += ln
            if fid == 2 and not replaced:
                replaced = True
                try:
                    vox = zlib.decompressobj(15).decompress(blob)
                    nvox, chg, _ = adapt_cn1044_kiwid_blob(vox, allow_cids=allow_cids)
                    if chg:
                        comp = zlib.compressobj(6, zlib.DEFLATED, 15)
                        blob = comp.compress(nvox) + comp.flush(zlib.Z_SYNC_FLUSH)
                except Exception:
                    pass
            out += uleb_enc(len(blob)) + blob
        else:
            out += body[p:]
            break
    return bytes(out) if replaced else body


_CAPTURED_SURF_CACHE_BY_MAP_ID: dict[int, dict[tuple[int, int], tuple[tuple[int, ...], tuple[int, ...]]]] = {}


def load_captured_chunk_map(aux_raw_path: str | list[str] | tuple[str, ...]) -> tuple[bytes | None, dict[tuple[int, int], bytes]]:
    """Decrypt & cache (init_0x054ac0c3, {(cx, cz): body}) with single-flight locking, dedup-first & disk cache."""
    if isinstance(aux_raw_path, (list, tuple)):
        paths = [os.path.abspath(str(p)) for p in aux_raw_path if p]
    elif isinstance(aux_raw_path, str) and ";" in aux_raw_path:
        paths = [os.path.abspath(p.strip()) for p in aux_raw_path.split(";") if p.strip()]
    else:
        paths = [os.path.abspath(str(aux_raw_path))] if aux_raw_path else []
    cn_mode = (os.environ.get("TROVE_COMP40_FORMAT", "1044") != "461")
    mode_tag = "cn1044" if cn_mode else "intl461"
    cache_key = (mode_tag, ";".join(paths))
    with _CAPTURED_AUX_LOCK:
        hit = _CAPTURED_AUX_CACHE.get(cache_key)
        if hit is not None:
            return hit
        key_lock = _CAPTURED_AUX_KEY_LOCKS.setdefault(cache_key, threading.Lock())
    with key_lock:
        with _CAPTURED_AUX_LOCK:
            hit = _CAPTURED_AUX_CACHE.get(cache_key)
            if hit is not None:
                return hit
        disk_p = _captured_aux_disk_cache_path(mode_tag, paths)
        if os.path.isfile(disk_p):
            try:
                with open(disk_p, "rb") as f_c:
                    loaded = pickle.load(f_c)
                if (
                    isinstance(loaded, tuple)
                    and len(loaded) == 3
                    and isinstance(loaded[1], dict)
                    and isinstance(loaded[2], dict)
                ):
                    res3 = (loaded[0], loaded[1])
                    with _CAPTURED_AUX_LOCK:
                        _CAPTURED_SURF_CACHE_BY_MAP_ID[id(loaded[1])] = loaded[2]
                        _CAPTURED_AUX_CACHE[cache_key] = res3
                    return res3
                if (
                    isinstance(loaded, tuple)
                    and len(loaded) == 2
                    and isinstance(loaded[1], dict)
                ):
                    with _CAPTURED_AUX_LOCK:
                        _CAPTURED_AUX_CACHE[cache_key] = loaded
                    return loaded
            except Exception:
                pass
        init_body: bytes | None = None
        raw_chunks: dict[tuple[int, int], bytes] = {}
        for ap in paths:
            if not os.path.isfile(ap):
                continue
            with open(ap, "rb") as f_raw:
                raw = f_raw.read()
            plains = twn_stream.decrypt_frames(raw)
            zdec = zlib.decompressobj(15)
            for fl, pt in plains:
                pt = twn_stream.strip_padding(pt)
                if fl & 1:
                    try:
                        pt = zdec.decompress(pt)
                    except zlib.error:
                        break
                for mid, body in twn_stream.parse_messages(pt):
                    if mid == 0x054AC0C3 and init_body is None:
                        init_body = body
                    elif mid == 0x0744D098 and _is_valid_captured_chunk_body(body):
                        raw_chunks[_decode_chunk_xz(body)] = body
        if cn_mode and raw_chunks:
            if len(raw_chunks) > 16:
                pool = _get_chunk_gen_pool()
                keys = list(raw_chunks.keys())
                adapted = list(pool.map(adapt_captured_chunk_for_cn1044, (raw_chunks[k] for k in keys)))
                chunks = dict(zip(keys, adapted))
            else:
                chunks = {k: adapt_captured_chunk_for_cn1044(v) for k, v in raw_chunks.items()}
        else:
            chunks = raw_chunks

        clean_chunks: dict[tuple[int, int], bytes] = {}
        surf_map: dict[tuple[int, int], tuple[tuple[int, ...], tuple[int, ...]]] = {}
        if chunks:
            ckeys = list(chunks.keys())
            if len(ckeys) > 16:
                surfs = list(_get_chunk_gen_pool().map(ChunkCache._decode_captured_surface, (chunks[k] for k in ckeys)))
            else:
                surfs = [ChunkCache._decode_captured_surface(chunks[k]) for k in ckeys]
            for ck, s_val in zip(ckeys, surfs):
                if s_val is not None and max(s_val[0]) > 4:
                    clean_chunks[ck] = chunks[ck]
                    surf_map[ck] = s_val
        res = (init_body, clean_chunks)
        disk_payload = (init_body, clean_chunks, surf_map)
        with _CAPTURED_AUX_LOCK:
            _CAPTURED_SURF_CACHE_BY_MAP_ID[id(clean_chunks)] = surf_map
        try:
            tmp_p = f"{disk_p}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp_p, "wb") as f_w:
                pickle.dump(disk_payload, f_w, protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_p, disk_p)
        except Exception:
            pass
        with _CAPTURED_AUX_LOCK:
            _CAPTURED_AUX_CACHE[cache_key] = res
        return res


class ChunkCache:
    """Thread-safe LRU cache storing serialized 0x0744d098 message bodies."""

    def __init__(self, generator: ProceduralTerrainGenerator, max_entries: int = 4096,
                 captured_chunks: dict[tuple[int, int], bytes] | None = None):
        self.generator = generator
        self.max_entries = max_entries
        self._lock = threading.Lock()
        self._cache = OrderedDict()
        self._decoded_vox_cache: OrderedDict[tuple[int, int], tuple[int, dict[int, bytes], dict[int, bytes]]] = OrderedDict()
        self._cap_surf_cache: dict[tuple[int, int], tuple[tuple[int, ...], tuple[int, ...]] | None] = {}
        self._cap_sea_thr: int | None = None
        self._raw_captured_count = 0
        self._repaired_cap_keys: set[tuple[int, int]] = set()
        self._border_built: bool = False
        self._border_buckets: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
        self._border_edge_map: dict[tuple[int, int], int] = {}
        self.captured_chunks: dict[tuple[int, int], bytes] | None = None
        self.set_captured_chunks(captured_chunks)
        self.generator._chunk_cache = self

    def set_captured_chunks(self, captured_chunks: dict[tuple[int, int], bytes] | None) -> None:
        """Apply captured chunks while filtering empty/corrupt captured chunks for all worlds."""
        raw_cnt = len(captured_chunks) if captured_chunks else 0
        self._cap_sea_thr = None
        if captured_chunks:
            pre_surf = _CAPTURED_SURF_CACHE_BY_MAP_ID.get(id(captured_chunks))
            if pre_surf is not None and len(pre_surf) == len(captured_chunks):
                clean_cap = dict(captured_chunks)
                surf_map = dict(pre_surf)
            else:
                clean_cap = {}
                surf_map = {}
                for k, body in captured_chunks.items():
                    surf = self._decode_captured_surface(body)
                    if surf is not None and max(surf[0]) > 4:
                        clean_cap[k] = body
                        surf_map[k] = surf
            with self._lock:
                self.captured_chunks = clean_cap
                self._cap_surf_cache = surf_map
                self._decoded_vox_cache.clear()
                self._raw_captured_count = raw_cnt
                self._repaired_cap_keys.clear()
                self._border_built = False
                self._border_buckets.clear()
                self._border_edge_map.clear()
        else:
            with self._lock:
                self.captured_chunks = None
                self._cap_surf_cache.clear()
                self._decoded_vox_cache.clear()
                self._raw_captured_count = 0
                self._repaired_cap_keys.clear()
                self._border_built = False
                self._border_buckets.clear()
                self._border_edge_map.clear()

    def _ensure_border_index(self) -> None:
        """Lazily index exposed captured chunk edge columns into 32-block buckets for seamless boundary blending."""
        if self._border_built or not self.captured_chunks:
            return
        with self._lock:
            if self._border_built or not self.captured_chunks:
                return
            cset = set(self.captured_chunks.keys())
            buckets: dict[tuple[int, int], list[tuple[int, int, int]]] = {}
            edge_map: dict[tuple[int, int], int] = {}

            def _emit_smoothed_side(side_pts: list[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
                out_s: list[tuple[int, int, int]] = []
                n_s = len(side_pts)
                for idx_s, (ex_w, ez_w, eh) in enumerate(side_pts):
                    if eh <= 4:
                        continue
                    # Exact un-smoothed border height in edge_map so cardinal neighbors have 0-block seam
                    edge_map[(ex_w, ez_w)] = eh
                    h_sm = eh
                    if 0 < idx_s < n_s - 1:
                        hp = side_pts[idx_s - 1][2]
                        hn = side_pts[idx_s + 1][2]
                        if hp > 4 and hn > 4:
                            h_mid = sorted((hp, eh, hn))[1]
                            if abs(eh - h_mid) > 8:
                                h_sm = h_mid
                    if (idx_s & 1) == 0:
                        out_s.append((ex_w, ez_w, h_sm))
                return out_s

            need_repair = self.generator.biome != "hub_outer"
            for cx, cz in cset:
                miss_xm = (cx - 16, cz) not in cset
                miss_xp = (cx + 16, cz) not in cset
                miss_zm = (cx, cz - 16) not in cset
                miss_zp = (cx, cz + 16) not in cset
                if not (miss_xm or miss_xp or miss_zm or miss_zp):
                    continue
                if need_repair and (cx, cz) not in self._repaired_cap_keys:
                    raw_cap = self.captured_chunks[(cx, cz)]
                    repaired = _repair_single_captured_chunk(cx, cz, raw_cap)
                    self._repaired_cap_keys.add((cx, cz))
                    if repaired is not raw_cap:
                        self.captured_chunks[(cx, cz)] = repaired
                        self._cap_surf_cache.pop((cx, cz), None)
                surf = self._cap_surf_cache.get((cx, cz))
                if surf is None:
                    surf = self._decode_captured_surface(self.captured_chunks[(cx, cz)])
                    self._cap_surf_cache[(cx, cz)] = surf
                if surf is None:
                    continue
                ys = surf[0]
                pts_local: list[tuple[int, int, int]] = []
                if miss_xm:
                    pts_local.extend(_emit_smoothed_side([(cx, cz + lz, int(ys[(lz << 4) + 0])) for lz in range(16)]))
                if miss_xp:
                    pts_local.extend(_emit_smoothed_side([(cx + 15, cz + lz, int(ys[(lz << 4) + 15])) for lz in range(16)]))
                if miss_zm:
                    pts_local.extend(_emit_smoothed_side([(cx + lx, cz, int(ys[lx])) for lx in range(16)]))
                if miss_zp:
                    pts_local.extend(_emit_smoothed_side([(cx + lx, cz + 15, int(ys[240 + lx])) for lx in range(16)]))
                for ex_w, ez_w, eh in pts_local:
                    buckets.setdefault((ex_w >> 5, ez_w >> 5), []).append((ex_w, ez_w, eh))
            self._border_buckets = buckets
            self._border_edge_map = edge_map
            self._border_built = True

    def _gather_border_pts_near(self, bx: int, bz: int) -> list[tuple[int, int, int]]:
        self._ensure_border_index()
        if not self._border_buckets:
            return []
        out: list[tuple[int, int, int]] = []
        bkx, bkz = bx >> 5, bz >> 5
        for dx_b in (-2, -1, 0, 1, 2):
            for dz_b in (-2, -1, 0, 1, 2):
                lst = self._border_buckets.get((bkx + dx_b, bkz + dz_b))
                if lst:
                    out.extend(lst)
        return out

    @staticmethod
    def _blend_col_with_pts(
        wx: int,
        wz: int,
        proc_h: int,
        pts: list[tuple[int, int, int]],
        edge_map: dict[tuple[int, int], int],
    ) -> tuple[int, float]:
        """Blend one procedural column seamlessly against captured chunk borders (exact lock at cardinal d=1)."""
        card_sum = 0
        card_cnt = 0
        for ddx, ddz in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            eh_c = edge_map.get((wx + ddx, wz + ddz))
            if eh_c is not None:
                card_sum += eh_c
                card_cnt += 1
        if card_cnt > 0:
            return max(6, min(230, int(round(card_sum / card_cnt)))), 1.0

        sum_w = 0.0
        sum_wh = 0.0
        min_d = 999.0
        for dx_n in (-3, -2, -1, 0, 1, 2, 3):
            for dz_n in (-3, -2, -1, 0, 1, 2, 3):
                eh = edge_map.get((wx + dx_n, wz + dz_n))
                if eh is not None:
                    d2 = float(dx_n * dx_n + dz_n * dz_n)
                    d = math.sqrt(d2)
                    if d < min_d:
                        min_d = d
                    w = 120.0 if d2 <= 2.1 else (1.0 / (d2 * d2 * d2 + 0.05))
                    sum_w += w
                    sum_wh += w * eh
        if min_d > 1.45:
            for ex_p, ez_p, eh_p in pts:
                dx_p = float(ex_p - wx)
                dz_p = float(ez_p - wz)
                d2 = dx_p * dx_p + dz_p * dz_p
                if d2 > 60.0 * 60.0:
                    continue
                d = math.sqrt(d2)
                if d < min_d:
                    min_d = d
                w = 1.0 / (d2 * d2 + 12.0)
                sum_w += w
                sum_wh += w * eh_p
        if sum_w <= 0.0 or min_d > 60.0:
            return proc_h, 999.0
        avg_cap = sum_wh / sum_w
        t = max(0.0, min(1.0, (min_d - 1.0) / 56.0))
        s = t * t * (3.0 - 2.0 * t)
        return max(6, min(230, int(round(avg_cap * (1.0 - s) + proc_h * s)))), min_d

    def blend_height_at_point(self, wx: int, wz: int, proc_h: int) -> tuple[int, float]:
        """Smoothly blend a single procedural height toward nearby captured chunk borders (exact match at dist=1)."""
        pts = self._gather_border_pts_near(int(wx), int(wz))
        if not pts:
            return proc_h, 999.0
        return self._blend_col_with_pts(int(wx), int(wz), proc_h, pts, self._border_edge_map)

    def blend_chunk_heights(self, cx: int, cz: int, h_map: list[int], dist_out: list[float] | None = None) -> float:
        """Blend all 256 heights of a procedural chunk seamlessly against any captured border within 60 blocks."""
        pts = self._gather_border_pts_near(int(cx) + 8, int(cz) + 8)
        if not pts:
            return 999.0
        edge_map = self._border_edge_map
        chunk_min_d = 999.0
        blend_fn = self._blend_col_with_pts
        for lz in range(16):
            wz = cz + lz
            row = lz << 4
            for lx in range(16):
                idx2 = row + lx
                proc_h = h_map[idx2]
                if proc_h < 0:
                    continue
                new_h, min_d = blend_fn(cx + lx, wz, proc_h, pts, edge_map)
                if dist_out is not None:
                    dist_out[idx2] = min_d
                if min_d <= 60.0:
                    h_map[idx2] = new_h
                    if min_d < chunk_min_d:
                        chunk_min_d = min_d
        return chunk_min_d

    def has_captured_chunk(self, cx: int, cz: int) -> bool:
        return bool(self.captured_chunks is not None and (int(cx), int(cz)) in self.captured_chunks)

    def captured_sea_threshold(self) -> int:
        """Compute dry-land sea threshold Y for captured worlds so ocean-basin floors (y=67..77) are marked non-dry."""
        if self._cap_sea_thr is not None:
            return self._cap_sea_thr
        if not self.captured_chunks:
            self._cap_sea_thr = 4
            return 4
        if self.generator.biome == "hub_outer":
            self._cap_sea_thr = 50
            return 50
        spx = int(math.floor(self.generator.spawn_x))
        spz = int(math.floor(self.generator.spawn_z))
        col = self.captured_column_info(spx, spz)
        if col is not None and col[0] > 75:
            # e.g. uber7/uber8 spawn_y=130 -> thr=95 (sea floor is 68..77); novice spawn_y=83 -> thr=76 (sea floor is 70..75)
            thr = max(76, min(98, int(col[0]) - 32))
        else:
            thr = 76
        self._cap_sea_thr = thr
        return thr

    def captured_column_info(self, wx: int, wz: int) -> tuple[int, int] | None:
        """Return (top_y, top_mat) from captured chunk if (wx, wz) lies inside captured_chunks."""
        if self.captured_chunks is None:
            return None
        cx = (int(wx) // 16) * 16
        cz = (int(wz) // 16) * 16
        ckey = (cx, cz)
        if ckey not in self.captured_chunks:
            return None
        with self._lock:
            cached = self._cap_surf_cache.get(ckey, _SENTINEL_MISS := object())
        if cached is _SENTINEL_MISS:
            cached = self._decode_captured_surface(self.captured_chunks[ckey])
            with self._lock:
                self._cap_surf_cache[ckey] = cached
        if cached is None:
            return None
        ys, mats = cached
        xz = ((int(wz) & 15) << 4) | (int(wx) & 15)
        return ys[xz], mats[xz]

    @staticmethod
    def _decode_captured_surface(chunk_body: bytes) -> tuple[tuple[int, ...], tuple[int, ...]] | None:
        """Decode kiwid v23/v29 chunk surface height & material table (256 cols)."""
        try:
            p = 0
            cblob = None
            n = len(chunk_body)
            while p < n:
                tag = chunk_body[p]
                if tag == 0x0F:
                    break
                fid, wt = tag >> 3, tag & 7
                p += 1
                if wt in (2, 3):
                    _, p = _read_uleb(chunk_body, p)
                elif wt == 6:
                    ln, p = _read_uleb(chunk_body, p)
                    if fid == 2:
                        cblob = chunk_body[p:p + ln]
                        break
                    p += ln
                elif wt in (0, 1):
                    pass
                else:
                    break
            if not cblob:
                return None
            vox = zlib.decompressobj(15).decompress(cblob)
            if len(vox) < 25 or vox[:5] != b"kiwid":
                return None
            ver = struct.unpack_from("<I", vox, 5)[0]
            magic = b"kiwic" + struct.pack("<I", ver)
            hdr_len = 87 if ver >= 29 else 77
            ys = [0] * 256
            mats = [0] * 256
            col_voxels: list[list[tuple[int, int]]] = [[] for _ in range(256)]
            pos = vox.find(magic)
            for sub_i in range(16):
                if pos == -1 or pos + hdr_len > len(vox):
                    break
                flag = struct.unpack_from("<I", vox, pos + hdr_len - 4)[0]
                arr_off = pos + hdr_len
                if flag != 0 and arr_off + 0x2000 <= len(vox):
                    y_base = sub_i * 16
                    p1 = struct.unpack_from("<4096H", vox, arr_off)
                    for idx, m in enumerate(p1):
                        # Skip air (0), invisible outpost trigger/light marker (5), and sky spawn beacon marker (59)
                        if m not in (0, 5, 59):
                            wy = y_base + (idx >> 8)
                            xz = idx & 255
                            col_voxels[xz].append((wy, m))
                    next_search = arr_off + 0x8000
                else:
                    next_search = arr_off
                pos = vox.find(magic, next_search)
            for xz in range(256):
                cv = col_voxels[xz]
                if not cv:
                    continue
                # Group contiguous vertical solid runs (allowing 2-block gaps).
                # Ignore universal sub-sea bedrock (rt <= 75) when a higher solid terrain crust exists,
                # and ignore cavern ceilings/arches floating >= 15 blocks above an already-valid floor (78 <= rt <= 115).
                runs: list[tuple[int, int, int]] = []
                r_bot, r_top, r_mat = cv[0][0], cv[0][0], cv[0][1]
                for wy, m in cv[1:]:
                    if wy <= r_top + 2:
                        r_top = wy
                        r_mat = m
                    else:
                        runs.append((r_bot, r_top, r_mat))
                        r_bot, r_top, r_mat = wy, wy, m
                runs.append((r_bot, r_top, r_mat))
                best_y, best_m = runs[0][1], runs[0][2]
                for rb, rt, rm in runs:
                    thick = rt - rb + 1
                    if thick >= 3 or best_y <= 75:
                        if 78 <= best_y <= 115 and rb >= best_y + 12:
                            # Overhead cavern dome/arch above an existing 78..115 floor (e.g. Geode Sanctuary)
                            continue
                        best_y, best_m = rt, rm
                ys[xz] = best_y
                mats[xz] = best_m
            return tuple(ys), tuple(mats)
        except Exception:
            return None

    def get_voxel_mat_p2(self, wx: int, wy: int, wz: int) -> tuple[int, int]:
        """Return `(mat, p2)` at `(wx, wy, wz)` from captured/cached chunk (or height fallback)."""
        if not (0 <= wy < 256):
            return 0, 0
        cx, cz = (int(wx) // 16) * 16, (int(wz) // 16) * 16
        key = (cx, cz)
        target_sub = int(wy) >> 4
        idx = ((int(wy) & 15) << 8) | ((int(wz) & 15) << 4) | (int(wx) & 15)
        with self._lock:
            dc = self._decoded_vox_cache.get(key)
            if dc is not None:
                self._decoded_vox_cache.move_to_end(key)
                p1_sub = dc[1].get(target_sub)
                if p1_sub is None:
                    return 0, 0
                mat = int(struct.unpack_from("<H", p1_sub, idx * 2)[0])
                p2_sub = dc[2].get(target_sub) if len(dc) > 2 else None
                p2_val = int(struct.unpack_from("<I", p2_sub, idx * 4)[0]) if p2_sub is not None else 0
                return mat, p2_val
        body = None
        if self.captured_chunks is not None:
            body = self.captured_chunks.get(key)
        if body is None:
            with self._lock:
                body = self._cache.get(key)
        if body is None:
            try:
                body = self.get_chunk_msg_body(cx, cz)
            except Exception:
                body = None
        if body is None:
            sinfo = self.generator.surface_info_at(int(wx), int(wz))
            return (MAT_STONE, 0) if int(wy) <= int(sinfo.get("y", 0)) else (0, 0)
        try:
            p = 0
            cblob = None
            n = len(body)
            while p < n:
                tag = body[p]
                if tag == 0x0F:
                    break
                fid, wt_f = tag >> 3, tag & 7
                p += 1
                if wt_f in (2, 3):
                    _, p = _read_uleb(body, p)
                elif wt_f == 6:
                    ln, p = _read_uleb(body, p)
                    if fid == 2:
                        cblob = body[p:p + ln]
                        break
                    p += ln
                elif wt_f in (0, 1):
                    pass
                else:
                    break
            if not cblob:
                return 0, 0
            vox = zlib.decompressobj(15).decompress(cblob)
            if len(vox) < 25 or vox[:5] != b"kiwid":
                return 0, 0
            ver = struct.unpack_from("<I", vox, 5)[0]
            magic = b"kiwic" + struct.pack("<I", ver)
            hdr_len = 87 if ver >= 29 else 77
            sub_p1: dict[int, bytes] = {}
            sub_p2: dict[int, bytes] = {}
            pos = vox.find(magic)
            for sub_i in range(16):
                if pos == -1 or pos + hdr_len > len(vox):
                    break
                flag = struct.unpack_from("<I", vox, pos + hdr_len - 4)[0]
                arr_off = pos + hdr_len
                if flag != 0 and arr_off + 0x2000 <= len(vox):
                    sub_p1[sub_i] = vox[arr_off:arr_off + 0x2000]
                    if arr_off + 0x6000 <= len(vox):
                        sub_p2[sub_i] = vox[arr_off + 0x2000:arr_off + 0x6000]
                next_s = (arr_off + 0x8000) if (flag != 0 and arr_off + 0x8000 <= len(vox)) else arr_off
                pos = vox.find(magic, next_s)
            with self._lock:
                self._decoded_vox_cache[key] = (ver, sub_p1, sub_p2)
                self._decoded_vox_cache.move_to_end(key)
                while len(self._decoded_vox_cache) > 32:
                    self._decoded_vox_cache.popitem(last=False)
            p1_sub = sub_p1.get(target_sub)
            if p1_sub is None:
                return 0, 0
            mat = int(struct.unpack_from("<H", p1_sub, idx * 2)[0])
            p2_sub = sub_p2.get(target_sub)
            p2_val = int(struct.unpack_from("<I", p2_sub, idx * 4)[0]) if p2_sub is not None else 0
            return mat, p2_val
        except Exception:
            pass
        return 0, 0

    def get_voxel_mat(self, wx: int, wy: int, wz: int) -> int:
        """Return raw material id at (wx, wy, wz) from captured/cached chunk (or height fallback)."""
        return self.get_voxel_mat_p2(wx, wy, wz)[0]

    def get_chunk_msg_body(self, cx: int, cz: int) -> bytes:
        key = (cx, cz)
        if self.captured_chunks is not None:
            cap = self.captured_chunks.get(key)
            if cap is not None:
                try:
                    if self.generator.biome != "hub_outer":
                        with self._lock:
                            already = key in self._repaired_cap_keys
                        if not already:
                            repaired = _repair_single_captured_chunk(cx, cz, cap)
                            with self._lock:
                                if key not in self._repaired_cap_keys:
                                    self._repaired_cap_keys.add(key)
                                    if self.captured_chunks is not None and repaired is not cap:
                                        self.captured_chunks[key] = repaired
                                        cap = repaired
                                else:
                                    cap = self.captured_chunks.get(key, cap) if self.captured_chunks else cap
                    return cap
                except Exception:
                    pass
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None:
                self._cache.move_to_end(key)
                return hit
        kiwid = self.generator.generate_kiwid_v23(cx, cz)
        body = build_chunk_0x0744d098(cx, cz, kiwid)
        with self._lock:
            self._cache[key] = body
            self._cache.move_to_end(key)
            while len(self._cache) > self.max_entries:
                self._cache.popitem(last=False)
        return body

    def stats(self) -> int:
        with self._lock:
            return len(self._cache)

    def prewarm_coords(self, coords: list[tuple[int, int]], max_workers: int = 1) -> int:
        """Warm missing chunk message bodies in parallel so Aux streams without cold-generation stalls."""
        cap = self.captured_chunks
        todo: list[tuple[int, int]] = []
        seen: set[tuple[int, int]] = set()
        with self._lock:
            for cx, cz in coords:
                k = (int(cx), int(cz))
                if k in seen:
                    continue
                seen.add(k)
                if (cap is not None and k in cap) or k in self._cache:
                    continue
                todo.append(k)
        if not todo:
            return 0
        if max_workers <= 1 or len(todo) <= 1:
            for cx, cz in todo:
                self.get_chunk_msg_body(cx, cz)
        else:
            pool = _get_chunk_gen_pool()
            futs = [pool.submit(self.get_chunk_msg_body, cx, cz) for cx, cz in todo]
            for fut in futs:
                fut.result()
        return len(todo)


class ChunkSessionTracker:
    """Tracks loaded chunks and player coordinates for one live Aux connection."""

    def __init__(self, cache: ChunkCache,
                 spawn_x: float = DEFAULT_SPAWN_X,
                 spawn_z: float = DEFAULT_SPAWN_Z,
                 init_radius: int = 4,
                 stream_radius: int = 9,
                 unload_radius: int = 13,
                 server_port: int = 0):
        self.cache = cache
        self.server_port = int(server_port)
        self.init_radius = init_radius
        self.stream_radius = stream_radius
        self.unload_radius = unload_radius
        self._lock = threading.Lock()
        self.px = float(spawn_x)
        self.pz = float(spawn_z)
        self.sent_chunks = set()
        self.sent_origin: dict[tuple[int, int], tuple[int, int]] = {}
        self.dirty_ev = threading.Event()
        self.pending_aux = []
        self.chunks_generated = 0
        self.chunks_unloaded = 0

    def queue_aux_messages(self, msgs: list[tuple[int, bytes]]):
        """Queue immediate Aux messages (e.g. block damage/voxel delta) for this session."""
        if not msgs:
            return
        with self._lock:
            self.pending_aux.extend(msgs)
        self.dirty_ev.set()

    def pop_pending_aux(self) -> list[tuple[int, bytes]]:
        """Pop all queued immediate Aux messages."""
        with self._lock:
            if not self.pending_aux:
                return []
            out = self.pending_aux
            self.pending_aux = []
            return out

    def update_player_pos(self, x: float, y: float, z: float):
        if not (math.isfinite(x) and math.isfinite(z)):
            return
        with self._lock:
            old_cx, old_cz = snap_chunk(self.px), snap_chunk(self.pz)
            self.px = float(x)
            self.pz = float(z)
            new_cx, new_cz = snap_chunk(self.px), snap_chunk(self.pz)
            if (new_cx, new_cz) != (old_cx, old_cz):
                self.dirty_ev.set()

    def initial_coords(self):
        with self._lock:
            cx0 = snap_chunk(self.px)
            cz0 = snap_chunk(self.pz)
        return spiral_chunk_coords(cx0, cz0, self.init_radius)

    def refresh_far_chunks(self, min_dist_blocks: int = 80, limit: int = 6) -> int:
        """Unmark near-player chunks originally streamed from far away so they refresh once on approach."""
        with _LIVE_LOCK:
            port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(self.server_port))
            ovr_keys = set(port_ovr.keys()) if port_ovr else set()
        with self._lock:
            cx0 = snap_chunk(self.px)
            cz0 = snap_chunk(self.pz)
            cands: list[tuple[int, tuple[int, int]]] = []
            near_blk = min(6, self.stream_radius) * 16
            for c in self.sent_chunks:
                if c in ovr_keys:
                    continue
                ox, oz = self.sent_origin.get(c, (cx0, cz0))
                cx, cz = c
                if (
                    abs(cx - cx0) <= near_blk
                    and abs(cz - cz0) <= near_blk
                    and max(abs(cx - ox), abs(cz - oz)) >= min_dist_blocks
                    and max(abs(cx0 - ox), abs(cz0 - oz)) >= min_dist_blocks
                ):
                    d2 = (cx - cx0) ** 2 + (cz - cz0) ** 2
                    cands.append((d2, c))
            if not cands:
                return 0
            cands.sort(key=lambda it: it[0])
            refreshed = 0
            for _, c in cands[:limit]:
                self.sent_chunks.discard(c)
                refreshed += 1
            return refreshed

    def next_stream_batch(self, batch_size: int = 2, allow_unload: bool = True):
        """Return (new_chunk_msgs, unload_msgs) relative to current player coordinates."""
        with _LIVE_LOCK:
            port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(self.server_port))
            ovr_keys = set(port_ovr.keys()) if port_ovr else set()
        with self._lock:
            cx0 = snap_chunk(self.px)
            cz0 = snap_chunk(self.pz)
            sent_copy = set(self.sent_chunks)
            origin_copy = dict(self.sent_origin)

        # Find nearest unsent chunks inside stream_radius
        targets = spiral_chunk_coords(cx0, cz0, self.stream_radius)
        missing = [(cx, cz) for (cx, cz) in targets if (cx, cz) not in sent_copy][:batch_size]
        if len(missing) < batch_size:
            near_blk = min(5, self.stream_radius) * 16
            refresh_cap = min(3, batch_size - len(missing))
            refresh_cands = []
            for cx, cz in targets:
                if abs(cx - cx0) > near_blk or abs(cz - cz0) > near_blk:
                    continue
                if (cx, cz) not in sent_copy or (cx, cz) in missing or (cx, cz) in ovr_keys:
                    continue
                ox, oz = origin_copy.get((cx, cz), (cx0, cz0))
                if max(abs(cx - ox), abs(cz - oz)) >= 80 and max(abs(cx0 - ox), abs(cz0 - oz)) >= 80:
                    refresh_cands.append((cx, cz))
                    if len(refresh_cands) >= refresh_cap:
                        break
            if refresh_cands:
                missing.extend(refresh_cands)
        if len(missing) >= 2:
            self.cache.prewarm_coords(missing, max_workers=4)

        chunk_msgs = []
        for cx, cz in missing:
            body = get_chunk_msg_body_with_overrides(self.cache, self.server_port, cx, cz)
            chunk_msgs.append((0x0744D098, body))
        if self.server_port and missing:
            chunk_msgs.extend(get_override_deltas(self.server_port, missing))

        unload_msgs = []
        to_unload = []
        if allow_unload and len(sent_copy) > (self.stream_radius * 2 + 1) ** 2:
            max_blk = self.unload_radius * 16
            for cx, cz in sent_copy:
                if abs(cx - cx0) > max_blk or abs(cz - cz0) > max_blk:
                    to_unload.append((cx, cz))
            to_unload = to_unload[:batch_size]
            for cx, cz in to_unload:
                unload_msgs.append((0x00292A4A, build_unload_0x00292a4a(cx, cz)))

        if missing or to_unload:
            with self._lock:
                self.sent_chunks.update(missing)
                for c in missing:
                    self.sent_origin[c] = (cx0, cz0)
                self.chunks_generated += len(missing)
                for c in to_unload:
                    self.sent_chunks.discard(c)
                    self.sent_origin.pop(c, None)
                self.chunks_unloaded += len(to_unload)

        return chunk_msgs, unload_msgs

    def mark_sent(self, coords):
        with self._lock:
            cx0 = snap_chunk(self.px)
            cz0 = snap_chunk(self.pz)
            self.sent_chunks.update(coords)
            for c in coords:
                self.sent_origin.setdefault(c, (cx0, cz0))
            self.chunks_generated += len(coords)


# Global per-world chunk caches + live coordinate routing table
_WORLD_CACHES = {}
_WORLD_CACHES_LOCK = threading.Lock()
_LIVE_POSITIONS = {}  # (server_port, client_ip) -> (x, y, z) and server_port -> (x, y, z)
_LIVE_TRACKERS = {}   # (server_port, client_ip) -> [tracker, ...] and server_port -> [tracker, ...]
_LIVE_LOCK = threading.Lock()
_SESSION_SPAWNS: dict[tuple[int, str], tuple[float, float]] = {}
_SESSION_SPAWN_LOCK = threading.Lock()


def set_session_spawn(server_port: int, client_ip: str, x: float, z: float) -> None:
    """Record resolved Primary spawn (x, z) so Aux starts streaming around the exact spawn chunk."""
    p = int(server_port)
    ip = str(client_ip or "")
    fx, fz = float(x), float(z)
    with _SESSION_SPAWN_LOCK:
        _SESSION_SPAWNS[(p, ip)] = (fx, fz)
        _SESSION_SPAWNS[(p, "")] = (fx, fz)
    with _LIVE_LOCK:
        _LIVE_POSITIONS[(p, ip)] = (fx, 98.0, fz)
        _LIVE_POSITIONS[p] = (fx, 98.0, fz)


def get_session_spawn(server_port: int, client_ip: str = "") -> tuple[float, float] | None:
    """Return latest session spawn (x, z) set by Primary for this port/IP (or port fallback)."""
    p = int(server_port)
    ip = str(client_ip or "")
    with _SESSION_SPAWN_LOCK:
        return _SESSION_SPAWNS.get((p, ip)) or _SESSION_SPAWNS.get((p, ""))


_PRIMARY_WORLD_READY: dict[tuple[int, str], threading.Event] = {}
_PRIMARY_WORLD_READY_LOCK = threading.Lock()


def begin_primary_world_init(server_port: int, client_ip: str = "") -> threading.Event:
    """Register a fresh unset readiness Event for this Primary session before handshake/init."""
    p = int(server_port)
    ip = str(client_ip or "")
    ev = threading.Event()
    with _PRIMARY_WORLD_READY_LOCK:
        _PRIMARY_WORLD_READY[(p, ip)] = ev
        _PRIMARY_WORLD_READY[(p, "")] = ev
    return ev


def wait_primary_world_ready(
    server_port: int,
    client_ip: str = "",
    stop_event: threading.Event | None = None,
    timeout: float = 5.0,
) -> bool:
    """Wait until Primary flushes WorldConfig + Services + LocalPlayer (or stop_event/timeout)."""
    p = int(server_port)
    ip = str(client_ip or "")
    with _PRIMARY_WORLD_READY_LOCK:
        ev = _PRIMARY_WORLD_READY.get((p, ip)) or _PRIMARY_WORLD_READY.get((p, ""))
    if ev is None:
        return False
    deadline = time.monotonic() + max(0.0, float(timeout))
    while not ev.is_set():
        if stop_event is not None and stop_event.is_set():
            return False
        rem = deadline - time.monotonic()
        if rem <= 0:
            return ev.is_set()
        ev.wait(timeout=min(0.02, rem))
    return True


def get_world_chunk_cache(world_name: str, spawn_x: float = DEFAULT_SPAWN_X,
                          spawn_z: float = DEFAULT_SPAWN_Z,
                          biome: str = "highlands",
                          captured_chunks: dict[tuple[int, int], bytes] | None = None) -> ChunkCache:
    biome_eff = str(biome or "highlands")
    key = (str(world_name), biome_eff)
    with _WORLD_CACHES_LOCK:
        cache = _WORLD_CACHES.get(key)
    if cache is None:
        key_str = f"{world_name}:{biome_eff}"
        seed = sum((i + 1) * ord(ch) for i, ch in enumerate(key_str)) + 20261113
        gen = ProceduralTerrainGenerator(
            world_seed=seed, spawn_x=spawn_x, spawn_z=spawn_z, biome=biome_eff
        )
        gen.world_name = str(world_name)
        new_cache = ChunkCache(gen, max_entries=4096, captured_chunks=captured_chunks)
        with _WORLD_CACHES_LOCK:
            cache = _WORLD_CACHES.setdefault(key, new_cache)
    if captured_chunks and (cache.captured_chunks is None or cache._raw_captured_count != len(captured_chunks)):
        cache.set_captured_chunks(captured_chunks)
    cache.generator._chunk_cache = cache
    return cache


_PORT_CHUNK_CACHE: dict[int, ChunkCache] = {}


def prewarm_world_spawn(
    world_name: str,
    server_port: int,
    spawn_x: float = DEFAULT_SPAWN_X,
    spawn_z: float = DEFAULT_SPAWN_Z,
    biome: str = "",
    captured_chunks: dict[tuple[int, int], bytes] | None = None,
    radius: int = 4,
    max_workers: int = 1,
) -> int:
    """Pre-warm spawn spiral chunks (default radius=4 -> 81 chunks) in shared ChunkCache."""
    biome_eff = str(biome or WORLD_BIOME_BY_PORT.get(int(server_port), "highlands"))
    cache = get_world_chunk_cache(
        world_name, spawn_x=spawn_x, spawn_z=spawn_z, biome=biome_eff,
        captured_chunks=captured_chunks,
    )
    if server_port:
        with _LIVE_LOCK:
            _PORT_CHUNK_CACHE[int(server_port)] = cache
    coords = spiral_chunk_coords(snap_chunk(spawn_x), snap_chunk(spawn_z), radius)
    return cache.prewarm_coords(coords, max_workers=max_workers)


def create_session_tracker(world_name: str, server_port: int, client_ip: str,
                           spawn_x: float = DEFAULT_SPAWN_X,
                           spawn_z: float = DEFAULT_SPAWN_Z,
                           biome: str = "",
                           captured_chunks: dict[tuple[int, int], bytes] | None = None,
                           init_radius: int = 4,
                           stream_radius: int = 9,
                           unload_radius: int = 13) -> ChunkSessionTracker:
    biome_eff = str(biome or WORLD_BIOME_BY_PORT.get(int(server_port), "highlands"))
    cache = get_world_chunk_cache(
        world_name, spawn_x=spawn_x, spawn_z=spawn_z, biome=biome_eff,
        captured_chunks=captured_chunks,
    )
    sp_set = get_session_spawn(server_port, client_ip)
    if sp_set is not None:
        sx, sz = float(sp_set[0]), float(sp_set[1])
    else:
        sx, sz = float(spawn_x), float(spawn_z)
    tracker = ChunkSessionTracker(
        cache, spawn_x=sx, spawn_z=sz,
        init_radius=init_radius, stream_radius=stream_radius, unload_radius=unload_radius,
        server_port=server_port,
    )
    with _LIVE_LOCK:
        _PORT_CHUNK_CACHE[int(server_port)] = cache
        _LIVE_TRACKERS.setdefault((server_port, client_ip), []).append(tracker)
        _LIVE_TRACKERS.setdefault(server_port, []).append(tracker)
    return tracker


def unregister_session_tracker(server_port: int, client_ip: str, tracker: ChunkSessionTracker):
    with _LIVE_LOCK:
        for k in ((server_port, client_ip), server_port):
            lst = _LIVE_TRACKERS.get(k)
            if lst and tracker in lst:
                lst.remove(tracker)


def publish_player_position(server_port: int, client_ip: str, x: float, y: float, z: float):
    """Called from Primary world MovementUpdate handler to steer Aux chunk streaming."""
    with _LIVE_LOCK:
        _LIVE_POSITIONS[(server_port, client_ip)] = (x, y, z)
        _LIVE_POSITIONS[server_port] = (x, y, z)
        targets = list(_LIVE_TRACKERS.get((server_port, client_ip)) or _LIVE_TRACKERS.get(server_port) or [])
    for tr in targets:
        tr.update_player_pos(x, y, z)


_WORLD_BLOCK_DAMAGE: dict[int, dict[tuple[int, int, int], int]] = {}
_WORLD_BLOCK_OVERRIDES: dict[int, dict[tuple[int, int], dict[tuple[int, int], tuple[int, int, int]]]] = {}
_WORLD_OVR_SAVE_LOCK = threading.Lock()
_WORLD_OVR_PATHS: dict[int, str] = {}


def load_world_overrides(server_port: int, path: str) -> int:
    """Load persisted world block overrides from JSON into `_WORLD_BLOCK_OVERRIDES[server_port]`."""
    p_int = int(server_port)
    if not path or not os.path.isfile(path):
        return 0
    try:
        with open(path, "r", encoding="utf-8") as rf:
            raw = json.load(rf)
        if not isinstance(raw, dict):
            return 0
        loaded: dict[tuple[int, int], dict[tuple[int, int], tuple[int, int, int]]] = {}
        total_v = 0
        for ck_s, rows in raw.items():
            if not isinstance(rows, list) or "," not in str(ck_s):
                continue
            parts = str(ck_s).split(",", 1)
            cx_k, cz_k = int(parts[0]), int(parts[1])
            c_map: dict[tuple[int, int], tuple[int, int, int]] = {}
            for r in rows:
                if isinstance(r, (list, tuple)) and len(r) >= 5:
                    c_map[(int(r[0]), int(r[1]))] = (int(r[2]), int(r[3]), int(r[4]))
                    total_v += 1
            if c_map:
                loaded[(cx_k, cz_k)] = c_map
        if loaded:
            with _LIVE_LOCK:
                cur = _WORLD_BLOCK_OVERRIDES.setdefault(p_int, {})
                cur.update(loaded)
        return total_v
    except Exception:
        return 0


def save_world_overrides(server_port: int, path: str | None = None) -> bool:
    """Atomically persist `_WORLD_BLOCK_OVERRIDES[server_port]` if a file path is registered."""
    p_int = int(server_port)
    dest = str(path or _WORLD_OVR_PATHS.get(p_int) or "").strip()
    if not dest:
        return False
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(p_int)
        if not port_ovr:
            return False
        serial: dict[str, list[list[int]]] = {}
        for (cx_k, cz_k), c_map in port_ovr.items():
            rows = [[int(cy_k), int(idx_k), int(v[0]), int(v[1]), int(v[2])] for (cy_k, idx_k), v in c_map.items()]
            if rows:
                serial[f"{cx_k},{cz_k}"] = rows
    with _WORLD_OVR_SAVE_LOCK:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = f"{dest}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as wf:
                json.dump(serial, wf, separators=(",", ":"))
            os.replace(tmp, dest)
            return True
        except Exception:
            if os.path.exists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            return False


def register_world_override_persistence(server_port: int, path: str) -> int:
    """Bind a world port's voxel overrides to a JSON file on disk and load any saved edits."""
    p_int = int(server_port)
    _WORLD_OVR_PATHS[p_int] = str(path)
    return load_world_overrides(p_int, path)


def publish_block_messages(server_port: int, client_ip: str, msgs: list[tuple[int, bytes]]):
    """Push immediate Aux block damage / voxel delta messages to ALL active sessions in the same world."""
    if not msgs:
        return
    with _LIVE_LOCK:
        targets = list(_LIVE_TRACKERS.get(server_port) or _LIVE_TRACKERS.get((server_port, client_ip)) or [])
    for tr in targets:
        tr.queue_aux_messages(msgs)


def get_override_deltas(server_port: int, chunk_coords: list[tuple[int, int]]) -> list[tuple[int, bytes]]:
    """Build 0x0f1c50fa delta messages for any stored player block edits inside chunk_coords."""
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(server_port)
        if not port_ovr:
            return []
        snap: list[tuple[int, int, int, list[tuple[int, int, int, int]]]] = []
        for cx, cz in chunk_coords:
            c_map = port_ovr.get((cx, cz))
            if not c_map:
                continue
            by_cy: dict[int, list[tuple[int, int, int, int]]] = {}
            for (cy, idx), (mat, p2, p3) in c_map.items():
                by_cy.setdefault(cy, []).append((idx, mat, p2, p3))
            for cy, updates in sorted(by_cy.items()):
                snap.append((cx, cy, cz, updates))
    return [(0x0F1C50FA, build_subchunk_delta_0x0f1c50fa(cx, cy, cz, updates)) for cx, cy, cz, updates in snap]


def _patch_kiwid_blob_with_overrides(vox: bytes, by_sub: dict[int, list[tuple[int, int, int, int]]]) -> bytes | None:
    """Apply `{sub_i: [(idx, mat, p2, p3), ...]}` overrides to a decompressed `kiwid` v23/v29 blob."""
    if len(vox) < 25 or vox[:5] != b"kiwid" or not by_sub:
        return None
    ver = struct.unpack_from("<I", vox, 5)[0]
    cnt = struct.unpack_from("<I", vox, 17)[0]
    off = 21
    for _ in range(cnt):
        for _ in range(4):
            _, off = _read_uleb(vox, off)
    if off + 4 > len(vox):
        return None
    extra_cnt = struct.unpack_from("<I", vox, off)[0]
    if extra_cnt != 0:
        return None
    off += 4

    out = bytearray(vox[:off])
    magic = b"kiwic" + struct.pack("<I", ver)
    changed = False
    for sub_i in range(16):
        if off + 5 > len(vox) or vox[off:off + 5] != b"kiwic":
            return None
        sver = struct.unpack_from("<I", vox, off + 5)[0]
        flag_off = off + (83 if sver >= 29 else 73)
        arr_off = flag_off + 4
        if arr_off > len(vox):
            return None
        flag = struct.unpack_from("<I", vox, flag_off)[0]
        if flag != 0 and arr_off + 0x8000 <= len(vox):
            after_arr = arr_off + 0x8000
        else:
            after_arr = arr_off
        if sub_i < 15:
            nxt = vox.find(magic, after_arr)
            if nxt < 0:
                nxt = vox.find(b"kiwic", after_arr)
            if nxt < 0:
                return None
        else:
            nxt = len(vox)

        edits = by_sub.get(sub_i)
        if not edits:
            out += vox[off:nxt]
            off = nxt
            continue

        if flag == 0 or arr_off + 0x8000 > len(vox):
            if not any(int(m) != 0 for _, m, _, _ in edits):
                out += vox[off:nxt]
                off = nxt
                continue
            p1 = array.array("H", [0]) * 4096
            p2_arr = array.array("I", [0]) * 4096
            p3_arr = array.array("H", [15]) * 4096
            new_flag = 1
        else:
            p1 = array.array("H")
            p1.frombytes(vox[arr_off:arr_off + 0x2000])
            p2_arr = array.array("I")
            p2_arr.frombytes(vox[arr_off + 0x2000:arr_off + 0x6000])
            p3_arr = array.array("H")
            p3_arr.frombytes(vox[arr_off + 0x6000:arr_off + 0x8000])
            new_flag = flag

        for idx, mat, p2_v, p3_v in edits:
            if 0 <= idx < 4096:
                p1[idx] = int(mat) & 0xFFFF
                p2_arr[idx] = int(p2_v) & 0xFFFFFFFF
                p3_arr[idx] = int(p3_v) & 0xFFFF

        out += vox[off:flag_off]
        out += struct.pack("<I", new_flag)
        out += p1.tobytes()
        out += p2_arr.tobytes()
        out += p3_arr.tobytes()
        out += vox[after_arr:nxt]
        off = nxt
        changed = True

    if off != len(vox) or not changed:
        return None
    return bytes(out)


def patch_chunk_body_with_overrides(body: bytes, c_ovr: dict[tuple[int, int], tuple[int, int, int]]) -> bytes:
    """Bake chunk block overrides `(cy, idx) -> (mat, p2, p3)` directly into a `0x0744D098` payload."""
    if not body or not c_ovr:
        return body
    by_sub: dict[int, list[tuple[int, int, int, int]]] = {}
    for (cy, idx), (mat, p2_v, p3_v) in c_ovr.items():
        sub_i = int(cy) >> 4
        if 0 <= sub_i < 16:
            by_sub.setdefault(sub_i, []).append((int(idx), int(mat), int(p2_v), int(p3_v)))
    if not by_sub:
        return body

    out = bytearray()
    p = 0
    n = len(body)
    replaced = False
    while p < n:
        tag = body[p]
        p += 1
        out.append(tag)
        if tag == 0x0F:
            out += body[p:]
            break
        wt = tag & 7
        fid = tag >> 3
        if wt in (0, 1):
            pass
        elif wt in (2, 3):
            start = p
            _, p = _read_uleb(body, p)
            out += body[start:p]
        elif wt == 4:
            out += body[p:p + 4]
            p += 4
        elif wt == 5:
            out += body[p:p + 8]
            p += 8
        elif wt == 6:
            ln, p = _read_uleb(body, p)
            blob = body[p:p + ln]
            p += ln
            if fid == 2 and not replaced:
                try:
                    vox = zlib.decompressobj(15).decompress(blob)
                    nvox = _patch_kiwid_blob_with_overrides(vox, by_sub)
                    if nvox is not None:
                        comp = zlib.compressobj(6, zlib.DEFLATED, 15)
                        blob = comp.compress(nvox) + comp.flush(zlib.Z_SYNC_FLUSH)
                        replaced = True
                except Exception:
                    pass
            out += uleb_enc(len(blob)) + blob
        else:
            out += body[p:]
            break
    return bytes(out) if replaced else body


def chunk_has_overrides(server_port: int, cx: int, cz: int) -> bool:
    """Return True if chunk `(cx, cz)` has any persisted/live player block overrides."""
    if not server_port:
        return False
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(server_port))
        return bool(port_ovr and port_ovr.get((int(cx), int(cz))))


def get_chunk_msg_body_with_overrides(cache: ChunkCache, server_port: int, cx: int, cz: int) -> bytes:
    """Fetch `0x0744D098` chunk body from `cache` with any live/persisted overrides baked in."""
    body = cache.get_chunk_msg_body(cx, cz)
    if not server_port:
        return body
    c_ovr = None
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(server_port))
        if port_ovr:
            raw_c = port_ovr.get((int(cx), int(cz)))
            if raw_c:
                c_ovr = dict(raw_c)
    if not c_ovr:
        return body
    return patch_chunk_body_with_overrides(body, c_ovr)


def handle_client_block_rpc(
    server_port: int,
    client_ip: str,
    rpc_body: bytes,
    sender_eid: int = 0,
    max_block_hp: int = 3,
    place_mat: int = MAT_COLOR,
    place_p2: int = 0x708C939E,
    allow_modify_bedrock: bool = False,
    safe_spawn_xz: tuple[float, float] | None = None,
    safe_radius: float = 0.0,
    is_hub: bool = False,
    cornerstone_box: tuple[int, int, int, int] | None = None,
    broken_ores_out: list[tuple[int, int]] | None = None,
    chunk_cache: ChunkCache | None = None,
) -> tuple[str, int, int]:
    """Process C2S ReceiveItemRPCFromClient mining/building RPC and queue Aux feedback.

    Returns (method_name, coord_count, aux_msg_count).
    """
    method, coords = parse_item_rpc_blocks(rpc_body)
    if not method or not coords:
        return method, 0, 0
    if method == "SetTarget":
        return method, len(coords), 0

    def _can_edit_block(wx: int, wz: int) -> bool:
        if cornerstone_box is not None:
            cs_x0, cs_z0, cs_x1, cs_z1 = cornerstone_box
            if int(cs_x0) <= wx <= int(cs_x1) and int(cs_z0) <= wz <= int(cs_z1):
                return True
        if is_hub and (-112 <= wx <= 240 and -144 <= wz <= 256):
            return False
        if safe_spawn_xz is not None and float(safe_radius) > 0.0:
            if math.hypot(float(wx) - float(safe_spawn_xz[0]), float(wz) - float(safe_spawn_xz[1])) < float(safe_radius):
                return False
        return True

    aux_msgs: list[tuple[int, bytes]] = []
    sub_batches: dict[tuple[int, int, int], dict[int, tuple[int, int, int]]] = {}
    need_base_ore_check: list[tuple[int, int, int]] = []
    resolved_cc = chunk_cache

    with _LIVE_LOCK:
        dmg_map = _WORLD_BLOCK_DAMAGE.setdefault(server_port, {})
        ovr_map = _WORLD_BLOCK_OVERRIDES.setdefault(server_port, {})

        def _record_destroyed_ore(wx_o: int, wy_o: int, wz_o: int, cx_o: int, cy_o: int, cz_o: int, idx_o: int) -> None:
            if broken_ores_out is None:
                return
            c_existing = ovr_map.get((cx_o, cz_o))
            prev_ov = c_existing.get((cy_o, idx_o)) if c_existing else None
            if prev_ov is not None:
                if int(prev_ov[0]) == MAT_ORE:
                    broken_ores_out.append((MAT_ORE, int(prev_ov[1])))
            else:
                need_base_ore_check.append((wx_o, wy_o, wz_o))

        if method == "DamageBlocks":
            for wx, wy, wz in coords:
                if not (0 <= wy < 256):
                    continue
                if wy <= 2 and not allow_modify_bedrock:
                    continue
                if not _can_edit_block(wx, wz):
                    continue
                cur = dmg_map.get((wx, wy, wz), 0) + 1
                if cur >= max_block_hp:
                    dmg_map.pop((wx, wy, wz), None)
                    aux_msgs.append((0x04FC4D4C, build_block_damage_0x04fc4d4c(wx, wy, wz, dmg=-cur)))
                    cx, cy, cz = (wx // 16) * 16, (wy // 16) * 16, (wz // 16) * 16
                    idx = ((wy - cy) << 8) | ((wz - cz) << 4) | (wx - cx)
                    _record_destroyed_ore(wx, wy, wz, cx, cy, cz, idx)
                    # Real 461 capture uses p3=0x0F (sky light 15) when clearing blocks to air
                    ovr_map.setdefault((cx, cz), {})[(cy, idx)] = (MAT_AIR, P2_ZERO, 15)
                    sub_batches.setdefault((cx, cy, cz), {})[idx] = (MAT_AIR, P2_ZERO, 15)
                else:
                    dmg_map[(wx, wy, wz)] = cur
                    aux_msgs.append((
                        0x04FC4D4C,
                        build_block_damage_0x04fc4d4c(
                            wx, wy, wz, dmg=cur, max_hp=max_block_hp,
                            attacker_eid=(sender_eid or None),
                        ),
                    ))

        elif method == "ConfirmBlockDestruction":
            for wx, wy, wz in coords:
                if not (0 <= wy < 256):
                    continue
                if wy <= 2 and not allow_modify_bedrock:
                    continue
                if not _can_edit_block(wx, wz):
                    continue
                prev = dmg_map.pop((wx, wy, wz), 0)
                aux_msgs.append((0x04FC4D4C, build_block_damage_0x04fc4d4c(wx, wy, wz, dmg=-max(1, prev))))
                cx, cy, cz = (wx // 16) * 16, (wy // 16) * 16, (wz // 16) * 16
                idx = ((wy - cy) << 8) | ((wz - cz) << 4) | (wx - cx)
                _record_destroyed_ore(wx, wy, wz, cx, cy, cz, idx)
                ovr_map.setdefault((cx, cz), {})[(cy, idx)] = (MAT_AIR, P2_ZERO, 15)
                sub_batches.setdefault((cx, cy, cz), {})[idx] = (MAT_AIR, P2_ZERO, 15)

        elif method == "SetPlacement":
            place_coords: list[tuple[int, int, int]] = []
            if len(coords) >= 2:
                x0, y0, z0 = coords[0]
                x1, y1, z1 = coords[1]
                dx = abs(x1 - x0) + 1
                dy = abs(y1 - y0) + 1
                dz = abs(z1 - z0) + 1
                if dx * dy * dz <= 256:
                    for wx in range(min(x0, x1), max(x0, x1) + 1):
                        for wy in range(min(y0, y1), max(y0, y1) + 1):
                            for wz in range(min(z0, z1), max(z0, z1) + 1):
                                place_coords.append((wx, wy, wz))
                else:
                    place_coords.append((x0, y0, z0))
            else:
                place_coords.extend(coords)

            p_mat = int(place_mat) if int(place_mat) > 0 else MAT_COLOR
            p_p2 = int(place_p2)
            for wx, wy, wz in place_coords:
                if not (0 <= wy < 256):
                    continue
                if wy <= 2 and not allow_modify_bedrock:
                    continue
                if not _can_edit_block(wx, wz):
                    continue
                dmg_map.pop((wx, wy, wz), None)
                cx, cy, cz = (wx // 16) * 16, (wy // 16) * 16, (wz // 16) * 16
                idx = ((wy - cy) << 8) | ((wz - cz) << 4) | (wx - cx)
                ovr_map.setdefault((cx, cz), {})[(cy, idx)] = (p_mat, p_p2, 0)
                sub_batches.setdefault((cx, cy, cz), {})[idx] = (p_mat, p_p2, 0)

        if need_base_ore_check and resolved_cc is None:
            tr_list = _LIVE_TRACKERS.get((server_port, client_ip)) or _LIVE_TRACKERS.get(server_port) or []
            if tr_list:
                resolved_cc = tr_list[0].cache
            else:
                resolved_cc = _PORT_CHUNK_CACHE.get(int(server_port))

    if need_base_ore_check and resolved_cc is not None and broken_ores_out is not None:
        for owx, owy, owz in need_base_ore_check:
            omat, op2 = resolved_cc.get_voxel_mat_p2(owx, owy, owz)
            if int(omat) == MAT_ORE:
                broken_ores_out.append((MAT_ORE, int(op2)))

    for (cx, cy, cz), idx_map in sorted(sub_batches.items()):
        updates = [(idx, mat, p2, p3) for idx, (mat, p2, p3) in sorted(idx_map.items())]
        aux_msgs.append((0x0F1C50FA, build_subchunk_delta_0x0f1c50fa(cx, cy, cz, updates)))

    if aux_msgs:
        publish_block_messages(server_port, client_ip, aux_msgs)
    if sub_batches and int(server_port) in _WORLD_OVR_PATHS:
        save_world_overrides(int(server_port))
    return method, len(coords), len(aux_msgs)


def is_world_voxel_air(server_port: int, wx: int, wy: int, wz: int, terrain_gen=None) -> bool:
    """Return True strictly if (wx, wy, wz) is currently air (never overwrite solid terrain/structures)."""
    iwx, iwy, iwz = int(wx), int(wy), int(wz)
    if iwy < 2 or iwy >= 254:
        return False
    cx, cy, cz = (iwx // 16) * 16, (iwy // 16) * 16, (iwz // 16) * 16
    idx = ((iwy - cy) << 8) | ((iwz - cz) << 4) | (iwx - cx)
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(server_port))
        if port_ovr:
            ov = port_ovr.get((cx, cz), {}).get((cy, idx))
            if ov is not None:
                return int(ov[0]) == 0
    cc = getattr(terrain_gen, "_chunk_cache", None) if terrain_gen is not None else None
    if cc is not None:
        mat = cc.get_voxel_mat(iwx, iwy, iwz)
        return mat in (0, 5, 59)
    if terrain_gen is not None and hasattr(terrain_gen, "surface_info_at"):
        sinfo = terrain_gen.surface_info_at(iwx, iwz)
        return iwy > int(sinfo.get("y", 0))
    return False


def apply_world_voxels(
    server_port: int,
    client_ip: str,
    voxels: list[tuple[int, int, int, int, int, int]],
) -> int:
    """Apply (wx, wy, wz, mat, p2, p3) voxels into live overrides and push 0x0F1C50FA Aux deltas."""
    if not voxels:
        return 0
    sub_batches: dict[tuple[int, int, int], dict[int, tuple[int, int, int]]] = {}
    with _LIVE_LOCK:
        dmg_map = _WORLD_BLOCK_DAMAGE.setdefault(server_port, {})
        ovr_map = _WORLD_BLOCK_OVERRIDES.setdefault(server_port, {})
        for wx, wy, wz, mat, p2, p3 in voxels:
            if not (0 <= wy < 256):
                continue
            dmg_map.pop((wx, wy, wz), None)
            cx, cy, cz = (wx // 16) * 16, (wy // 16) * 16, (wz // 16) * 16
            idx = ((wy - cy) << 8) | ((wz - cz) << 4) | (wx - cx)
            val = (int(mat), int(p2), int(p3))
            ovr_map.setdefault((cx, cz), {})[(cy, idx)] = val
            sub_batches.setdefault((cx, cy, cz), {})[idx] = val
    aux_msgs: list[tuple[int, bytes]] = []
    for (cx, cy, cz), idx_map in sorted(sub_batches.items()):
        updates = [(idx, mat, p2, p3) for idx, (mat, p2, p3) in sorted(idx_map.items())]
        aux_msgs.append((0x0F1C50FA, build_subchunk_delta_0x0f1c50fa(cx, cy, cz, updates)))
    if aux_msgs and client_ip:
        publish_block_messages(server_port, client_ip, aux_msgs)
    if sub_batches and int(server_port) in _WORLD_OVR_PATHS:
        save_world_overrides(int(server_port))
    return len(aux_msgs)


def carve_explosion_crater(
    server_port: int,
    client_ip: str,
    terrain_gen,
    cx: float,
    cy: float,
    cz: float,
    radius: float = 3.5,
    *,
    spawn_x: float = DEFAULT_SPAWN_X,
    spawn_z: float = DEFAULT_SPAWN_Z,
    safe_radius: float = 22.0,
    is_hub: bool = False,
    broken_ores_out: list[tuple[int, int]] | None = None,
) -> int:
    """Carve a bomb crater of radius around (cx, cy, cz), emitting 0x0F1C50FA (p3=15) & respecting safe zones."""
    if is_hub and (-112.0 <= cx <= 240.0 and -144.0 <= cz <= 256.0):
        return 0
    if math.hypot(cx - spawn_x, cz - spawn_z) < safe_radius:
        return 0
    r = max(1.0, float(radius))
    r2 = r * r
    x0, x1 = int(math.floor(cx - r)), int(math.ceil(cx + r))
    y0, y1 = max(2, int(math.floor(cy - r))), min(251, int(math.ceil(cy + r)))
    z0, z1 = int(math.floor(cz - r)), int(math.ceil(cz + r))
    if y1 < y0:
        return 0

    cc = getattr(terrain_gen, "_chunk_cache", None) if terrain_gen is not None else None
    with _LIVE_LOCK:
        port_ovr = _WORLD_BLOCK_OVERRIDES.get(int(server_port)) or {}
        ovr_snap = {ck: dict(cmap) for ck, cmap in port_ovr.items()}

    voxels: list[tuple[int, int, int, int, int, int]] = []
    for wx in range(x0, x1 + 1):
        dx = (wx + 0.5) - cx
        chk_x = (wx // 16) * 16
        lx = wx & 15
        for wz in range(z0, z1 + 1):
            dz = (wz + 0.5) - cz
            if dx * dx + dz * dz > r2:
                continue
            chk_z = (wz // 16) * 16
            lz = wz & 15
            c_ovr = ovr_snap.get((chk_x, chk_z))
            for wy in range(y0, y1 + 1):
                dy = (wy + 0.5) - cy
                if dx * dx + dy * dy + dz * dz > r2:
                    continue
                chk_y = (wy // 16) * 16
                idx = ((wy & 15) << 8) | (lz << 4) | lx
                ov = c_ovr.get((chk_y, idx)) if c_ovr else None
                if ov is not None:
                    mat = int(ov[0])
                    p2_v = int(ov[1])
                elif cc is not None:
                    mat, p2_v = cc.get_voxel_mat_p2(wx, wy, wz)
                elif terrain_gen is not None and hasattr(terrain_gen, "surface_info_at"):
                    ty = int(terrain_gen.surface_info_at(wx, wz).get("y", 0))
                    mat, p2_v = (MAT_STONE, 0) if wy <= ty else (0, 0)
                elif terrain_gen is not None:
                    ty, _, _ = terrain_gen.height_at(wx, wz)
                    mat, p2_v = (MAT_STONE, 0) if wy <= int(ty) else (0, 0)
                else:
                    mat, p2_v = (MAT_STONE, 0)
                if mat not in (0, 5, 59, MAT_BEDROCK, MAT_WATER, MAT_WATER_DEEP):
                    voxels.append((wx, wy, wz, MAT_AIR, P2_ZERO, 15))
                    if broken_ores_out is not None and mat == MAT_ORE:
                        broken_ores_out.append((MAT_ORE, p2_v))

    if voxels:
        apply_world_voxels(server_port, client_ip, voxels)
    return len(voxels)


def collect_box_block_overrides(
    server_port: int,
    x0: int,
    y0: int,
    z0: int,
    x1: int,
    y1: int,
    z1: int,
) -> list[tuple[int, int, int, int, int, int]]:
    """Snapshot current live block overrides within [x0..x1, y0..y1, z0..z1] for cornerstone persistence."""
    out: list[tuple[int, int, int, int, int, int]] = []
    cx_lo = (int(x0) // 16) * 16
    cx_hi = (int(x1) // 16) * 16
    cz_lo = (int(z0) // 16) * 16
    cz_hi = (int(z1) // 16) * 16
    with _LIVE_LOCK:
        ovr_map = _WORLD_BLOCK_OVERRIDES.get(server_port) or {}
        for cx in range(cx_lo, cx_hi + 1, 16):
            for cz in range(cz_lo, cz_hi + 1, 16):
                chunk_ovr = ovr_map.get((cx, cz))
                if not chunk_ovr:
                    continue
                for (cy, idx), (mat, p2, p3) in chunk_ovr.items():
                    wx = cx + (idx & 15)
                    wz = cz + ((idx >> 4) & 15)
                    wy = cy + ((idx >> 8) & 15)
                    if x0 <= wx <= x1 and y0 <= wy <= y1 and z0 <= wz <= z1:
                        out.append((wx, wy, wz, int(mat), int(p2), int(p3)))
    return out


def _uleb_dec(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, pos


def infer_spawn_from_aux(raw_aux_frames, default=(DEFAULT_SPAWN_X, DEFAULT_SPAWN_Z)) -> tuple[float, float]:
    """Infer spawn plateau center (x, z) from recorded aux manifest/chunks."""
    if not raw_aux_frames:
        return default
    try:
        cfb = twn_stream.CFB128Stream()
        decomp = zlib.decompressobj(15)
        coords = []
        for frame in raw_aux_frames[:4]:
            if len(frame) < 5:
                continue
            ln, fl = struct.unpack_from("<IB", frame, 0)
            pt = twn_stream.strip_padding(cfb.decrypt(frame[5:5 + ln]))
            if fl & 1:
                pt = decomp.decompress(pt)
            for mid, body in twn_stream.parse_messages(pt):
                if mid == 0x0688C5F2 and len(body) >= 3 and body[0] == 0x1F:
                    n, p = _uleb_dec(body, 1)
                    for _ in range(n):
                        if body[p:p + 5] != MANIFEST_ENTRY_PREFIX:
                            break
                        p += 5
                        cx = cz = 0
                        while p < len(body):
                            tag = body[p]
                            p += 1
                            if tag == 0x0F:
                                break
                            fid, wt = tag >> 3, tag & 7
                            v, p = _uleb_dec(body, p)
                            sv = -((v + 1) >> 1) if (wt == 2 and (v & 1)) else (v >> 1 if wt == 2 else v)
                            if fid == 0:
                                cx = sv
                            elif fid == 2:
                                cz = sv
                        coords.append((cx, cz))
                elif mid == 0x0744D098:
                    p = 0
                    cx = cz = 0
                    while p < len(body):
                        tag = body[p]
                        if tag == 0x0F:
                            break
                        fid, wt = tag >> 3, tag & 7
                        p += 1
                        if wt in (2, 3):
                            v, p = _uleb_dec(body, p)
                            sv = -((v + 1) >> 1) if (wt == 2 and (v & 1)) else (v >> 1 if wt == 2 else v)
                            if fid == 0:
                                cx = sv
                            elif fid == 1:
                                cz = sv
                        else:
                            break
                    coords.append((cx, cz))
            if len(coords) >= 8:
                break
        if coords:
            avg_x = sum(c[0] for c in coords) / len(coords) + 8.0
            avg_z = sum(c[1] for c in coords) / len(coords) + 8.0
            return avg_x, avg_z
    except Exception:
        pass
    return default


# =========================================================================
# 5. Aux CFB-128 流封装 + 内置自检
# =========================================================================
def encrypt_aux_messages(cfb: twn_stream.CFB128Stream, messages) -> bytes:
    plain = twn_stream.build_frame_plain(messages)
    ct = cfb.encrypt(plain)
    return struct.pack("<IB", len(ct), 0) + ct


def _read_uleb(buf: bytes, off: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[off]
        off += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, off
        shift += 7


def verify_kiwid_v23_blob(vox: bytes) -> dict:
    """Strictly parse a kiwid v23 blob (including cnt & scnt/dcnt entries) and assert integrity."""
    if len(vox) < 25 or vox[:5] != b"kiwid":
        raise ValueError("invalid kiwid header")
    ver, u1, u2, cnt = struct.unpack_from("<IIII", vox, 5)
    if ver != 23:
        raise ValueError(f"expected kiwid ver=23, got {ver}")
    off = 21
    for _ in range(cnt):
        for _ in range(4):
            _, off = _read_uleb(vox, off)
    extra_cnt = struct.unpack_from("<I", vox, off)[0]
    off += 4 + extra_cnt * 4
    total_voxels = 0
    nonempty_subs = 0
    scnt_total = 0
    surf_mats = set()
    surf_pairs = set()
    col_top = [-1] * 256
    col_mat = [0] * 256
    col_p2 = [0] * 256

    for sub_i in range(16):
        if vox[off:off + 5] != b"kiwic":
            raise ValueError(f"missing kiwic magic at sub={sub_i}")
        sver = struct.unpack_from("<I", vox, off + 5)[0]
        if sver != 23:
            raise ValueError(f"expected kiwic ver=23 at sub={sub_i}, got {sver}")
        off += 9 + 64
        flag = struct.unpack_from("<I", vox, off)[0]
        off += 4
        if flag != 0:
            nonempty_subs += 1
            p1 = struct.unpack_from("<4096H", vox, off)
            p2 = struct.unpack_from("<4096I", vox, off + 0x2000)
            nz = 0
            y_base = sub_i * 16
            for idx, v in enumerate(p1):
                if v != 0:
                    nz += 1
                    if v != MAT_WATER:
                        wy = y_base + (idx >> 8)
                        xz = idx & 255
                        if wy >= col_top[xz]:
                            col_top[xz] = wy
                            col_mat[xz] = v
                            col_p2[xz] = p2[idx]
            if nz != flag:
                raise ValueError(f"sub={sub_i} flag={flag} != actual nonzero={nz}")
            total_voxels += nz
            off += 0x8000
        # scnt, dcnt (varint)
        scnt, off = _read_uleb(vox, off)
        scnt_total += scnt
        for _ in range(scnt):
            bx, by, bz = vox[off], vox[off + 1], vox[off + 2]
            off += 3
            if (bx | by | bz) & 1 or bx >= 32 or by >= 32 or bz >= 32:
                raise ValueError(f"invalid scnt local coord {(bx, by, bz)} at sub={sub_i}")
            sl, off = _read_uleb(vox, off)
            if off + sl > len(vox):
                raise ValueError(f"truncated scnt sdata at sub={sub_i}")
            off += sl
        dcnt, off = _read_uleb(vox, off)
        if dcnt != 0:
            raise ValueError(f"unexpected non-zero dcnt={dcnt} at sub={sub_i}")

    for xz in range(256):
        if col_mat[xz]:
            surf_mats.add(col_mat[xz])
            surf_pairs.add((col_mat[xz], col_p2[xz]))

    if off != len(vox):
        raise ValueError(f"trailing kiwid bytes {off}/{len(vox)}")
    return {
        "nonempty_subs": nonempty_subs,
        "total_voxels": total_voxels,
        "scnt_total": scnt_total,
        "cnt": cnt,
        "surf_mats": surf_mats,
        "surf_pairs": surf_pairs,
    }


def compare_fidelity(coords, gen: ProceduralTerrainGenerator):
    """Quantitative Stage B3 fidelity comparison: Generator v2 vs captured adv_live chunks."""
    mats_v2 = set()
    pairs_v2 = set()
    scnt_v2 = 0
    vox_total_v2 = 0
    t0 = time.perf_counter()
    for cx, cz in coords:
        vox = gen.generate_kiwid_v23(cx, cz)
        info = verify_kiwid_v23_blob(vox)
        mats_v2 |= info["surf_mats"]
        pairs_v2 |= info["surf_pairs"]
        scnt_v2 += info["scnt_total"]
        vox_total_v2 += info["total_voxels"]
    dt_ms = (time.perf_counter() - t0) * 1000.0
    print(
        f"[B3 Generator v2] chunks={len(coords)} time={dt_ms:.1f}ms ({dt_ms/len(coords):.2f}ms/chunk) "
        f"surf_mats={len(mats_v2)} {sorted(mats_v2)} unique_surf_(mat,p2)={len(pairs_v2)} "
        f"scnt_total={scnt_v2} ({scnt_v2/len(coords):.2f}/chunk)"
    )

    adv_raw = os.path.join(
        os.path.dirname(os.path.abspath(__file__)), "world_assets", "adventure_live_aux.raw"
    )
    if os.path.isfile(adv_raw):
        frames = twn_stream.decrypt_frames(open(adv_raw, "rb").read())
        z = zlib.decompressobj(15)
        mats_ref = set()
        pairs_ref = set()
        scnt_ref = 0
        ref_cnt = 0
        for fl, fr in frames:
            bf = twn_stream.strip_padding(fr)
            if fl & 1:
                try:
                    bf = z.decompress(bf) if bf else b""
                except zlib.error:
                    break
            for mid, body in twn_stream.parse_messages(bf):
                if mid != 0x0744D098:
                    continue
                p = 0
                cblob = None
                while p < len(body):
                    tag = body[p]
                    if tag == 0x0F:
                        break
                    fid, wt = tag >> 3, tag & 7
                    p += 1
                    if wt in (2, 3):
                        _, p = _read_uleb(body, p)
                    elif wt == 6:
                        ln, p = _read_uleb(body, p)
                        if fid == 2:
                            cblob = body[p:p + ln]
                        break
                    else:
                        break
                if not cblob:
                    continue
                try:
                    vox = zlib.decompressobj(15).decompress(cblob)
                    if not vox.startswith(b"kiwid"):
                        continue
                    info = verify_kiwid_v23_blob(vox)
                    mats_ref |= info["surf_mats"]
                    pairs_ref |= info["surf_pairs"]
                    scnt_ref += info["scnt_total"]
                    ref_cnt += 1
                    if ref_cnt >= len(coords):
                        break
                except Exception:
                    continue
            if ref_cnt >= len(coords):
                break
        if ref_cnt:
            print(
                f"[Ref adv_live]   chunks={ref_cnt} surf_mats={len(mats_ref)} {sorted(mats_ref)} "
                f"unique_surf_(mat,p2)={len(pairs_ref)} scnt_total={scnt_ref} ({scnt_ref/ref_cnt:.2f}/chunk)"
            )
    return {"mats_v2": mats_v2, "pairs_v2": pairs_v2, "scnt_v2": scnt_v2, "ms_per_chunk": dt_ms / len(coords)}


def _selftest():
    gen = ProceduralTerrainGenerator()
    # Test spawn chunk (448, -576), zero chunk (0, 0), negative chunk (-32, -576)
    test_coords = [(448, -576), (0, 0), (-32, -576), (1600, 1280)]
    for cx, cz in test_coords:
        vox = gen.generate_kiwid_v23(cx, cz)
        info = verify_kiwid_v23_blob(vox)
        msg_body = build_chunk_0x0744d098(cx, cz, vox)
        assert msg_body.endswith(CLEAN_CHUNK_TAIL)
        print(
            f"chunk ({cx:5d},{cz:5d}): kiwid={len(vox):6d}B zbody={len(msg_body):5d}B "
            f"subs={info['nonempty_subs']} vox={info['total_voxels']} scnt={info['scnt_total']}"
        )

    manifest = build_manifest_0x0688c5f2(spiral_chunk_coords(448, -576, 4))
    assert manifest[0] == 0x1F and manifest.endswith(b"\x0f\x0f") and len(manifest) > 700
    import primary_codec
    m_fields, m_end = primary_codec.decode_primary_message(0x0688C5F2, manifest)
    assert m_end == len(manifest) and len(m_fields) == 1 and len(m_fields[0][2].items) == 81

    assert build_block_damage_0x04fc4d4c(486, 103, -477, 4, max_hp=200, attacker_eid=630277) == bytes.fromhex(
        "03e6030b6712b9071b0423c801293b85bc260f"
    )
    assert build_block_damage_0x04fc4d4c(483, 93, -460, 1, max_hp=1000, attacker_eid=630277) == bytes.fromhex(
        "03e3030b5d1297071923e807293b85bc260f"
    )
    assert build_block_damage_0x04fc4d4c(486, 103, -477, -4) == bytes.fromhex(
        "03e6030b6712b9071a07290f"
    )
    assert build_subchunk_delta_0x0f1c50fa(480, 80, -464, [(3395, 0, 0, 6)]) == bytes.fromhex(
        "03e0030b50129f07d701dfba942a1f0103c31a5f01009f010100df010103069f02000f0f"
    )
    assert build_subchunk_delta_0x0f1c50fa(-16, 80, 112, [(2142, 0, 0, 15)]) == bytes.fromhex(
        "021f0b501370d701dfba942a1f0103de105f01009f010100df0101030f9f02000f0f"
    )

    dmg_rpc = bytes.fromhex(
        "03848d0c0e30067fb0030000000000080c44616d616765426c6f636b73008a01060200000000000000080b16020110ec019c01d502001618526563656976654974656d52504346726f6d436c69656e7423ca010f"
    )
    confirm_rpc = bytes.fromhex(
        "03848d0c0e38067fb00300000000000817436f6e6669726d426c6f636b4465737472756374696f6e008a01060200000000000000080810ea019c01cf02001618526563656976654974656d52504346726f6d436c69656e7423ca010f"
    )
    place_rpc = bytes.fromhex(
        "03b3b2080e35062519020000000000080c536574506c6163656d656e7400640613000000000000000811108a02a8011e108a02a8011e00000000001618526563656976654974656d52504346726f6d436c69656e7423c9010f"
    )
    assert parse_item_rpc_blocks(dmg_rpc) == ("DamageBlocks", [(118, 78, -171)])
    assert parse_item_rpc_blocks(confirm_rpc) == ("ConfirmBlockDestruction", [(117, 78, -168)])
    assert parse_item_rpc_blocks(place_rpc) == ("SetPlacement", [(133, 84, 15), (133, 84, 15)])
    assert handle_client_block_rpc(37999, "127.0.0.1", dmg_rpc, sender_eid=1001) == ("DamageBlocks", 1, 1)
    assert handle_client_block_rpc(37999, "127.0.0.1", confirm_rpc, sender_eid=1001) == ("ConfirmBlockDestruction", 1, 2)
    assert handle_client_block_rpc(37999, "127.0.0.1", place_rpc, sender_eid=1001) == ("SetPlacement", 2, 1)
    ovrs = get_override_deltas(37999, [(112, -176), (128, 0)])
    assert len(ovrs) == 2 and all(mid == 0x0F1C50FA for mid, _ in ovrs)

    unload = build_unload_0x00292a4a(512, -560)
    assert unload == bytes.fromhex("0380040adf080f"), unload.hex()

    coords81 = spiral_chunk_coords(448, -576, 4)
    fid = compare_fidelity(coords81, gen)
    assert fid["scnt_v2"] > 0, "expected scnt surface props in Generator v2"
    assert len(fid["mats_v2"]) >= 5, f"expected rich material strata, got {fid['mats_v2']}"

    # Benchmark 81 spawn chunks via ChunkCache (generation + zlib compression)
    t1 = time.perf_counter()
    cache = ChunkCache(gen)
    total_z = 0
    for cx, cz in coords81:
        total_z += len(cache.get_chunk_msg_body(cx, cz))
    dt = (time.perf_counter() - t1) * 1000.0
    print(f"81 chunks cache+zlib benchmark: {dt:.1f}ms total ({dt/len(coords81):.2f}ms/chunk), {total_z}B wire total")


if __name__ == "__main__":
    _selftest()
