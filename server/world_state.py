#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
world_state.py — Stage C1/C3/C4 无状态抓包模板库 + 动态世界状态与持久化存档引擎

核心原则：
  1. export_templates_from_captures() 为离线一次性导出工具，把 adv_live 实测安全的
     WorldConfig / 26 ServiceObject / 93 Safe LocalPlayer CIDs / NPC & Mob 实体原型
     全部规范化写入 PrivateServer/data/synth_templates/*.json（且预过滤 1.0.1044 安全 CID）。
  2. 运行时 TemplateStore 与 WorldStateManager 完全不读取任何 *_primary.raw / *_aux.raw 文件！
  3. 管理玩家存档 (data/player_saves/<name>.json)、全动态 EID 分配器 (>= 0x200001)、
     世界时钟、AOI 范围生物/宝箱动态刷退、以及野外怪物巡逻/追击状态机。
"""
import base64
import copy
import json
import math
import os
import random
import re
import struct
import threading
import time
import uuid
import zlib

import primary_codec as pc

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "world_assets")
TEMPLATES_DIR = os.path.join(BASE_DIR, "data", "synth_templates")
SAVES_DIR = os.path.join(BASE_DIR, "data", "player_saves")
_SAVE_FILE_LOCK = threading.Lock()

# 与 trove_server_v26.py 完全一致的 CN 1.0.1044 安全组件白名单（确保模板零客户端崩溃）
_CN_1044_VALID_CIDS = frozenset({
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
_CN_1044_LP_SAFE_CIDS = _CN_1044_VALID_CIDS - frozenset({296, 285, 338, 129})


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _b64d(s: str) -> bytes:
    return base64.b64decode(s.encode("ascii"))


def _filter_eb(eb: pc.EntityBlob, allow_cids: frozenset[int]) -> pc.EntityBlob:
    comps = [
        pc.Component(c.cid, bytes(c.data))
        for c in eb.components
        if c.cid in allow_cids
    ]
    return pc.EntityBlob(eb.prefab_id, eb.eid, comps, eb.has_header)


def _serialize_eb(eb: pc.EntityBlob) -> dict:
    return {
        "prefab_id": int(eb.prefab_id),
        "eid": int(eb.eid),
        "has_header": bool(eb.has_header),
        "components": [{"cid": int(c.cid), "data_b64": _b64e(c.data)} for c in eb.components],
    }


def _deserialize_eb(d: dict, eid_override: int | None = None) -> pc.EntityBlob:
    eid = int(d["eid"]) if eid_override is None else int(eid_override)
    comps = [pc.Component(int(c["cid"]), _b64d(c["data_b64"])) for c in d["components"]]
    return pc.EntityBlob(int(d["prefab_id"]), eid, comps, bool(d["has_header"]))


def patch_cid23_pos_rot(
    eb: pc.EntityBlob,
    x: float,
    y: float,
    z: float,
    vx: float = 0.0,
    vy: float = 0.0,
    vz: float = 0.0,
    yaw: float | None = None,
) -> pc.EntityBlob:
    """In-place patch of CID=23 transform (x,y,z), velocity, and optional Y-yaw quaternion."""
    for c in eb.components:
        if c.cid == 23 and len(c.data) >= 28:
            buf = bytearray(c.data)
            struct.pack_into("<fff", buf, 2, float(x), float(y), float(z))
            struct.pack_into("<fff", buf, 16, float(vx), float(vy), float(vz))
            if yaw is not None and len(buf) >= 58:
                half = float(yaw) * 0.5
                struct.pack_into("<ffff", buf, 42, 0.0, math.sin(half), 0.0, math.cos(half))
            c.data = bytes(buf)
            break
    return eb


def _extract_label(eb: pc.EntityBlob) -> str:
    for c in eb.components:
        for m in re.finditer(rb"(?:npc|placeable|gameplay|harvesting|collections)/[A-Za-z0-9_/\-\.]{3,}", c.data):
            return m.group().decode("ascii")
    return f"prefab_{eb.prefab_id}"


# =========================================================================
# 1. Offline One-Time Capture -> JSON Template Exporter
# =========================================================================
def export_templates_from_captures(
    primary_path: str | None = None,
    out_dir: str = TEMPLATES_DIR,
) -> dict:
    """Extract reusable 1.0.1044-safe entry/service/player/entity JSON templates."""
    if primary_path is None:
        primary_path = os.path.join(ASSETS_DIR, "adventure_live_primary.raw")
    raw = open(primary_path, "rb").read()
    os.makedirs(out_dir, exist_ok=True)

    pcaps_token20 = b""
    pcaps_flags = 190
    seed_val = 218597630
    world_config_body = b""
    world_id = -56014
    day_len = 480.0
    priv_body = b""
    services = []
    lp_info = None
    outpost_props = {}
    mob_archetypes = {}
    chest_archetypes = {}

    spawn_ref_x, spawn_ref_z = 448.5, -575.5

    for fi, mid, body in pc.iter_primary_messages(raw):
        if fi > 150:
            break
        if mid == 0x096A7293 and not pcaps_token20:
            fields, _ = pc.decode_primary_message(mid, body)
            for fid, _, val in fields:
                if fid == 0:
                    pcaps_token20 = val
                elif fid == 1:
                    pcaps_flags = int(val)
        elif mid == 0x03596F29:
            fields, _ = pc.decode_primary_message(mid, body)
            for fid, _, val in fields:
                if fid == 1:
                    seed_val = int(val)
        elif mid == 0x019F2382 and not world_config_body:
            world_config_body = body
            fields, _ = pc.decode_primary_message(mid, body)
            for fid, _, val in fields:
                if fid == 0:
                    world_id = int(val)
        elif mid == 0x004DBA16 and day_len == 480.0:
            wt = pc.decode_world_time_sync(body)
            world_id = int(wt["world_id"])
            day_len = float(wt["day_len"])
        elif mid == 0x06A9613B and b"SetEffectivePrivilegeLevel" in body and not priv_body:
            priv_body = body
        elif mid == 0x08A6C239:
            fields, _ = pc.decode_primary_message(mid, body)
            sid = 0
            eb_bytes = b""
            name = ""
            for fid, _, val in fields:
                if fid == 0:
                    sid = 1 if val is True else int(val)
                elif fid == 1:
                    eb_bytes = val
                elif fid == 2:
                    name = val.decode("utf-8", "replace")
            eb = _filter_eb(pc.decode_entity_blob(eb_bytes), _CN_1044_VALID_CIDS)
            services.append({"svc_id": sid, "name": name, "entity_blob": _serialize_eb(eb)})
        elif mid == 0x08CB1808 and lp_info is None:
            eid, raw_eb, f3 = pc.decode_local_player(body)
            safe_eb = _filter_eb(raw_eb, _CN_1044_LP_SAFE_CIDS)
            lp_info = {
                "eid": int(eid),
                "trailing_flag3": bool(f3),
                "entity_blob": _serialize_eb(safe_eb),
            }
        elif mid == 0x0C31A170:
            es = pc.decode_entity_spawn(body)
            eb = _filter_eb(es["entity_blob"], _CN_1044_VALID_CIDS)
            pos = None
            for c in eb.components:
                if c.cid == 23 and len(c.data) >= 14:
                    pos = struct.unpack_from("<fff", c.data, 2)
                    break
            if pos is None:
                continue
            label = _extract_label(eb)
            dx = pos[0] - spawn_ref_x
            dz = pos[2] - spawn_ref_z
            dist = math.hypot(dx, dz)

            # Outpost NPCs & interactive craft benches clustered within 15m of spawn plaza
            if dist <= 15.0 and eb.prefab_id in (0x27, 0x2C) and "pet/" not in label:
                if label not in outpost_props:
                    outpost_props[label] = {
                        "label": label,
                        "dx": round(dx, 3),
                        "dz": round(dz, 3),
                        "entity_blob": _serialize_eb(eb),
                    }
            # Full live combat mobs (prefab_id=0x2c, ~27-28 components)
            elif eb.prefab_id == 0x2C and len(eb.components) >= 24 and label.startswith("npc/") and "noncombat/" not in label:
                if label not in mob_archetypes:
                    mob_archetypes[label] = {
                        "label": label,
                        "entity_blob": _serialize_eb(eb),
                    }
            # Treasure chest / harvestable props
            elif "chest_quest" in label or "buoy_flux" in label:
                if label not in chest_archetypes:
                    chest_archetypes[label] = {
                        "label": label,
                        "entity_blob": _serialize_eb(eb),
                    }

    entry_cfg = {
        "world_id": world_id,
        "day_len": day_len,
        "pcaps_token20_b64": _b64e(pcaps_token20),
        "pcaps_flags": pcaps_flags,
        "seed_val": seed_val,
        "world_config_body_b64": _b64e(world_config_body),
        "set_priv_rpc_args_b64": _b64e(bytes.fromhex("00c801")),
        "default_spawn": [spawn_ref_x, 99.0, spawn_ref_z],
    }

    with open(os.path.join(out_dir, "entry_config.json"), "w", encoding="utf-8") as f:
        json.dump(entry_cfg, f, indent=2)
    with open(os.path.join(out_dir, "services.json"), "w", encoding="utf-8") as f:
        json.dump(services, f, indent=2)
    with open(os.path.join(out_dir, "local_player.json"), "w", encoding="utf-8") as f:
        json.dump(lp_info, f, indent=2)
    with open(os.path.join(out_dir, "archetypes.json"), "w", encoding="utf-8") as f:
        json.dump(
            {
                "outpost_props": list(outpost_props.values()),
                "mobs": list(mob_archetypes.values()),
                "chests": list(chest_archetypes.values()),
            },
            f,
            indent=2,
        )

    summary = {
        "services": len(services),
        "lp_cids": len(lp_info["entity_blob"]["components"]) if lp_info else 0,
        "outpost_props": [p["label"] for p in outpost_props.values()],
        "mobs": [m["label"] for m in mob_archetypes.values()],
        "chests": [c["label"] for c in chest_archetypes.values()],
    }
    return summary


# =========================================================================
# 2. Pure-JSON Runtime Template Store (Zero .raw Reads!)
# =========================================================================
def patch_category_equipped(c222_bytes: bytes, cat_header: bytes, class_map: dict[int, str]) -> bytes:
    """Patch per-class equipped map for a specific collection category in CID=222."""
    if not c222_bytes:
        return c222_bytes
    cat_off = c222_bytes.find(cat_header)
    if cat_off == -1:
        return c222_bytes
    eq_off = c222_bytes.find(b"\xbe\x01\xa8\x02\x00", cat_off)
    if eq_off == -1:
        return c222_bytes
    pos = eq_off + 5
    existing: dict[int, str] = {}
    try:
        for _ in range(18):
            tag, pos = pc.uleb_dec(c222_bytes, pos)
            cid = tag >> 4
            slen, pos = pc.uleb_dec(c222_bytes, pos)
            val = c222_bytes[pos:pos + slen].decode("ascii", "ignore")
            pos += slen
            existing[cid] = val
        end_pos = pos
    except Exception:
        return c222_bytes
    new_buf = bytearray()
    for cid in range(18):
        val = class_map.get(cid, existing.get(cid, ""))
        vb = val.encode("ascii", "ignore")
        new_buf += pc.uleb_enc((cid << 4) | 4)
        new_buf += pc.uleb_enc(len(vb))
        new_buf += vb
    return c222_bytes[:eq_off + 5] + bytes(new_buf) + c222_bytes[end_pos:]


def patch_c222_unlocked(c222_bytes: bytes, unlocked_list: list[str] | tuple[str, ...] | None) -> bytes:
    """Merge unlocked collections (mounts, wings, costumes, etc.) into CID=222 category unlock lists."""
    if not c222_bytes or not unlocked_list:
        return c222_bytes
    per_cat: dict[str, list[str]] = {}
    for p in unlocked_list:
        p_str = str(p).strip()
        cat = collection_category_for_prefab(p_str)
        if cat in _COLLECTION_CAT_TAGS:
            per_cat.setdefault(cat, []).append(p_str)

    for cat, plist in per_cat.items():
        htag = _COLLECTION_CAT_TAGS[cat]
        cat_hdr = htag + b">"
        idx = c222_bytes.find(cat_hdr)
        if idx == -1:
            continue
        pos = idx + len(cat_hdr)
        try:
            cnt_tag, pos = pc.uleb_dec(c222_bytes, pos)
            del_cnt, pos = pc.uleb_dec(c222_bytes, pos)
            cnt = cnt_tag >> 4
            items: list[str] = []
            for _ in range(cnt):
                tag, pos = pc.uleb_dec(c222_bytes, pos)
                slen, pos = pc.uleb_dec(c222_bytes, pos)
                val = c222_bytes[pos:pos + slen].decode("ascii", "ignore")
                pos += slen
                items.append(val)
            end_pos = pos
            changed = False
            items_set = set(items)
            for p_item in plist:
                if p_item and p_item not in items_set:
                    items_set.add(p_item)
                    items.append(p_item)
                    changed = True
            if changed:
                new_slice = bytearray(pc.uleb_enc((len(items) << 4) | 8) + b"\x00")
                for i, it in enumerate(items):
                    ib = it.encode("ascii", "ignore")
                    new_slice += pc.uleb_enc((i << 4) | 4) + pc.uleb_enc(len(ib)) + ib
                c222_bytes = c222_bytes[:idx + len(cat_hdr)] + bytes(new_slice) + c222_bytes[end_pos:]
        except Exception:
            continue
    return c222_bytes


def _is_hat_style(prefab: str) -> bool:
    low = str(prefab or "").strip().lower()
    if not low or "weapon" in low:
        return False
    return ("helm" in low or "hat" in low) and ("face" not in low)


def _is_face_style(prefab: str) -> bool:
    low = str(prefab or "").strip().lower()
    if not low or "weapon" in low:
        return False
    return any(tok in low for tok in ("face", "mask", "glasses", "goggle", "visor", "mustache", "beard", "eyepatch"))


def _extract_equipped_styles(slot_map: dict | None) -> tuple[str, str, str]:
    """Return (hat_bp, face_bp, weapon_bp) without cross-clobbering or weapon-in-head-slot bugs."""
    eq = dict(slot_map or {})
    style = str(eq.get("style") or "").strip()
    hat = str(eq.get("hat") or eq.get("helmet") or "").strip()
    if hat and "weapon" in hat.lower():
        hat = ""
    if not hat and style and _is_hat_style(style):
        hat = style
    face = str(eq.get("face") or "").strip()
    if face and "weapon" in face.lower():
        face = ""
    if not face and style and _is_face_style(style):
        face = style
    weapon = str(eq.get("weapon") or "").strip()
    if not weapon and style and (".blueprint" in style.lower() or "weapon" in style.lower()) and not _is_hat_style(style) and not _is_face_style(style):
        weapon = style
    return hat, face, weapon


def patch_c222_equipped_collections(
    c222: bytes,
    active_cid: int,
    equipped_collections: dict | None = None,
    mount_prefab: str = "",
    wings_prefab: str = "",
) -> bytes:
    """Synchronize player's saved/active mount, wings, costumes, and styles into CID=222."""
    if not c222:
        return c222
    eq_col = dict(equipped_collections or {})
    cls_k = str(active_cid)
    cur_eq = dict(eq_col.get(cls_k, {}))

    # 1. Mounts
    cur_m = cur_eq.get("mount") or mount_prefab or eq_col.get("global", {}).get("mount", "")
    if cur_m:
        c222 = patch_category_equipped(c222, b"\xae\x02>", {active_cid: cur_m})

    # 2. Wings
    cur_w = cur_eq.get("wings") or wings_prefab or eq_col.get("global", {}).get("wings", "") or "collections/wings/energy"
    if cur_w:
        c222 = patch_category_equipped(c222, b"\xae\x08>", {active_cid: cur_w})

    # 3. Emblems
    cur_em = cur_eq.get("emblem") or eq_col.get("global", {}).get("emblem", "")
    if cur_em:
        c222 = patch_category_equipped(c222, b"\xae\x0e>", {active_cid: cur_em})

    # 4. Costumes
    costumes_map = {
        int(k): str(v["costume"])
        for k, v in eq_col.items()
        if str(k).isdigit() and isinstance(v, dict) and v.get("costume")
    }
    if costumes_map:
        c222 = patch_category_equipped(c222, b"\xae\x04>", costumes_map)

    return c222


_BINFAB_COMPS_CACHE: dict[tuple[bool, str], dict[int, bytes]] = {}

BIOME_CHEST_PREFABS: dict[str, str] = {
    "shadow":         "gameplay/chest_quest_shadow_tower",
    "cursedvale":     "gameplay/chest_quest_shadow",
    "dragonfire":     "gameplay/chest_quest_standard_large",
    "spires":         "gameplay/chest_quest_standard_large",
    "candoria":       "gameplay/chest_quest_dragonegg_candy",
    "geode":          "gameplay/chest_quest_geode_5star_small",
    "tundra":         "gameplay/chest_quest_standard_large",
    "jurassic":       "gameplay/chest_quest_standard_large",
    "treasure_isles": "gameplay/chest_quest_standard_large",
    "drowned":        "gameplay/chest_quest_standard_small",
}


def resolve_chest_prefab(biome_key: str = "highlands", tier: int = 1, is_recipe: bool = False) -> str:
    """Strictly separate 1-star small chests from 3-star large/epic chests."""
    bk = str(biome_key or "highlands")
    if is_recipe:
        prefab = "gameplay/chest_quest_recipe"
    elif int(tier) < 3:
        prefab = "gameplay/chest_quest_geode_5star_small" if bk == "geode" else "gameplay/chest_quest_standard_small"
    else:
        prefab = BIOME_CHEST_PREFABS.get(bk, "gameplay/chest_quest_standard_large")
        if prefab == "gameplay/chest_quest_standard_small":
            prefab = "gameplay/chest_quest_standard_large"
    if not comp40_is_intl() and not is_cn1044_valid_prefab(prefab):
        prefab = "gameplay/chest_quest_standard_large" if int(tier) >= 3 else "gameplay/chest_quest_standard_small"
    return prefab

_FLYER_MOB_KEYWORDS: tuple[str, ...] = ("bee", "bat", "dragon", "wraith", "flying")


def _is_flyer_mob(label: str) -> bool:
    """Return True if mob label is an actual flying creature (excluding walking biped_tail_dragon_*)."""
    low = str(label or "").lower()
    if any(fk in low for fk in ("bee", "bat", "dragonfly", "wraith", "flying")):
        return True
    return ("dragon" in low) and ("biped_" not in low)


_RANGED_MOB_KEYWORDS: tuple[str, ...] = (
    "archer", "bow", "mage", "wizard", "caster", "gun", "slinger",
    "wisp", "eye", "turret", "dragon", "bee", "wasp", "spitter", "cultist", "shaman",
    "cannoneer", "shark_caster", "balecaster", "flying", "cannon",
)


WORLDMAP_EMPTY_CID306 = bytes.fromhex("4e2e00081e")
WORLDQUEST_EMPTY_CID99 = bytes.fromhex("ee052e00000400ee062e000004001e")


def worldmap_hex_axial(x: float, z: float, width: float = 200.0) -> tuple[int, int]:
    """Map world (x, z) onto official Client461 WorldMap pointy-top hexagonal axial sector (q, r)."""
    sq3 = math.sqrt(3.0)
    fq = (float(x) - float(z) / sq3) / float(width)
    fr = float(z) / (float(width) * sq3 * 0.5)
    fs = -fq - fr
    q, r, s = round(fq), round(fr), round(fs)
    dq, dr, ds = abs(q - fq), abs(r - fr), abs(s - fs)
    if dq > dr and dq > ds:
        q = -r - s
    elif dr > ds:
        r = -q - s
    return int(q), int(r)


def encode_worldmap_sector_key(q: int, r: int) -> int:
    """Pack signed 16-bit hex sector (q, r) into unsigned 32-bit WorldMapDungeon CID=306 map key."""
    return ((int(r) & 0xFFFF) << 16) | (int(q) & 0xFFFF)


def build_worldmap_dungeon_comp306(
    dungeons: list[dict],
    cleared_ids: set[str] | None = None,
) -> tuple[bytes, dict[str, tuple[int, int, int, int]]]:
    """Build Service 22 (worldmapdungeon) full CID=306 payload & dungeon_id -> delta locator index."""
    if not dungeons:
        return WORLDMAP_EMPTY_CID306, {}
    buckets: dict[int, list[dict]] = {}
    for d in dungeons:
        if not isinstance(d, dict) or "cx" not in d or "cz" not in d:
            continue
        q, r = worldmap_hex_axial(float(d["cx"]), float(d["cz"]))
        u32_key = encode_worldmap_sector_key(q, r)
        buckets.setdefault(u32_key, []).append(d)
    if not buckets:
        return WORLDMAP_EMPTY_CID306, {}

    total_buckets = len(buckets)
    out = bytearray(b"\x4e\xae" + pc.uleb_enc(total_buckets) + b"\x00")
    index_map: dict[str, tuple[int, int, int, int]] = {}
    tail = bytes.fromhex("be030c0008be04000008500060001e")
    for u32_key in sorted(buckets):
        items = buckets[u32_key]
        out += pc.uleb_enc((u32_key << 4) | 2) + b"\x3e\xae" + pc.uleb_enc(len(items)) + b"\x00"
        for idx, d in enumerate(items):
            fl = 0x0C if int(d.get("tier", 1) or 1) >= 3 else 0x04
            did = str(d.get("dungeon_id", ""))
            st = 0x02 if (cleared_ids and did in cleared_ids) else 0x00
            out += (
                pc.uleb_enc((idx << 4) | 4)
                + bytes([0x00, fl, 0x1C, 0x30])
                + pc.uleb_enc(pc.zz_enc(int(round(float(d["cx"])))))
                + pc.uleb_enc(pc.zz_enc(int(round(float(d.get("cy", 96))))))
                + pc.uleb_enc(pc.zz_enc(int(round(float(d["cz"])))))
                + bytes([0x20, st])
                + tail
            )
            if did:
                index_map[did] = (total_buckets, u32_key, len(items), idx)
        out += b"\x08\x1e"
    out += b"\x08\x1e"
    return bytes(out), index_map


def build_worldmap_dungeon_clear_delta(
    total_buckets: int,
    u32_key: int,
    bucket_len: int,
    item_idx: int,
    *,
    cleared: bool = True,
) -> bytes:
    """Build Service 22 (eid=22) CID=306 0x0C814638 delta marking one world map dungeon cleared/revived."""
    c306 = (
        b"\x4e\xae"
        + pc.uleb_enc(int(total_buckets))
        + pc.uleb_enc((int(u32_key) << 4) | 4)
        + b"\x3e\xae"
        + pc.uleb_enc(int(bucket_len))
        + pc.uleb_enc((int(item_idx) << 4) | 4)
        + bytes([0x20, 0x02 if cleared else 0x00, 0x1E, 0x08, 0x1E, 0x08, 0x1E])
    )
    return pc.encode_component_delta(22, [pc.Component(306, c306)])


def extract_binfab_entity_comps(prefab_path: str) -> dict[int, bytes]:
    """Extract {cid: data_bytes} from active client's (461 or CN 1044) entity `.binfab` archive entry."""
    rel = str(prefab_path or "").strip().strip("/").replace("\\", "/").lower()
    if not rel:
        return {}
    ckey = (comp40_is_intl(), rel)
    if ckey in _BINFAB_COMPS_CACHE:
        return _BINFAB_COMPS_CACHE[ckey]
    res: dict[int, bytes] = {}
    bf = _load_active_binfab(rel)
    if bf and len(bf) > 4:
        try:
            _, p = pc.uleb_dec(bf, 0)
            _, p = pc.uleb_dec(bf, p)
            ilen, p = pc.uleb_dec(bf, p)
            end = min(len(bf), p + ilen) if ilen > 0 else len(bf)
            for c in pc.decode_comp_list(bf, p, end):
                res[int(c.cid)] = bytes(c.data)
        except Exception:
            res = {}
    _BINFAB_COMPS_CACHE[ckey] = res
    return res


def _patch_entity_cid0_prefab(c0_bytes: bytes, prefab_path: str) -> bytes:
    """Replace leading `08 <len> <prefab>` in entity CID=0 while preserving flags/IDs."""
    pb = str(prefab_path).encode("ascii", "ignore")
    suffix = b"\x16\x00\x00\x00\xe0\xff\xff\xef\x47\x20\x04\x1e"
    if c0_bytes and c0_bytes[0] == 0x08:
        try:
            oln, p = pc.uleb_dec(c0_bytes, 1)
            if p + oln <= len(c0_bytes):
                suffix = c0_bytes[p + oln:]
        except Exception:
            pass
    return b"\x08" + pc.uleb_enc(len(pb)) + pb + suffix


class TemplateStore:
    """Loads pre-extracted JSON blueprints from data/synth_templates/."""

    def __init__(self, templates_dir: str = TEMPLATES_DIR):
        self.templates_dir = templates_dir
        self._chest_tpl_cache: dict[str, dict] = {}
        self._mob_tpl_cache: dict[str, dict] = {}
        with open(os.path.join(templates_dir, "entry_config.json"), "r", encoding="utf-8") as f:
            self.entry_cfg = json.load(f)
        with open(os.path.join(templates_dir, "services.json"), "r", encoding="utf-8") as f:
            self.services = json.load(f)
        with open(os.path.join(templates_dir, "local_player.json"), "r", encoding="utf-8") as f:
            self.local_player = json.load(f)
        with open(os.path.join(templates_dir, "archetypes.json"), "r", encoding="utf-8") as f:
            self.archetypes = json.load(f)
        self.pure_lp_131: dict | None = None
        pure_path = os.path.join(templates_dir, "pure_captured_lp_131.json")
        if os.path.isfile(pure_path):
            try:
                with open(pure_path, "r", encoding="utf-8") as f:
                    self.pure_lp_131 = json.load(f)
            except Exception:
                self.pure_lp_131 = None
        self.hub_live_world: dict | None = None
        hub_path = os.path.join(templates_dir, "hub_live_world.json")
        if os.path.isfile(hub_path):
            try:
                with open(hub_path, "r", encoding="utf-8") as f:
                    self.hub_live_world = json.load(f)
            except Exception:
                self.hub_live_world = None
        self.atlas_c1011_bytes: bytes | None = None
        atlas_path = os.path.join(templates_dir, "atlas_portal_service_461.json")
        if os.path.isfile(atlas_path):
            try:
                with open(atlas_path, "r", encoding="utf-8") as f:
                    _ao = json.load(f)
                if _ao.get("data_b64"):
                    self.atlas_c1011_bytes = _b64d(_ao["data_b64"])
            except Exception:
                self.atlas_c1011_bytes = None
        self.ai_player_templates: list[dict] = []
        ai_path = os.path.join(templates_dir, "ai_players_461.json")
        if os.path.isfile(ai_path):
            try:
                with open(ai_path, "r", encoding="utf-8") as f:
                    self.ai_player_templates = list(json.load(f).get("templates") or ())
            except Exception:
                self.ai_player_templates = []

    def get_all_lp_cids(self) -> list[int]:
        if comp40_is_intl() and self.pure_lp_131 and os.environ.get("TROVE_INTL_LP_130", "1") == "1":
            return [int(c["cid"]) for c in (self.pure_lp_131.get("comps") or ()) if int(c["cid"]) != 129]
        return [int(c["cid"]) for c in self.local_player["entity_blob"]["components"]]

    def build_local_player_msg(
        self,
        x: float,
        y: float,
        z: float,
        eid_override: int | None = None,
        allowed_cids: set[int] | frozenset[int] | None = None,
        cubits: int = 9999,
        credits: int = 9999,
        class_id: int | None = None,
        unlocked_products: list[str] | tuple[str, ...] | None = None,
        equipped_collections: dict | None = None,
        mount_prefab: str = "",
        wings_prefab: str = "",
        unlocked_collections: list[str] | tuple[str, ...] | None = None,
        flask_charges: int | None = None,
        max_flask_charges: int | None = None,
        world_time: float = 0.0,
        bag_slots_203: int | None = None,
        bag_slots_201: int | None = None,
        marketplace_slots: int | None = None,
        hidden_slots: dict | None = None,
        class_levels: dict | None = None,
        class_xp: dict | None = None,
        player_stats: dict | None = None,
    ) -> tuple[int, bytes]:
        if (
            comp40_is_intl()
            and allowed_cids is None
            and self.pure_lp_131
            and os.environ.get("TROVE_INTL_LP_130", "1") == "1"
        ):
            base_eb = self.local_player["entity_blob"]
            eid = int(base_eb["eid"]) if eid_override is None else int(eid_override)
            # Exclude CID=129 (references item/icons/equip_effect_pet missing in Client461)
            comps = [
                pc.Component(int(c["cid"]), _b64d(c["data_b64"]))
                for c in (self.pure_lp_131.get("comps") or ())
                if int(c["cid"]) != 129
            ]
            eb = pc.EntityBlob(int(base_eb["prefab_id"]), eid, comps, bool(base_eb["has_header"]))
        else:
            eb = _deserialize_eb(self.local_player["entity_blob"], eid_override=eid_override)
            if allowed_cids is not None:
                eb = _filter_eb(eb, frozenset(allowed_cids))
        target_cls = 1 if class_id is None else int(class_id)
        cls_eq = (equipped_collections or {}).get(str(target_cls), {}) if equipped_collections else {}
        cur_costume = _normalize_skin_name(str(cls_eq.get("costume") or "")) or None
        cur_helmet, cur_face, cur_weapon = _extract_equipped_styles(cls_eq)
        hide_hat_lp = bool((hidden_slots or {}).get("4")) or ("hide_hat" in str(cur_helmet or "").lower())
        hide_face_lp = bool((hidden_slots or {}).get("5")) or ("hide_face" in str(cur_face or "").lower())
        eff_helmet_lp = "" if hide_hat_lp else cur_helmet
        eff_face_lp = "" if hide_face_lp else cur_face
        if not comp40_is_intl():
            dflt_h_bp = resolve_cn1044_costume_helm(target_cls, cur_costume)
            helm_arg = "" if hide_hat_lp else (
                eff_helmet_lp if (eff_helmet_lp and is_cn1044_valid_prefab(eff_helmet_lp)) else (dflt_h_bp or "")
            )
            face_arg = "" if hide_face_lp else (
                eff_face_lp if (eff_face_lp and is_cn1044_valid_prefab(eff_face_lp)) else ""
            )
        else:
            helm_arg = eff_helmet_lp if eff_helmet_lp else ("" if hide_hat_lp else (None if target_cls == 1 else ""))
            face_arg = eff_face_lp if eff_face_lp else ("" if hide_face_lp else (None if target_cls == 1 else ""))
        c202_spawn: bytes | None = None
        c66_spawn: bytes | None = None
        eq_key = tuple(
            sorted(
                (str(k), tuple(sorted((str(ik), str(iv)) for ik, iv in v.items())))
                for k, v in (equipped_collections or {}).items()
                if isinstance(v, dict)
            )
        )
        cache_k202 = (comp40_is_intl(), target_cls, str(mount_prefab or ""), str(wings_prefab or ""), eq_key)
        cached_202 = _LP_SPAWN_202_66_CACHE.get(cache_k202)
        if cached_202 is None:
            c202_spawn, slot_map_spawn = build_comp202_and_slot_map(
                target_cls,
                spawn=True,
                equipped_collections=equipped_collections,
                mount_prefab=mount_prefab,
                wings_prefab=wings_prefab,
            )
            c66_spawn = build_comp66_hotbar(target_cls, slot_map_spawn, spawn=True)
            if len(_LP_SPAWN_202_66_CACHE) > 128:
                _LP_SPAWN_202_66_CACHE.clear()
            _LP_SPAWN_202_66_CACHE[cache_k202] = (c202_spawn, c66_spawn)
        else:
            c202_spawn, c66_spawn = cached_202
        _unl_all = os.environ.get("TROVE_UNLOCK_ALL", "1") == "1"
        for comp in eb.components:
            if comp.cid == 83:
                comp.data = build_store_currency_comp83(
                    cubits, credits, unlocked_products=unlocked_products
                )
            elif comp.cid == 10:
                comp.data = patch_lp_cid10_unlocked(
                    comp.data,
                    target_cls,
                    unlocked_products=unlocked_products,
                    class_levels=class_levels,
                    class_xp=class_xp,
                )
            elif comp.cid == 222:
                extra_cols = list(unlocked_collections or ())
                if os.environ.get("TROVE_UNLOCK_ALL", "1") == "1":
                    base_c222_in = bytes(comp.data)
                    c222_ckey = (comp40_is_intl(), base_c222_in)
                    unlocked_base = _UNLOCKED_C222_BASE_CACHE.get(c222_ckey)
                    all_cols = get_all_client461_collections() if comp40_is_intl() else get_all_cn1044_collections()
                    if unlocked_base is None:
                        unlocked_base = patch_c222_unlocked(base_c222_in, all_cols)
                        if len(_UNLOCKED_C222_BASE_CACHE) > 8:
                            _UNLOCKED_C222_BASE_CACHE.clear()
                        _UNLOCKED_C222_BASE_CACHE[c222_ckey] = unlocked_base
                    all_set = _get_all_cols_set()
                    rem_cols = [c for c in extra_cols if c and str(c).strip() not in all_set]
                    comp.data = patch_c222_unlocked(unlocked_base, rem_cols) if rem_cols else unlocked_base
                elif extra_cols:
                    comp.data = patch_c222_unlocked(comp.data, extra_cols)
                comp.data = patch_c222_equipped_collections(
                    comp.data,
                    target_cls,
                    equipped_collections=equipped_collections,
                    mount_prefab=mount_prefab,
                    wings_prefab=wings_prefab,
                )
            elif comp.cid in (144, 203):
                if not comp40_is_intl():
                    comp.data = _sanitize_cn1044_bag_comp(comp.cid, comp.data)
                if comp.cid == 203:
                    _t203 = int(bag_slots_203) if bag_slots_203 else (150 if _unl_all else 0)
                    if _t203 > 0:
                        comp.data = expand_bag_comp_slots(comp.data, _t203)
            elif comp.cid == 201:
                _t201 = int(bag_slots_201) if bag_slots_201 else (150 if _unl_all else 0)
                if _t201 > 0:
                    comp.data = expand_bag_comp_slots(comp.data, _t201)
            elif comp.cid in (122, 123, 124) and _unl_all:
                comp.data = unlock_personal_chest_comp(comp.data)
            elif comp.cid == 328:
                _mk = int(marketplace_slots) if marketplace_slots else (36 if _unl_all else 1)
                if _mk > 1:
                    comp.data = unlock_marketplace_comp328(comp.data, _mk)
            elif comp.cid == 75 and _unl_all:
                comp.data = unlock_cornerstone_slots_comp75(comp.data, 4)
            elif comp.cid == 224:
                comp.data = (
                    build_comp224_full_18_classes(comp.data)
                    if comp40_is_intl()
                    else build_comp224_cn1044_15_classes(comp.data)
                )
            elif comp.cid == 66 and c66_spawn is not None:
                comp.data = c66_spawn
            elif comp.cid == 219 and not comp40_is_intl():
                comp.data = build_comp219_class(
                    equipped_collections=equipped_collections,
                    base_c219=comp.data,
                    class_id=target_cls,
                )
            elif comp.cid == 214 and not comp40_is_intl():
                comp.data = build_comp214_class(target_cls, costume=cur_costume, equipped_collections=equipped_collections)
            elif comp.cid == 110:
                if comp40_is_intl():
                    comp.data = patch_comp110_intl_461(
                        comp.data,
                        target_cls,
                        helm_blueprint=eff_helmet_lp,
                        face_blueprint=eff_face_lp,
                        hide_hat=hide_hat_lp,
                    )
                else:
                    comp.data = patch_comp110_active_class(
                        comp.data,
                        target_cls,
                        helm_blueprint=helm_arg,
                        face_blueprint=face_arg,
                        hide_hat=hide_hat_lp,
                        equipped_costume=cur_costume,
                    )
            elif comp.cid == 188:
                if comp40_is_intl():
                    comp.data = empty_comp188()
                else:
                    comp.data = build_comp188_class(target_cls, equipped_costume=cur_costume)
            elif comp.cid == 41 and (comp40_is_intl() or target_cls != 1):
                comp.data = build_comp41_class(target_cls, delta=False)
            elif comp.cid == 40 and (comp40_is_intl() or target_cls != 1 or cur_weapon or eff_helmet_lp or eff_face_lp or hide_hat_lp or not comp40_is_intl()):
                comp.data = build_comp40_spawn(
                    target_cls,
                    weapon_bp=cur_weapon or None,
                    helm_bp=eff_helmet_lp or "",
                    face_bp=eff_face_lp or "",
                    hide_hat=hide_hat_lp,
                    equipped_costume=cur_costume,
                )
            elif comp.cid == 202 and c202_spawn is not None:
                # Build FULL 60-slot CID=202 directly from active client's (461 or CN 1044) .binfab
                comp.data = c202_spawn
            elif comp.cid == 230 and flask_charges is not None:
                comp.data = patch_lp_cid230_flasks(comp.data, float(flask_charges), world_time=world_time)
            elif comp.cid == 7 and (player_stats is not None or max_flask_charges is not None):
                comp.data = patch_lp_cid7_stats(
                    comp.data,
                    player_stats,
                    max_flasks=max_flask_charges,
                )
        patch_cid23_pos_rot(eb, x, y, z, 0.0, 0.0, 0.0, yaw=0.0)
        body = pc.encode_local_player(
            eb.eid, eb, trailing_flag3=bool(self.local_player.get("trailing_flag3", True))
        )
        return eb.eid, body

    def build_service_msgs(
        self,
        svc_mask: set[str] | set[int] | None = None,
        *,
        worldmap_c306: bytes | None = None,
        clear_world_quests: bool = False,
    ) -> list[tuple[int, str, bytes]]:
        out = []
        for s in self.services:
            sid = int(s["svc_id"])
            name = str(s["name"])
            if svc_mask is not None and (sid not in svc_mask and name not in svc_mask):
                continue
            eb = _deserialize_eb(s["entity_blob"])
            if sid == 17 and comp40_is_intl() and self.atlas_c1011_bytes:
                eb.components = [c for c in eb.components if c.cid != 1011]
                eb.components.append(pc.Component(1011, self.atlas_c1011_bytes))
            elif sid == 22 and worldmap_c306 is not None:
                eb.components = [c for c in eb.components if c.cid != 306]
                eb.components.append(pc.Component(306, worldmap_c306))
            elif sid == 6 and clear_world_quests:
                eb.components = [c for c in eb.components if c.cid != 99]
                eb.components.append(pc.Component(99, WORLDQUEST_EMPTY_CID99))
            out.append((sid, name, pc.encode_service_object(sid, eb, name)))
        return out

    def build_chunk_presence_grid_msg(self, spawn_x: float, spawn_z: float) -> bytes:
        """Synthesize 0x087837a2 minimap sector presence bitmask around player spawn."""
        base_sx = (int(math.floor(spawn_x)) // 1024) * 1024
        base_sz = (int(math.floor(spawn_z)) // 1024) * 1024
        full_mask = b"\xff" * 32
        entries = []
        for dx in (-1024, 0, 1024):
            for dz in (-1024, 0, 1024):
                entries.append((base_sx + dx, base_sz + dz, full_mask))
        return pc.encode_chunk_presence_grid(entries)

    def get_chest_template(self, biome_key: str = "highlands", tier: int = 1, is_recipe: bool = False) -> dict | None:
        """Return authentic dungeon treasure chest EntityBlob template for biome & tier (never buoy_flux)."""
        bk = str(biome_key or "highlands")
        prefab = resolve_chest_prefab(bk, tier=int(tier), is_recipe=bool(is_recipe))
        candidates = [prefab]
        if prefab != "gameplay/chest_quest_standard_small":
            candidates.append("gameplay/chest_quest_standard_small")
        for cand_pf in candidates:
            if cand_pf in self._chest_tpl_cache:
                return self._chest_tpl_cache[cand_pf]
            if comp40_is_intl() or is_cn1044_valid_prefab(cand_pf):
                bcomps = extract_binfab_entity_comps(cand_pf)
                if 40 in bcomps and 41 in bcomps:
                    pb = cand_pf.encode("ascii")
                    c0 = b"\x08" + pc.uleb_enc(len(pb)) + pb + b"\x16\x00\x00\x00\xe0\xff\xff\xef\x47\x20\x04\x1e"
                    c23 = build_cid23_transform(0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0)
                    eb_dict = {
                        "prefab_id": 0x27,
                        "eid": 0,
                        "has_header": True,
                        "components": [
                            {"cid": 0, "data_b64": _b64e(c0)},
                            {"cid": 23, "data_b64": _b64e(c23)},
                            {"cid": 48, "data_b64": _b64e(b"\x1e")},
                            {"cid": 52, "data_b64": _b64e(bytes.fromhex("000010002002300040021e"))},
                            {"cid": 40, "data_b64": _b64e(bcomps[40])},
                            {"cid": 41, "data_b64": _b64e(bcomps[41])},
                        ],
                    }
                    try:
                        pc.encode_entity_blob(_deserialize_eb(eb_dict, eid_override=1))
                        tpl = {"label": cand_pf, "entity_blob": eb_dict}
                        self._chest_tpl_cache[cand_pf] = tpl
                        if prefab not in self._chest_tpl_cache:
                            self._chest_tpl_cache[prefab] = tpl
                        return tpl
                    except Exception:
                        pass
        chests = self.archetypes.get("chests") or []
        for c in chests:
            clbl = str(c.get("label", ""))
            if "buoy_flux" in clbl.lower():
                continue
            if not comp40_is_intl() and clbl and not is_cn1044_valid_prefab(clbl):
                continue
            self._chest_tpl_cache[prefab] = c
            return c
        return chests[0] if chests else None

    def get_mob_template(self, mob_short_name: str) -> dict | None:
        """Return biome-native monster EntityBlob template, extracting 461 CID=40/41 from .binfab."""
        short = str(mob_short_name or "").replace("npc/", "").strip()
        if not short:
            mobs = self.archetypes.get("mobs") or []
            return mobs[0] if mobs else None
        prefab = f"npc/{short}"
        if prefab in self._mob_tpl_cache:
            return self._mob_tpl_cache[prefab]
        mobs = self.archetypes.get("mobs") or []
        for m in mobs:
            if str(m.get("label", "")) == prefab:
                self._mob_tpl_cache[prefab] = m
                return m
        if mobs and (comp40_is_intl() or is_cn1044_valid_prefab(prefab)):
            bcomps = extract_binfab_entity_comps(prefab)
            if 40 in bcomps and 41 in bcomps:
                base_eb = mobs[0]["entity_blob"]
                patch_map: dict[int, bytes] = {40: bcomps[40], 41: bcomps[41]}
                for opt_cid in (9, 43, 106, 111):
                    if opt_cid in bcomps:
                        patch_map[opt_cid] = bcomps[opt_cid]
                new_comps: list[dict] = []
                seen_cids: set[int] = set()
                for comp_entry in base_eb["components"]:
                    cid_i = int(comp_entry["cid"])
                    seen_cids.add(cid_i)
                    if cid_i == 0:
                        raw_c0 = _b64d(comp_entry["data_b64"])
                        new_comps.append({"cid": 0, "data_b64": _b64e(_patch_entity_cid0_prefab(raw_c0, prefab))})
                    elif cid_i in patch_map:
                        new_comps.append({"cid": cid_i, "data_b64": _b64e(patch_map[cid_i])})
                    else:
                        new_comps.append({"cid": cid_i, "data_b64": str(comp_entry["data_b64"])})
                for cid_i, data_b in patch_map.items():
                    if cid_i not in seen_cids:
                        new_comps.append({"cid": cid_i, "data_b64": _b64e(data_b)})
                eb_dict = {
                    "prefab_id": int(base_eb["prefab_id"]),
                    "eid": 0,
                    "has_header": bool(base_eb["has_header"]),
                    "components": new_comps,
                }
                try:
                    pc.encode_entity_blob(_deserialize_eb(eb_dict, eid_override=1))
                    tpl = {"label": prefab, "entity_blob": eb_dict}
                    self._mob_tpl_cache[prefab] = tpl
                    return tpl
                except Exception:
                    pass
        if mobs:
            h_idx = sum(ord(ch) for ch in short) % len(mobs)
            tpl = mobs[h_idx]
            self._mob_tpl_cache[prefab] = tpl
            return tpl
        return None


# =========================================================================
# 3. Runtime World State Manager, Save Persistence & Live Mob AI
# =========================================================================
class LiveEntity:
    __slots__ = (
        "eid", "kind", "label", "cell_key", "home_x", "home_y", "home_z",
        "x", "y", "z", "ground_y", "vx", "vy", "vz", "yaw", "hp", "max_hp", "alive",
        "next_think_t", "next_attack_t", "respawn_at", "_pending_respawn_msg",
        "template_dict", "is_boss", "dungeon_id", "poi_eid", "_revived_poi_eid",
        "dungeon_tier", "biome", "affixes", "next_affix_t", "detached_parts", "prev_moving",
        "_last_actual_dmg", "_last_shield_alive_mb", "_last_shield_dr_pct",
    )

    def __init__(self, eid: int, kind: str, label: str, cell_key, x: float, y: float, z: float,
                 template_dict: dict, max_hp: int = 4500, ground_y: float | None = None,
                 *, is_boss: bool = False, dungeon_id: str = "", poi_eid: int = 0,
                 dungeon_tier: int = 1, biome: str = "", affixes: tuple[str, ...] = ()):
        self.eid = eid
        self.kind = kind
        self.label = label
        self.cell_key = cell_key
        self.home_x = x
        self.home_y = y
        self.home_z = z
        self.x = x
        self.y = y
        self.z = z
        self.ground_y = float(y if ground_y is None else ground_y)
        self.vx = 0.0
        self.vy = 0.0
        self.vz = 0.0
        self.yaw = 0.0
        self.max_hp = max_hp
        self.hp = max_hp
        self.alive = True
        self.next_think_t = 0.0
        self.next_attack_t = 0.0
        self.respawn_at = 0.0
        self._pending_respawn_msg = False
        self.template_dict = template_dict
        self.is_boss = bool(is_boss)
        self.dungeon_id = str(dungeon_id or "")
        self.poi_eid = int(poi_eid or 0)
        self._revived_poi_eid = 0
        self.dungeon_tier = int(dungeon_tier or 1)
        self.biome = str(biome or "")
        self.affixes = tuple(affixes or ())
        self.next_affix_t = 0.0
        self.detached_parts: set[str] = set()
        self.prev_moving = False
        self._last_actual_dmg = 0
        self._last_shield_alive_mb = 0
        self._last_shield_dr_pct = 0


def build_comp230_flask_delta(charges: float, world_time: float = 0.0) -> bytes:
    """Build exact 461 24B CID=230 FuelComponent delta updating key=3 (Health Flask charges)."""
    return (
        b"\xae\x01\x4e\xae\x02\x34\x04"
        + struct.pack("<f", max(0.0, float(charges)))
        + b"\x16"
        + struct.pack("<d", max(0.0, float(world_time)))
        + b"\x1e\x08\x1e\x1e"
    )


def patch_lp_cid230_flasks(c230_bytes: bytes, charges: float, world_time: float = 0.0) -> bytes:
    """Patch initial Health Flask charge count & timestamp inside FULL LocalPlayer CID=230."""
    if (
        len(c230_bytes) >= 21
        and c230_bytes[:8] == b"\xae\x01\x4e\xae\x02\x00\x32\x04"
        and c230_bytes[12] == 0x16
    ):
        return (
            c230_bytes[:8]
            + struct.pack("<f", max(0.0, float(charges)))
            + b"\x16"
            + struct.pack("<d", max(0.0, float(world_time)))
            + c230_bytes[21:]
        )
    return c230_bytes


def is_authentic_progression() -> bool:
    """Return True unless explicitly running in legacy max-out sandbox mode (`TROVE_PROGRESSION_MODE=sandbox`)."""
    return os.environ.get("TROVE_PROGRESSION_MODE", "authentic").strip().lower() != "sandbox"


def xp_needed_for_level(level: int) -> int:
    """Authentic Trove Lv.1..30 XP curve (`100 * lv ** 2.15`, 0 at Lv.30 cap)."""
    lv = max(1, int(level))
    if lv >= 30:
        return 0
    return max(100, int(round(100.0 * (lv ** 2.15))))


# 12-tier authentic Trove equipment rarities: (name_zh, base_pr, base_hp, base_atk, crit_dmg)
RARITY_TIERS: tuple[tuple[str, int, int, int, int], ...] = (
    ("罕见 (Uncommon)",      12,   120,   22,  8),
    ("稀有 (Rare)",          28,   280,   52, 12),
    ("史诗 (Epic)",          58,   560,  108, 18),
    ("传奇 (Legendary)",    110,  1050,  210, 24),
    ("圣物 (Relic)",        190,  1850,  380, 32),
    ("辉煌 (Resplendent)",  310,  3100,  640, 40),
    ("暗影1星 (Shadow 1)",  480,  4900, 1020, 48),
    ("暗影2星 (Shadow 2)",  700,  7200, 1520, 56),
    ("暗影3星 (Shadow 3)",  980, 10200, 2150, 65),
    ("暗影4星 (Shadow 4)", 1280, 13400, 2850, 75),
    ("暗影5星 (Shadow 5)", 1580, 16200, 3550, 85),
    ("璀璨/星辰 (Radiant)", 1850, 18500, 4200, 95),
)


_SLOT_STAT_WEIGHTS: dict[str, tuple[float, float, float, float]] = {
    # (pr_mult, hp_mult, atk_mult, crit_dmg_mult)
    "weapon": (1.00, 0.45, 1.00, 0.50),
    "hat":    (1.00, 1.15, 0.15, 0.35),
    "face":   (1.00, 0.90, 0.55, 0.25),
    "ring":   (0.65, 0.35, 0.65, 0.20),
}


def default_starter_gear() -> dict[str, dict]:
    """Return initial Tier-0 (Uncommon) Weapon/Hat/Face starter gear set."""
    t_name, b_pr, b_hp, b_atk, b_cd = RARITY_TIERS[0]
    out: dict[str, dict] = {}
    for sk in ("weapon", "hat", "face"):
        w_pr, w_hp, w_atk, w_cd = _SLOT_STAT_WEIGHTS[sk]
        out[sk] = {
            "uid": 0x400010 + ("weapon", "hat", "face").index(sk),
            "slot_kind": sk,
            "blueprint": "",
            "rarity_tier": 0,
            "rarity_name": t_name,
            "pr": max(4, int(round(b_pr * w_pr))),
            "hp": max(15, int(round(b_hp * w_hp))),
            "atk": max(3, int(round(b_atk * w_atk))),
            "crit_dmg": max(1, int(round(b_cd * w_cd))),
        }
    return out


def roll_equipment_for_world(
    world_difficulty: dict | None,
    slot_kind: str,
    seed: int = 0,
    *,
    is_boss: bool = False,
    is_miniboss: bool = False,
    rarity_boost: int = 0,
) -> dict:
    """Roll rarity tier & authentic PR/HP/ATK/CritDMG stats inside the current world's loot band."""
    wd = world_difficulty or {}
    t_lo = max(0, min(len(RARITY_TIERS) - 1, int(wd.get("drop_tier_min", 0))))
    t_hi = max(t_lo, min(len(RARITY_TIERS) - 1, int(wd.get("drop_tier_max", t_lo + 1))))
    h = abs(int(seed) * 1103515245 + 12345) & 0x7FFFFFFF
    span = max(1, t_hi - t_lo + 1)
    if is_boss:
        r_tier = max(t_lo, min(t_hi, t_hi - (h % max(1, min(2, span)))))
    elif is_miniboss:
        r_tier = max(t_lo, min(t_hi, t_lo + ((h % 100) * span) // 100))
    else:
        # Regular mobs heavily favor lower/mid part of band, occasional top roll
        roll_pct = h % 100
        if roll_pct < 65:
            r_tier = t_lo
        elif roll_pct < 92 or span <= 2:
            r_tier = min(t_hi, t_lo + 1)
        else:
            r_tier = t_hi
    if int(rarity_boost or 0) > 0:
        boost_v = int(rarity_boost)
        if is_boss:
            r_tier = min(len(RARITY_TIERS) - 1, max(r_tier, t_hi) + boost_v)
        else:
            r_tier = min(len(RARITY_TIERS) - 1, r_tier + boost_v)
    t_name, b_pr, b_hp, b_atk, b_cd = RARITY_TIERS[r_tier]
    sk = slot_kind if slot_kind in _SLOT_STAT_WEIGHTS else "weapon"
    w_pr, w_hp, w_atk, w_cd = _SLOT_STAT_WEIGHTS[sk]
    jitter = 0.92 + (((h >> 7) % 17) / 100.0)  # 0.92 .. 1.08
    return {
        "rarity_tier": r_tier,
        "rarity_name": t_name,
        "pr": max(4, int(round(b_pr * w_pr * jitter))),
        "hp": max(15, int(round(b_hp * w_hp * jitter))),
        "atk": max(3, int(round(b_atk * w_atk * jitter))),
        "crit_dmg": max(1, int(round(b_cd * w_cd * jitter))),
    }


def calc_player_stats(
    class_id: int = 1,
    level: int = 1,
    equipped_gear: dict | None = None,
    mastery_rank: int = 1,
) -> dict:
    """Compute authoritative Power Rank, MaxHP, Attack Power, Crit & Flask capacity from Lv + Gear."""
    lv = max(1, min(30, int(level)))
    cid = int(class_id)
    prof = CLASS_PROFILES.get(cid) or CLASS_PROFILES[1]
    hp_archetype = max(0.85, min(1.45, float(prof.get("hp_max", 2360.0)) / 2360.0))

    class_pr = 15 + lv * 22 + (lv * lv) // 2
    class_hp = int((350 + lv * 140 + lv * lv * 18) * hp_archetype)
    class_atk = max(110, int((75 + lv * 34 + lv * lv * 5) / math.sqrt(hp_archetype)))

    gear = equipped_gear if isinstance(equipped_gear, dict) else {}
    slot_pr = {"weapon": 0.0, "hat": 0.0, "face": 0.0, "ring": 0.0}
    slot_hp = {"weapon": 0.0, "hat": 0.0, "face": 0.0, "ring": 0.0}
    slot_atk = {"weapon": 0.0, "hat": 0.0, "face": 0.0, "ring": 0.0}
    gear_cd = 0.0
    max_tier = 0
    for sk in ("weapon", "hat", "face", "ring"):
        g = gear.get(sk)
        if isinstance(g, dict):
            slot_pr[sk] = float(max(0, int(g.get("pr", 0))))
            slot_hp[sk] = float(max(0, int(g.get("hp", 0))))
            slot_atk[sk] = float(max(0, int(g.get("atk", 0))))
            gear_cd += float(max(0, int(g.get("crit_dmg", 0))))
            max_tier = max(max_tier, int(g.get("rarity_tier", 0)))

    pet_pr = 10
    flask_pr = 5
    m_ranks = max(0, int(mastery_rank) - 1)
    mastery_pr = m_ranks * 4
    hp_m_mult = 1.0 + min(0.50, m_ranks * 0.005)
    atk_m_mult = 1.0 + min(0.40, m_ranks * 0.004)
    power_rank = max(1, int(class_pr + sum(slot_pr.values()) + pet_pr + flask_pr + mastery_pr))
    max_hp = max(150, int((class_hp + sum(slot_hp.values())) * hp_m_mult))
    attack_power = max(110, int((class_atk + sum(slot_atk.values())) * atk_m_mult))
    crit_hit = min(0.65, 0.08 + lv * 0.006 + max_tier * 0.012)
    crit_dmg = 50.0 + lv * 1.5 + gear_cd
    max_flasks = 10 + (lv // 10) * 2  # Lv1-9: 10, Lv10-19: 12, Lv20-29: 14, Lv30: 16
    return {
        "max_hp": max_hp,
        "attack_power": attack_power,
        "power_rank": power_rank,
        "crit_hit": crit_hit,
        "crit_dmg": crit_dmg,
        "max_flasks": max_flasks,
        "mastery_rank": int(max(1, mastery_rank)),
        "mastery_pr": float(mastery_pr),
        "class_pr": float(class_pr),
        "class_hp": float(class_hp),
        "class_atk": float(class_atk),
        "pet_pr": float(pet_pr),
        "flask_pr": float(flask_pr),
        "slot_pr": slot_pr,
        "slot_hp": slot_hp,
        "slot_atk": slot_atk,
    }


def patch_lp_cid7_stats(c7_bytes: bytes, stats: dict | None = None, *, max_flasks: int | None = None) -> bytes:
    """Patch LocalPlayer CID=7 stat float32 modifiers in-place (preserving exact length & tags)."""
    if not c7_bytes:
        return c7_bytes
    if not isinstance(stats, dict):
        return patch_lp_cid7_max_flasks(c7_bytes, int(max_flasks or 10))
    buf = bytearray(c7_bytes)
    n = len(buf)
    slot_pr = stats.get("slot_pr") or {}
    slot_hp = stats.get("slot_hp") or {}
    slot_atk = stats.get("slot_atk") or {}
    sum_slot_hp = sum(float(slot_hp.get(k, 0.0)) for k in ("weapon", "hat", "face"))
    sum_slot_atk = sum(float(slot_atk.get(k, 0.0)) for k in ("weapon", "face", "ring"))
    class_hp_mod = max(0.0, float(stats.get("max_hp", 500)) - 150.0 - sum_slot_hp)
    class_atk_mod = max(0.0, float(stats.get("attack_power", 110)) - 100.0 - sum_slot_atk)
    class_pr_mod = max(0.0, float(stats.get("class_pr", 37)) + float(stats.get("mastery_pr", 0.0)))
    pet_pr = float(stats.get("pet_pr", 10.0))
    flask_pr = float(stats.get("flask_pr", 5.0))
    crit_dmg_tot = max(0.0, float(stats.get("crit_dmg", 50.0)))
    eff_flasks = max(1, int(max_flasks if max_flasks is not None else stats.get("max_flasks", 10)))

    # Walk exact TLV-like modifier structs: \x00 <raw_stat:1> \x10 <mode:0|2> \x24 <f32:4> \x38 <len:1..48> <ascii_src>
    i = 0
    while i + 10 < n:
        if buf[i] == 0x00 and buf[i + 2] == 0x10 and buf[i + 3] in (0x00, 0x02) and buf[i + 4] == 0x24 and buf[i + 9] == 0x38:
            sln = buf[i + 10]
            if 1 <= sln <= 48 and i + 11 + sln <= n:
                src_raw = bytes(buf[i + 11:i + 11 + sln])
                if all(32 <= b < 127 for b in src_raw):
                    raw_stat = buf[i + 1]
                    mode_b = buf[i + 3]
                    src = src_raw.decode("ascii")
                    new_val: float | None = None
                    if raw_stat == 50 and mode_b == 2:  # stat=25 Power Rank
                        if src == "Weapon":
                            new_val = float(slot_pr.get("weapon", 0.0))
                        elif src == "Hat":
                            new_val = float(slot_pr.get("hat", 0.0))
                        elif src == "Face":
                            new_val = float(slot_pr.get("face", 0.0))
                        elif src == "Ring":
                            new_val = float(slot_pr.get("ring", 0.0))
                        elif src == "classmods":
                            new_val = class_pr_mod
                        elif src == "Pet":
                            new_val = pet_pr
                        elif src == "Flask":
                            new_val = flask_pr
                        elif src in ("subclassmods", "metamods", "dragonfriend03_powerrank", "FlaskEffect1", "geodemetamods", "GEM_USER_STATS"):
                            new_val = 0.0
                    elif raw_stat == 4:  # stat=2 MaxHP
                        if mode_b == 0:
                            if src in ("metamods", "GEM_USER_STATS"):
                                new_val = 0.0
                        elif mode_b == 2:
                            if src == "Weapon":
                                new_val = float(slot_hp.get("weapon", 0.0))
                            elif src == "Hat":
                                new_val = float(slot_hp.get("hat", 0.0))
                            elif src == "Face":
                                new_val = float(slot_hp.get("face", 0.0))
                            elif src == "classmods":
                                new_val = class_hp_mod
                            elif src in ("dragonfriend03_maxhealth", "GEM_USER_STATS"):
                                new_val = 0.0
                    elif raw_stat == 0:  # stat=0 Physical Damage
                        if mode_b == 0 and src == "metamods":
                            new_val = 0.0
                        elif mode_b == 2 and src == "GEM_USER_STATS":
                            new_val = 0.0
                    elif raw_stat == 2:  # stat=1 Magic / Primary Damage
                        if mode_b == 0 and src in ("metamods", "Pet"):
                            new_val = 0.0
                        elif mode_b == 2:
                            if src == "Weapon":
                                new_val = float(slot_atk.get("weapon", 0.0))
                            elif src == "Face":
                                new_val = float(slot_atk.get("face", 0.0))
                            elif src == "Ring":
                                new_val = float(slot_atk.get("ring", 0.0))
                            elif src == "classmods":
                                new_val = class_atk_mod
                            elif src == "GEM_USER_STATS":
                                new_val = 0.0
                    elif raw_stat == 32 and mode_b == 2:  # stat=16 MaxFlasks
                        if src == "Flask":
                            new_val = float(max(1, eff_flasks - 4))
                        elif src == "metamods":
                            new_val = 0.0
                    elif raw_stat == 44 and mode_b == 2:  # stat=22 CritDamage
                        if src == "Weapon":
                            new_val = crit_dmg_tot * 0.5
                        elif src == "Hat":
                            new_val = crit_dmg_tot * 0.5
                        elif src == "GEM_USER_STATS":
                            new_val = 0.0
                    if new_val is not None:
                        buf[i + 5:i + 9] = struct.pack("<f", float(new_val))
                    i += 11 + sln
                    continue
        i += 1
    return bytes(buf)


def patch_lp_cid7_max_flasks(c7_bytes: bytes, max_flasks: int = 20) -> bytes:
    """Adjust stat_id=16 (MaxFlasks) 'Flask' modifier in LocalPlayer CID=7 to match max_flasks."""
    target_mod = float(max(1, int(max_flasks) - 4))
    mod_bytes = struct.pack("<f", target_mod)
    patched, n_rep = re.subn(
        rb"(\x00\x20\x10\x02\x24)(.{4})(\x38\x05Flask)",
        lambda m: m.group(1) + mod_bytes + m.group(3),
        c7_bytes,
        count=1,
        flags=re.S,
    )
    return patched if n_rep else c7_bytes


def patch_mob_cid7_max_hp(eb: pc.EntityBlob, max_hp: float | int) -> None:
    """Patch CID=7 field 0x24 (tag 0x24, float32 MaxHP at offset 15..19) on spawned mob blobs."""
    hp_val = float(max(1, int(max_hp)))
    hp_bytes = struct.pack("<f", hp_val)
    for comp in eb.components:
        if comp.cid == 7 and len(comp.data) >= 20:
            raw = bytes(comp.data)
            if raw[14] == 0x24 and raw[19] == 0x34:
                comp.data = raw[:15] + hp_bytes + raw[19:]
                return
            idx = raw.find(b"\x24", 10, 24)
            if idx != -1 and idx + 5 < len(raw) and raw[idx + 5] == 0x34:
                comp.data = raw[:idx + 1] + hp_bytes + raw[idx + 5:]
                return


# Progressive Golden Thread / Adventure quest chain using real client objective IDs
QUEST_MILESTONES: dict[str, dict] = {
    "welcome": {
        "objective": "craftBombs",
        "xp": 50,
        "flux": 100,
        "glim": 80,
        "cubits": 300,
        "item_prefab": "$prefabs_item_crafting_warpseed_item_name",
        "item_qty": 3,
    },
    "explore": {
        "objective": "golden_thread_adventureworld_apply_style",
        "xp": 80,
        "flux": 150,
        "glim": 120,
        "cubits": 350,
        "item_prefab": "$prefabs_item_crafting_bulb_sun_item_name",
        "item_qty": 4,
    },
    "gather_build": {
        "objective": "craftBombs",
        "xp": 110,
        "flux": 120,
        "glim": 200,
        "cubits": 400,
        "item_prefab": "$prefabs_placeable_block_primal_green_item_name",
        "item_qty": 12,
    },
    "first_kill": {
        "objective": "quest_kill_dragon_ice",
        "xp": 180,
        "flux": 240,
        "glim": 180,
        "cubits": 500,
        "item_prefab": "$prefabs_loot_Hat_equipment_hat_033_name",
        "item_qty": 1,
    },
    "dungeon_clear": {
        "objective": "golden_thread_adventureworld_complete_dungeon",
        "xp": 320,
        "flux": 500,
        "glim": 350,
        "cubits": 1000,
        "item_prefab": "$prefabs_loot_Face_1_8_name",
        "item_qty": 1,
    },
}

def _resolve_cn_client_dir() -> str:
    """Locate local CN 1.0.1044 unpacked client directory if present."""
    candidates = (
        os.environ.get("TROVE_CN1044_DIR", "").strip(),
        os.path.join(os.path.dirname(BASE_DIR), "Client1044"),
    )
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return cand
    return os.path.join(os.path.dirname(BASE_DIR), "Client1044")


_CN_CLIENT_DIR = _resolve_cn_client_dir()
_CN_VALID_DDS_CACHE = os.path.join(BASE_DIR, "data", "cn_valid_dds.json")
_CN1044_ASSETS_CACHE_PATH = os.path.join(BASE_DIR, "data", "cn1044_valid_assets.json")
_CN1044_ASSETS_MEM: tuple[set[str], set[str], set[str]] | None = None

_CN_FALLBACK_STORE_DDS_MAP = {
    "CRYSTAL": b"ui/store/ui_store_chaos_box_01.dds",
    "RECENTLY_ADDED": b"ui/store/ui_store_pack_starter_best.dds",
    "DAILY_DEALS": b"ui/store/deals/deal_box_goldenchaos_01.dds",
    "CREDITPACK": b"ui/store/ui_store_pack_credits_12.dds",
    "GEMS": b"ui/store/ui_store_gem_dust.dds",
    "DRAGONS": b"ui/store/ui_store_dragoncoin_5.dds",
    "STYLE": b"ui/store/ui_store_pack_dinotamer.dds",
    "MORE": b"ui/store/ui_store_chaos_box_01.dds",
    "PLAYERCLASS": b"ui/store/ui_store_pack_dinotamer.dds",
}

_CN_EXCLUDED_PRODUCT_KEYWORDS = (
    b"SOLARION",
    b"BARD",
    b"CRIMEFIGHTER",
    b"VANGUARDIAN",
    b"MYSTIC",
    b"2018",
    b"2019",
    b"2020",
    b"2021",
    b"2022",
    b"2023",
    b"2024",
    b"2025",
    b"2026",
)


def load_cn_valid_dds() -> set[str]:
    """Load lowercase relative `.dds` paths verified in CN 1.0.1044 `.tfi` archives."""
    if os.path.isdir(_CN_CLIENT_DIR):
        valid: set[str] = set()
        for root, _, files in os.walk(_CN_CLIENT_DIR):
            for fname in files:
                if not fname.endswith(".tfi"):
                    continue
                rel_dir = os.path.relpath(root, _CN_CLIENT_DIR).replace("\\", "/")
                data = open(os.path.join(root, fname), "rb").read()
                for m in re.findall(rb"[A-Za-z0-9_./-]+\.dds", data):
                    name = m.decode("ascii", "ignore")
                    full_rel = name if "/" in name else (f"{rel_dir}/{name}" if rel_dir != "." else name)
                    valid.add(full_rel.lower())
                    valid.add(name.lower())
        if valid:
            try:
                os.makedirs(os.path.dirname(_CN_VALID_DDS_CACHE), exist_ok=True)
                with open(_CN_VALID_DDS_CACHE, "w", encoding="utf-8") as fh:
                    json.dump(sorted(valid), fh, ensure_ascii=False)
            except OSError:
                pass
            return valid
    if os.path.isfile(_CN_VALID_DDS_CACHE):
        try:
            return set(json.load(open(_CN_VALID_DDS_CACHE, "r", encoding="utf-8")))
        except Exception:
            pass
    return {v.decode("ascii").lower() for v in _CN_FALLBACK_STORE_DDS_MAP.values()} | {
        "ui/store/ui_store_gem_booster_025.dds",
        "ui/store/ui_store_dragon_coin_333.dds",
        "ui/store/ui_store_pack_chaos_02.dds",
        "ui/store/deals/deal_store_wings_turkey.dds",
        "ui/store/ui_store_chaos_box_10.dds",
        "ui/store/ui_store_chaos_box_100_golden_1.dds",
    }


def _rewrite_missing_dds_in_entry(entry_bytes: bytes, valid_dds: set[str], fallback_dds: bytes) -> bytes:
    """Replace any non-CN `.dds` path inside a Store product blob while updating its ULEB128 length prefix."""
    matches = list(re.finditer(rb"(?:ui|textures)/[A-Za-z0-9_./-]+\.dds", entry_bytes))
    if not matches:
        return entry_bytes
    out = bytearray()
    last = 0
    changed = False
    for m in matches:
        dds_str = m.group(0).decode("ascii", "ignore").lower()
        if dds_str in valid_dds:
            continue
        start = m.start()
        # Locate preceding ULEB128 length encoding exact byte length of the path
        old_len = m.end() - start
        old_enc = pc.uleb_enc(old_len)
        if start >= len(old_enc) and entry_bytes[start - len(old_enc):start] == old_enc:
            out += entry_bytes[last:start - len(old_enc)]
            out += pc.uleb_enc(len(fallback_dds)) + fallback_dds
            last = m.end()
            changed = True
    if not changed:
        return entry_bytes
    out += entry_bytes[last:]
    return bytes(out)


def _resolve_client461_dir() -> str:
    """Locate Client461 Live directory across dev workspace, standalone release, env override, or Steam."""
    candidates = []
    env_dir = os.environ.get("TROVE_CLIENT461_DIR", "").strip()
    if env_dir:
        candidates.append(env_dir)
    candidates.extend([
        os.path.join(BASE_DIR, "Client461", "Trove", "Games", "Trove", "Live"),
        os.path.join(os.path.dirname(BASE_DIR), "Client461", "Trove", "Games", "Trove", "Live"),
        os.path.join(os.path.dirname(BASE_DIR), "PrivateServer", "Client461", "Trove", "Games", "Trove", "Live"),
        os.path.join(os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"), "Steam", "steamapps", "common", "Trove", "Games", "Trove", "Live"),
    ])
    for cand in candidates:
        if cand and os.path.isdir(cand):
            return cand
    return os.path.join(BASE_DIR, "Client461", "Trove", "Games", "Trove", "Live")


_CLIENT461_DIR = _resolve_client461_dir()
_INTL461_ASSETS_CACHE_PATH = os.path.join(BASE_DIR, "data", "intl461_valid_assets.json")
_INTL461_ASSETS_MEM: tuple[set[str], set[str]] | None = None
_TFA_DIR_CACHE: dict[str, dict[str, bytes]] = {}
_CN1044_TFA_DIR_CACHE: dict[str, dict[str, bytes]] = {}
_CLIENT461_BP_PATH_MAP: tuple[dict[str, str], set[str]] | None = None
_CLIENT461_SKIN_PARTS_CACHE: dict[str, list[tuple[str, str, str]]] = {}


def _load_client461_blueprint_path_map() -> tuple[dict[str, str], set[str]]:
    """Scan Client461 `blueprints/**/index.tfi` via ULEB128 to map basename/stem -> relative blueprint path and exact path set."""
    global _CLIENT461_BP_PATH_MAP
    if _CLIENT461_BP_PATH_MAP is not None:
        return _CLIENT461_BP_PATH_MAP
    bp_map: dict[str, str] = {}
    exact_bps: set[str] = set()
    bp_dir = os.path.join(_CLIENT461_DIR, "blueprints")
    if os.path.isdir(bp_dir):
        def _score(rel_path: str) -> tuple[int, int, int, str]:
            low = rel_path.lower()
            return (0 if "_lvl1/" in low else 1, low.count("/"), len(low), low)

        for root, _, files in os.walk(bp_dir):
            if "index.tfi" not in files:
                continue
            rel_dir = os.path.relpath(root, bp_dir).replace("\\", "/")
            try:
                data = open(os.path.join(root, "index.tfi"), "rb").read()
                p = 0
                while p < len(data):
                    nlen, p = pc.uleb_dec(data, p)
                    nm = data[p:p + nlen].decode("ascii", "ignore")
                    p += nlen
                    for _ in range(4):
                        _, p = pc.uleb_dec(data, p)
                    rel_full = nm if rel_dir == "." else f"{rel_dir}/{nm}"
                    exact_bps.add(rel_full.lower())
                    base_l = nm.lower()
                    if base_l not in bp_map or _score(rel_full) < _score(bp_map[base_l]):
                        bp_map[base_l] = rel_full
                    if base_l.endswith(".blueprint"):
                        stem_full = rel_full[:-10]
                        stem_base = base_l[:-10]
                        exact_bps.add(stem_full.lower())
                        if stem_base not in bp_map or _score(stem_full) < _score(bp_map[stem_base]):
                            bp_map[stem_base] = stem_full
            except Exception:
                continue
    _CLIENT461_BP_PATH_MAP = (bp_map, exact_bps)
    return _CLIENT461_BP_PATH_MAP


def _resolve_client461_blueprint(name: str) -> str:
    """Resolve a bare Client461 blueprint/stem name to its relative path under `blueprints/`, preserving `.blueprint` suffix iff provided."""
    s = str(name or "").strip()
    if not s or "/" in s:
        return s
    bp_map, _ = _load_client461_blueprint_path_map()
    found = bp_map.get(s.lower())
    if not found:
        return s
    if s.lower().endswith(".blueprint"):
        return found if found.lower().endswith(".blueprint") else (found + ".blueprint")
    return found[:-10] if found.lower().endswith(".blueprint") else found

_CLASS_ID_TO_BINFAB: dict[int, str] = {
    0: "knight",
    1: "gunslinger",
    2: "faetrickster",
    3: "dracolyte",
    4: "neonninja",
    5: "candybarbarian",
    6: "icemage",
    7: "shadowhunter",
    8: "piratelord",
    9: "adventurer",
    10: "tombraiser",
    11: "lunarlancer",
    12: "spirittank",
    13: "chloromancer",
    14: "dinotamer",
    15: "crimefighter",
    16: "bard",
    17: "solarion",
}


def load_intl461_valid_assets() -> tuple[set[str], set[str]]:
    """Return (valid_dds_png, valid_blueprints) indexed from Client461 .tfi archives."""
    global _INTL461_ASSETS_MEM
    if _INTL461_ASSETS_MEM is not None:
        return _INTL461_ASSETS_MEM
    if os.path.isfile(_INTL461_ASSETS_CACHE_PATH):
        try:
            obj = json.load(open(_INTL461_ASSETS_CACHE_PATH, "r", encoding="utf-8"))
            dds = set(obj.get("dds") or ())
            bps = set(obj.get("bps") or ())
            if dds and bps:
                _INTL461_ASSETS_MEM = (dds, bps)
                return _INTL461_ASSETS_MEM
        except Exception:
            pass
    if os.path.isdir(_CLIENT461_DIR):
        dds: set[str] = set()
        bps: set[str] = set()
        def _iter_tfi_names(data: bytes, pattern: bytes, exts: tuple[str, ...]) -> list[str]:
            import primary_codec as _pc
            out: list[str] = []
            p = 0
            n = len(data)
            try:
                while p < n:
                    nlen, p = _pc.uleb_dec(data, p)
                    if nlen < 0 or p + nlen > n:
                        raise ValueError("invalid tfi name length")
                    nm = data[p : p + nlen].decode("ascii", "ignore")
                    p += nlen
                    for _ in range(4):
                        _, p = _pc.uleb_dec(data, p)
                    if nm.lower().endswith(exts):
                        out.append(nm)
                return out
            except Exception:
                return [m.group(0).decode("ascii", "ignore") for m in re.finditer(pattern, data)]

        for sub in ("textures", "ui"):
            sub_dir = os.path.join(_CLIENT461_DIR, sub)
            if not os.path.isdir(sub_dir):
                continue
            for root, _, files in os.walk(sub_dir):
                for fname in files:
                    if not fname.endswith(".tfi"):
                        continue
                    rel_dir = os.path.relpath(root, _CLIENT461_DIR).replace("\\", "/")
                    data = open(os.path.join(root, fname), "rb").read()
                    for name in _iter_tfi_names(data, rb"[A-Za-z0-9_./\[\]-]+\.(?:dds|png)", (".dds", ".png")):
                        full_rel = name if "/" in name else (f"{rel_dir}/{name}" if rel_dir != "." else name)
                        dds.add(full_rel.lower())
                        dds.add(name.lower())
                        dds.add(os.path.basename(name).lower())
        bp_dir = os.path.join(_CLIENT461_DIR, "blueprints")
        if os.path.isdir(bp_dir):
            for root, _, files in os.walk(bp_dir):
                for fname in files:
                    if not fname.endswith(".tfi"):
                        continue
                    data = open(os.path.join(root, fname), "rb").read()
                    for raw_name in _iter_tfi_names(data, rb"[A-Za-z0-9_./\[\]-]+\.blueprint", (".blueprint",)):
                        name = raw_name.lower()
                        bps.add(name)
                        bps.add(os.path.basename(name))
        if dds and bps:
            try:
                os.makedirs(os.path.dirname(_INTL461_ASSETS_CACHE_PATH), exist_ok=True)
                with open(_INTL461_ASSETS_CACHE_PATH, "w", encoding="utf-8") as fh:
                    json.dump({"dds": sorted(dds), "bps": sorted(bps)}, fh, ensure_ascii=False)
            except OSError:
                pass
            _INTL461_ASSETS_MEM = (dds, bps)
            return _INTL461_ASSETS_MEM
    _INTL461_ASSETS_MEM = (load_cn_valid_dds(), set())
    return _INTL461_ASSETS_MEM


def load_cn1044_valid_assets() -> tuple[set[str], set[str], set[str]]:
    """Return (valid_dds, valid_blueprints, valid_prefabs) indexed from CN 1.0.1044 `.tfi` archives."""
    global _CN1044_ASSETS_MEM
    if _CN1044_ASSETS_MEM is not None:
        return _CN1044_ASSETS_MEM
    if os.path.isfile(_CN1044_ASSETS_CACHE_PATH):
        try:
            obj = json.load(open(_CN1044_ASSETS_CACHE_PATH, "r", encoding="utf-8"))
            dds = {str(x).lower() for x in (obj.get("dds") or ())}
            bps = {str(x).lower() for x in (obj.get("bps") or ())}
            prefabs = {str(x).lower() for x in (obj.get("prefabs") or ())}
            if dds and bps and prefabs:
                _CN1044_ASSETS_MEM = (dds, bps, prefabs)
                return _CN1044_ASSETS_MEM
        except Exception:
            pass
    dds: set[str] = set()
    bps: set[str] = set()
    prefabs: set[str] = set()
    if os.path.isdir(_CN_CLIENT_DIR):
        for root, _, files in os.walk(_CN_CLIENT_DIR):
            if "index.tfi" not in files:
                continue
            rel_dir = os.path.relpath(root, _CN_CLIENT_DIR).replace("\\", "/").lower()
            if rel_dir == ".":
                rel_dir = ""
            raw = open(os.path.join(root, "index.tfi"), "rb").read()
            names: list[str] = []
            p = 0
            try:
                while p < len(raw):
                    nlen, p = pc.uleb_dec(raw, p)
                    if nlen <= 0 or nlen > 260 or p + nlen > len(raw):
                        raise ValueError("bad tfi name len")
                    nm = raw[p:p + nlen].decode("ascii", "ignore")
                    p += nlen
                    for _ in range(4):
                        _, p = pc.uleb_dec(raw, p)
                    names.append(nm)
            except Exception:
                names = [
                    m.group(0).decode("ascii", "ignore")
                    for m in re.finditer(rb"[A-Za-z0-9_./\[\]-]{3,180}\.[A-Za-z0-9]{2,12}", raw)
                ]
            for nm in names:
                s = nm.strip().replace("\\", "/").lower().lstrip("/")
                full = f"{rel_dir}/{s}" if rel_dir else s
                if s.endswith(".dds"):
                    dds.add(os.path.basename(s))
                    dds.add(full)
                elif s.endswith(".blueprint"):
                    bps.add(os.path.basename(s))
                    if rel_dir and rel_dir != "blueprints":
                        bps.add(full)
                elif s.endswith(".binfab") or full.startswith("prefabs/"):
                    pc_str = full[8:] if full.startswith("prefabs/") else full
                    if pc_str.endswith(".binfab"):
                        pc_str = pc_str[:-7]
                    prefabs.add(pc_str)
        if dds and bps and prefabs:
            try:
                os.makedirs(os.path.dirname(_CN1044_ASSETS_CACHE_PATH), exist_ok=True)
                with open(_CN1044_ASSETS_CACHE_PATH, "w", encoding="utf-8") as fh:
                    json.dump(
                        {"dds": sorted(dds), "bps": sorted(bps), "prefabs": sorted(prefabs)},
                        fh, ensure_ascii=False,
                    )
            except OSError:
                pass
    if not dds:
        dds = load_cn_valid_dds()
    _CN1044_ASSETS_MEM = (dds, bps, prefabs)
    return _CN1044_ASSETS_MEM


def is_cn1044_valid_prefab(prefab: str) -> bool:
    """Return True if a prefab or blueprint exists in the indexed CN 1.0.1044 archives."""
    raw = str(prefab or "").strip().replace("\\", "/").lower().lstrip("/")
    if not raw:
        return True
    _, bps, prefabs = load_cn1044_valid_assets()
    if not prefabs and not bps:
        return True
    if raw.endswith(".blueprint"):
        if not bps:
            return True
        return raw in bps or os.path.basename(raw) in bps
    if raw.startswith("prefabs/"):
        raw = raw[8:]
    if raw.endswith(".binfab"):
        raw = raw[:-7]
    if not prefabs:
        return True
    return raw in prefabs


def is_cn1044_valid_blueprint(mesh: str) -> bool:
    """Return True if a blueprint mesh (with or without `.blueprint` suffix) exists in CN 1.0.1044 archives."""
    raw = str(mesh or "").strip().replace("\\", "/").lower().lstrip("/")
    if not raw:
        return True
    _, bps, _ = load_cn1044_valid_assets()
    if not bps:
        return True
    base = os.path.basename(raw)
    if raw in bps or base in bps:
        return True
    if not raw.endswith(".blueprint"):
        return (raw + ".blueprint") in bps or (base + ".blueprint") in bps
    return False


def _load_tfa_binfab(prefabs_root: str, cache: dict[str, dict[str, bytes]], prefab_path: str) -> bytes | None:
    """Shared reader loading raw `.binfab` bytes from `<prefabs_root>/<dir>/index.tfi` + `archive0.tfa`."""
    rel = str(prefab_path or "").strip().strip("/").replace("\\", "/")
    if not rel or not prefabs_root:
        return None
    if rel.endswith(".binfab"):
        rel = rel[:-7]
    dirpath = os.path.join(prefabs_root, os.path.dirname(rel))
    if not os.path.isdir(dirpath):
        dirpath_low = os.path.join(prefabs_root, os.path.dirname(rel).lower())
        if os.path.isdir(dirpath_low):
            dirpath = dirpath_low
    fname = (os.path.basename(rel) + ".binfab").lower()
    entries = cache.get(dirpath)
    if entries is None:
        tfi_p = os.path.join(dirpath, "index.tfi")
        tfa_p = os.path.join(dirpath, "archive0.tfa")
        entries = {}
        if os.path.isfile(tfi_p) and os.path.isfile(tfa_p):
            try:
                tfi = open(tfi_p, "rb").read()
                tfa_raw = open(tfa_p, "rb").read()
                pos = 0
                out = bytearray()
                while pos < len(tfa_raw):
                    d = zlib.decompressobj(15)
                    ch = d.decompress(tfa_raw[pos:])
                    cons = len(tfa_raw[pos:]) - len(d.unused_data)
                    if cons == 0:
                        break
                    out += ch
                    pos += cons
                decomp = bytes(out)
                p = 0
                while p < len(tfi):
                    nlen, p = pc.uleb_dec(tfi, p)
                    nm = tfi[p:p + nlen].decode("ascii", "replace")
                    p += nlen
                    aidx, p = pc.uleb_dec(tfi, p)
                    off, p = pc.uleb_dec(tfi, p)
                    sz, p = pc.uleb_dec(tfi, p)
                    _h, p = pc.uleb_dec(tfi, p)
                    entries[nm.lower()] = decomp[off:off + sz] if aidx == 0 else b""
            except Exception:
                entries = {}
        cache[dirpath] = entries
    return entries.get(fname)


def _load_client461_binfab(prefab_path: str) -> bytes | None:
    """Load raw `.binfab` bytes from Client461 `prefabs/<dir>/index.tfi` + `archive0.tfa`."""
    return _load_tfa_binfab(os.path.join(_CLIENT461_DIR, "prefabs"), _TFA_DIR_CACHE, prefab_path)


def _load_cn1044_binfab(prefab_path: str) -> bytes | None:
    """Load raw `.binfab` bytes from CN 1.0.1044 `Client1044/prefabs/<dir>/index.tfi` + `archive0.tfa`."""
    return _load_tfa_binfab(os.path.join(_CN_CLIENT_DIR, "prefabs"), _CN1044_TFA_DIR_CACHE, prefab_path)


def _load_active_binfab(prefab_path: str) -> bytes | None:
    """Load raw `.binfab` bytes matching the active client version (461 or CN 1.0.1044)."""
    if comp40_is_intl():
        return _load_client461_binfab(prefab_path)
    return _load_cn1044_binfab(prefab_path)


def binfab_to_slot_blob(binfab: bytes, prefab_path: str, uid: int) -> bytes:
    """Convert an archive `.binfab` into an exact wire slot blob (`01 01 <sub_tag> <uid> <inner_len> ...`)."""
    sub_tag = binfab[0]
    _, pos = pc.uleb_dec(binfab, 1)
    orig_ilen, pos = pc.uleb_dec(binfab, pos)
    inner = binfab[pos:pos + orig_ilen]
    p = 0
    new_inner = bytearray()
    pb = str(prefab_path or "").strip().strip("/").encode("ascii", "ignore")
    while p < len(inner):
        cid, p = pc.uleb_dec(inner, p)
        clen, p = pc.uleb_dec(inner, p)
        cdata = inner[p:p + clen]
        p += clen
        if cid == 0:
            cdata = b"\x08" + pc.uleb_enc(len(pb)) + pb + b"\x20\x04\x1e"
        elif cid == 98:
            cdata = cdata.replace(b"\xe0\x02\x01\xf0\x02", b"\xe0\x02\x02\xf0\x02", 1)
        elif cid == 298:
            cdata = b"\x1e"
        elif cid == 738 and pb.startswith(b"collections/mount/"):
            # SCID=369 (zigzag 738): retail LP mount slot strips raw binfab stat modifiers to 0x1e
            cdata = b"\x1e"
        new_inner += pc.uleb_enc(cid) + pc.uleb_enc(len(cdata)) + cdata
    return b"\x01\x01" + bytes([sub_tag]) + pc.uleb_enc(int(uid)) + pc.uleb_enc(len(new_inner)) + bytes(new_inner)


def _load_client461_class_abilities(class_id: int) -> list[str]:
    """Extract ordered, locally-present `abilities/...` paths from active client `prefabs/class/<cls>.binfab`."""
    cid = int(class_id)
    cname = _CLASS_ID_TO_BINFAB.get(cid)
    if cname:
        bf = _load_active_binfab(f"class/{cname}")
        if bf:
            found: list[str] = []
            i = 0
            while True:
                idx = bf.find(b"abilities/", i)
                if idx == -1:
                    break
                if idx >= 1:
                    ln = bf[idx - 1]
                    if 10 <= ln <= 120 and idx + ln <= len(bf):
                        seg = bf[idx:idx + ln]
                        if all(32 <= b < 127 for b in seg):
                            st = seg.decode("ascii")
                            if not st.startswith("abilities/subclass/") and st not in found:
                                if _load_active_binfab(st) is not None:
                                    found.append(st)
                i = idx + 10
            if found:
                return found
    prof = CLASS_PROFILES.get(cid) or CLASS_PROFILES[1]
    direct = [str(ab) for ab in (prof.get("abilities") or ()) if _load_active_binfab(str(ab)) is not None]
    if direct:
        return direct
    if not comp40_is_intl() and cid in _CN1044_SKILL_CLASS_FALLBACK:
        fb_cid = _CN1044_SKILL_CLASS_FALLBACK[cid]
        if fb_cid != cid:
            return _load_client461_class_abilities(fb_cid)
    return []


def _load_client461_skin_parts(skin_name: str) -> list[tuple[str, str, str]]:
    """Extract base body attachment `(mesh_bp, ap_bone, vfx)` tuples from Client461 `skins/<skin_name>.binfab`."""
    sk = str(skin_name or "").strip().strip("/")
    if not sk:
        return []
    if sk.startswith("collections/costume/"):
        sk = sk[len("collections/costume/"):]
    elif sk.startswith("skins/"):
        sk = sk[6:]
    if sk in _CLIENT461_SKIN_PARTS_CACHE:
        return _CLIENT461_SKIN_PARTS_CACHE[sk]
    bf = _load_client461_binfab(f"skins/{sk}")
    out: list[tuple[str, str, str]] = []
    if bf:
        idx = bf.find(b"\xbe\x01\xae")
        if idx >= 0:
            try:
                _, _w, p = _twn_read_tag(bf, idx)
                cnt, _ew, p = _twn_read_tag(bf, p)
                if p < len(bf) and bf[p] == 0x00:
                    p += 1
                for _ in range(cnt):
                    if p >= len(bf):
                        break
                    _slot, p = pc.uleb_dec(bf, p)
                    mesh = ""
                    ap = ""
                    vfx = ""
                    while p < len(bf):
                        fid, fw, np = _twn_read_tag(bf, p)
                        if fw == 0x0F:
                            p = np
                            break
                        ve = _twn_skip_val(bf, np, fw)
                        if fw == 4:
                            ln, sp = pc.uleb_dec(bf, np)
                            val = bf[sp:ve].decode("ascii", "ignore")
                            if fid == 0:
                                mesh = val
                            elif fid == 1:
                                ap = val
                            elif fid == 2:
                                vfx = val
                        p = ve
                    if mesh and ap and "_ui" not in mesh.lower() and ap.startswith(("AP_", "VFX_", "prop_")):
                        out.append((_resolve_client461_blueprint(mesh), ap, vfx))
            except Exception:
                out = []
    _CLIENT461_SKIN_PARTS_CACHE[sk] = out
    return out


_CN1044_SKIN_META_CACHE: dict[str, dict] = {}


def _normalize_skin_name(skin_name: str | None) -> str:
    """Normalize costume/skin path to bare skin key (e.g. `neon_ninja_reboot`)."""
    sk = str(skin_name or "").strip().replace("\\", "/").strip("/")
    if not sk:
        return ""
    if sk.startswith("collections/costume/"):
        sk = sk[len("collections/costume/"):]
    elif sk.startswith("skins/"):
        sk = sk[6:]
    if sk.endswith(".binfab"):
        sk = sk[:-7]
    return sk.strip("/")


def _load_cn1044_skin_meta(skin_name: str) -> dict:
    """Extract `(parts, head_scale, vfx_bytes)` from CN 1.0.1044 `skins/<skin_name>.binfab`."""
    sk = _normalize_skin_name(skin_name)
    if not sk:
        return {"parts": [], "head_scale": 0.5, "vfx_bytes": b""}
    cached = _CN1044_SKIN_META_CACHE.get(sk)
    if cached is not None:
        return cached
    bf = _load_cn1044_binfab(f"skins/{sk}")
    parts: list[tuple[str, str, str]] = []
    head_scale = 0.5
    vfx_bytes = b""
    if bf:
        idx = bf.find(b"\xbe\x02\xae")
        if idx >= 0:
            try:
                _, _w, p = _twn_read_tag(bf, idx)
                _cnt, _ew, p = _twn_read_tag(bf, p)
                if p < len(bf) and bf[p] == 0x00:
                    p += 1
                if p < len(bf):
                    _etag, p = pc.uleb_dec(bf, p)
                while p < len(bf):
                    tfid, tfw, tnp = _twn_read_tag(bf, p)
                    if tfw == 0x0F:
                        break
                    tve = _twn_skip_val(bf, tnp, tfw)
                    if tfid == 1:
                        map_idx = bf.find(b"\xae", tnp, tve)
                        if map_idx >= 0:
                            cnt, _ew2, mp = _twn_read_tag(bf, map_idx)
                            if mp < tve and bf[mp] == 0x00:
                                mp += 1
                            for _ in range(cnt):
                                if mp >= tve:
                                    break
                                _slot, mp = pc.uleb_dec(bf, mp)
                                mesh = ""
                                ap = ""
                                vfx = ""
                                while mp < tve:
                                    fid, fw, np = _twn_read_tag(bf, mp)
                                    if fw == 0x0F:
                                        mp = np
                                        break
                                    ve = _twn_skip_val(bf, np, fw)
                                    if fw == 4:
                                        ln, sp = pc.uleb_dec(bf, np)
                                        val = bf[sp:ve].decode("ascii", "ignore")
                                        if fid == 0:
                                            mesh = val
                                        elif fid == 1:
                                            ap = val
                                        elif fid == 2:
                                            vfx = val
                                    mp = ve
                                if mesh and ap and "_ui" not in mesh.lower() and ap.startswith(("AP_", "VFX_", "prop_")):
                                    bare = mesh[:-10] if (mesh.lower().startswith("c_p_") and mesh.lower().endswith(".blueprint")) else mesh
                                    if is_cn1044_valid_blueprint(bare):
                                        parts.append((bare, ap, vfx))
                    elif tfid == 2 and tfw == 2 and (tve - tnp) == 4:
                        head_scale = float(struct.unpack_from("<f", bf, tnp)[0])
                    elif tfid == 3:
                        raw_vfx = bf[p:tve]
                        if raw_vfx.startswith(b"\xae\x03"):
                            vfx_bytes = raw_vfx
                    p = tve
            except Exception:
                parts = []
                head_scale = 0.5
                vfx_bytes = b""
    res = {"parts": parts, "head_scale": head_scale, "vfx_bytes": vfx_bytes}
    _CN1044_SKIN_META_CACHE[sk] = res
    return res


def _load_cn1044_skin_parts(skin_name: str) -> list[tuple[str, str, str]]:
    """Extract base body attachment `(bare_mesh, ap_bone, vfx)` tuples from CN 1.0.1044 `skins/<skin_name>.binfab`."""
    return list(_load_cn1044_skin_meta(skin_name).get("parts") or ())


_BASE_COMP83_TAIL_CACHE: bytes | None = None
_BASE_LP_COMPS_CACHE: dict[int, bytes] | None = None

# CN 1.0.1044 ships 18 class slots in every class-indexed component (local_player.json
# is the ground truth: CID=10 header 3e a0 02 00, CID=219 header 3e ae 12 00,
# CID=110 has 18 appearance structs, CID=214 has 18 costume slots + 126B tail table).
# The earlier "trim to 15" rewrite silently dropped 3 slots plus several fields and
# made class switching crash the client; never reintroduce it here.
_CN1044_MAX_CLASSES = 18


def _twn_read_tag(buf: bytes, pos: int) -> tuple[int, int, int]:
    u, pos = pc.uleb_dec(buf, pos)
    val = pc.zz_dec(u)
    wire = val & 7
    if wire == 7:
        wire = val & 0x3F
        fid = 0x7FFFFFFF if wire == 0x0F else (val >> 6)
    else:
        fid = val >> 3
    return fid, wire, pos


def _twn_encode_tag(fid: int, wire: int) -> bytes:
    if (wire & 7) == 7 or wire > 6:
        val = (fid << 6) | (wire & 0x3F)
    else:
        val = (fid << 3) | (wire & 7)
    return pc.uleb_enc(pc.zz_enc(val))


def _twn_skip_val(buf: bytes, pos: int, wire: int) -> int:
    if wire in (0, 1):
        _, pos = pc.uleb_dec(buf, pos)
        return pos
    if wire == 2:
        return pos + 4
    if wire == 3:
        return pos + 8
    if wire in (4, 0x2F):
        ln, pos = pc.uleb_dec(buf, pos)
        return pos + ln
    if wire == 6:
        cnt, ew, pos = _twn_read_tag(buf, pos)
        for _ in range(cnt):
            pos = _twn_skip_val(buf, pos, ew)
        return pos
    if wire == 0x17:
        while pos < len(buf):
            _, fw, pos = _twn_read_tag(buf, pos)
            if fw == 0x0F:
                break
            pos = _twn_skip_val(buf, pos, fw)
        return pos
    if wire == 0x1F:
        _, ew, pos = _twn_read_tag(buf, pos)
        while pos < len(buf):
            _, iw, pos = _twn_read_tag(buf, pos)
            if iw == 4:
                break
            if iw == 2:
                pos = _twn_skip_val(buf, pos, ew)
        return pos
    if wire in (0x27, 0x37, 0x3F):
        _, vw, pos = _twn_read_tag(buf, pos)
        while pos < len(buf):
            u, pos = pc.uleb_dec(buf, pos)
            op = pc.zz_dec(u) & 7
            if op == 4:
                break
            if op in (1, 2):
                pos = _twn_skip_val(buf, pos, vw)
        return pos
    raise ValueError(f"Unsupported Trove wire type 0x{wire:x} at pos={pos}")


def _twn_trim_vecs_cn1044(
    raw: bytes,
    max_vec_lens: dict[int, int],
    drop_fids: frozenset[int] = frozenset(),
) -> bytes:
    """Trim 18-class wire vectors to CN 1.0.1044 15-class capacity and drop post-1044 fields."""
    if not raw:
        return raw
    try:
        out = bytearray()
        pos = 0
        while pos < len(raw):
            f_start = pos
            fid, wire, pos = _twn_read_tag(raw, pos)
            if wire == 0x0F:
                out += raw[f_start:pos]
                return bytes(out)
            v_start = pos
            v_end = _twn_skip_val(raw, pos, wire)
            if fid in drop_fids:
                pos = v_end
                continue
            if wire == 0x1F and fid in max_vec_lens:
                cap = max_vec_lens[fid]
                decl_cnt, ew, vp = _twn_read_tag(raw, v_start)
                out += raw[f_start:v_start]
                out += _twn_encode_tag(min(decl_cnt, cap), ew)
                while vp < v_end:
                    i_start = vp
                    idx, iw, vp = _twn_read_tag(raw, vp)
                    if iw == 4:
                        out += raw[i_start:vp]
                        break
                    if iw == 2:
                        iv_end = _twn_skip_val(raw, vp, ew)
                        if 0 <= idx < cap:
                            out += raw[i_start:iv_end]
                        vp = iv_end
                    else:
                        out += raw[i_start:vp]
                pos = v_end
                continue
            out += raw[f_start:v_end]
            pos = v_end
        return bytes(out)
    except Exception:
        return raw


def load_base_lp_components() -> dict[int, bytes]:
    """Lazily load raw base components from data/synth_templates/local_player.json."""
    global _BASE_LP_COMPS_CACHE
    if _BASE_LP_COMPS_CACHE is not None:
        return _BASE_LP_COMPS_CACHE
    comps_map: dict[int, bytes] = {}
    tpl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "synth_templates", "local_player.json")
    try:
        if os.path.isfile(tpl_path):
            with open(tpl_path, "r", encoding="utf-8") as f:
                obj = json.load(f)
            eb = obj.get("entity_blob") or obj
            for entry in eb.get("components") or []:
                cid = int(entry.get("cid", -1))
                b64 = entry.get("data_b64")
                if cid >= 0 and b64:
                    raw = base64.b64decode(b64)
                    if cid == 110:
                        # Only fix the placeholder "Headless" struct; keep all 18
                        # appearance structs and the original trailing fields.
                        raw = _sanitize_comp110_headless(raw.replace(b"\x80\x01\x00\x1e", b"\x80\x01\x02\x1e"))
                    # CID=10 / 214 / 219 / 279 must stay byte-for-byte at their
                    # native 18-slot layout.  Trimming them made the client reject
                    # the component during a class switch (see 2026-11-16 diag).
                    comps_map[cid] = raw
    except Exception:
        comps_map = {}
    _BASE_LP_COMPS_CACHE = comps_map
    return _BASE_LP_COMPS_CACHE


def _get_base_comp83_tail() -> bytes:
    """Return the post-credits tail of CID=83 (currency 'USD' + 26 entitlements + flags)."""
    global _BASE_COMP83_TAIL_CACHE
    if _BASE_COMP83_TAIL_CACHE is not None:
        return _BASE_COMP83_TAIL_CACHE
    c83 = load_base_lp_components().get(83, b"")
    idx = c83.find(b"\x58\x03USD")
    if idx >= 0:
        _BASE_COMP83_TAIL_CACHE = c83[idx:]
    else:
        _BASE_COMP83_TAIL_CACHE = b"\x1e"
    return _BASE_COMP83_TAIL_CACHE


# CN 1.0.1044 verified initial LocalPlayer readiness deltas (adv_live_primary F#38 / F#41)
INITIAL_LP_READY_DELTAS_A = (
    (19, bytes.fromhex("10761e")),
    (27, bytes.fromhex("10021e")),
    (328, bytes.fromhex("20021e")),
)
INITIAL_LP_READY_DELTAS_B = (
    (19, bytes.fromhex("10001e")),
    (129, bytes.fromhex("ee01ae0c03b8f84c03d2f84c04001e")),
)
PERIODIC_LP_HEARTBEAT_DELTA_249 = bytes.fromhex("3eb212b41100081e")


# CN 1.0.1044 class registry (verified against prefabs/class/index.tfi, skins/index.tfi, equipment/index.tfi, 0..14)
CLASS_PROFILES: dict[int, dict[str, object]] = {
    0: {
        "key": "knight",
        "title": "骑士 (Knight)",
        "entitlement": "PLAYERCLASS_KNIGHT",
        "gsf": b"biped_medium.gsf",
        "skeleton": b"biped_medium.skeleton.gr2",
        "skin": "knight_lvl1",
        "weapon_bp": "equipment_weapon_1h_sword_001.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/knight/basic_melee",
            "abilities/knight/passive_target_debuff",
            "abilities/knight/smash",
            "abilities/knight/charge",
            "abilities/knight/shield_heal",
        ),
        "hp_max": 3200.0,
        "energy_max": 100.0,
    },
    1: {
        "key": "gunslinger",
        "title": "枪械师 (Gunslinger)",
        "entitlement": "PLAYERCLASS_GUNSLINGER",
        "gsf": b"gun_slinger.gsf",
        "skeleton": b"gun_slinger.skeleton.gr2",
        "skin": "gunslinger_lvl1",
        "weapon_bp": "equipment_weapon_pistol_001.blueprint",
        "dual_wield": True,
        "abilities": (
            "abilities/gunslinger/revamp/basic_shoot",
            "abilities/gunslinger/revamp/passive_instant_charge_shot",
            "abilities/gunslinger/revamp/charge_shot",
            "abilities/gunslinger/revamp/blast_jump",
            "abilities/gunslinger/revamp/always_charge",
        ),
        "hp_max": 2360.0,
        "energy_max": 100.0,
    },
    2: {
        "key": "faetrickster",
        "title": "妖精欺诈师 (Fae Trickster)",
        "entitlement": "PLAYERCLASS_TRICKSTER",
        "gsf": b"fae_trickster.gsf",
        "skeleton": b"fae_trickster.skeleton.gr2",
        "skin": "fae_trickster_lvl1",
        "weapon_bp": "equipment_weapon_staff_003[razkharn].blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/trickster/basic_attack",
            "abilities/trickster/passive_attack_swap",
            "abilities/trickster/blink",
            "abilities/trickster/glitterbomb",
            "abilities/trickster/summon_turrets",
        ),
        "hp_max": 2200.0,
        "energy_max": 120.0,
    },
    3: {
        "key": "dracolyte",
        "title": "火龙法师 (Dracolyte)",
        "entitlement": "PLAYERCLASS_DRACOLYTE",
        "gsf": b"dracolyte.gsf",
        "skeleton": b"dracolyte.skeleton.gr2",
        "skin": "dracolyte_lvl1",
        "weapon_bp": "equipment_weapon_staff_076.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/dracolyte/basic_attack",
            "abilities/dracolyte/passive_master_buff",
            "abilities/dracolyte/dragon_familiar",
            "abilities/dracolyte/idol_bomb",
            "abilities/dracolyte/dragonman",
        ),
        "hp_max": 2800.0,
        "energy_max": 100.0,
    },
    4: {
        "key": "neonninja",
        "title": "霓虹忍者 (Neon Ninja)",
        "entitlement": "PLAYERCLASS_NEONNINJA",
        "gsf": b"neon_ninja.gsf",
        "skeleton": b"neon_ninja.skeleton.gr2",
        "skin": "neon_ninja_lvl1",
        "weapon_bp": "equipment_weapon_1h_sword_neon_start.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/neonninja/basic_attack",
            "abilities/neonninja/mark_for_death",
            "abilities/neonninja/shuriken",
            "abilities/neonninja/stasis_blade",
            "abilities/neonninja/shadow_flip",
        ),
        "hp_max": 2250.0,
        "energy_max": 100.0,
    },
    5: {
        "key": "candybarbarian",
        "title": "糖果野蛮人 (Candy Barbarian)",
        "entitlement": "PLAYERCLASS_CANDYBARBARIAN",
        "gsf": b"candybarbarian.gsf",
        "skeleton": b"candybarbarian.skeleton.gr2",
        "skin": "candybarbarian_lvl1",
        "weapon_bp": "equipment_weapon_1h_axe_candy_start.blueprint",
        "dual_wield": True,
        "abilities": (
            "abilities/candybarbarian/basic_melee",
            "abilities/candybarbarian/passive_spawncandy",
            "abilities/candybarbarian/swirlwind",
            "abilities/candybarbarian/sugarcrash",
            "abilities/candybarbarian/eiscromcone",
        ),
        "hp_max": 3100.0,
        "energy_max": 100.0,
    },
    6: {
        "key": "icemage",
        "title": "寒冰贤者 (Ice Sage)",
        "entitlement": "PLAYERCLASS_ICESAGE",
        "gsf": b"ice_mage.gsf",
        "skeleton": b"ice_mage.skeleton.gr2",
        "skin": "ice_mage_lvl1",
        "weapon_bp": "equipment_weapon_staff_icemage.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/icemage/basic_attack",
            "abilities/icemage/passive_icewalking",
            "abilities/icemage/icicledrop",
            "abilities/icemage/iceward",
            "abilities/icemage/freezeblast",
        ),
        "hp_max": 2250.0,
        "energy_max": 120.0,
    },
    7: {
        "key": "shadowhunter",
        "title": "暗影猎手 (Shadow Hunter)",
        "entitlement": "PLAYERCLASS_SHADOWHUNTER",
        "gsf": b"shadow_hunter.gsf",
        "skeleton": b"shadow_hunter.skeleton.gr2",
        "skin": "shadow_hunter_lvl1",
        "weapon_bp": "equipment_weapon_bow_001[destral].blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/shadowhunter/revamp/basic_attack",
            "abilities/shadowhunter/revamp/passive_shadowwhispers",
            "abilities/shadowhunter/revamp/sun_snare",
            "abilities/shadowhunter/revamp/radiantarrow",
            "abilities/shadowhunter/revamp/arrowofthegoddess",
        ),
        "hp_max": 2200.0,
        "energy_max": 100.0,
    },
    8: {
        "key": "pirate",
        "title": "海盗船长 (Pirate Captain)",
        "entitlement": "PLAYERCLASS_PIRATE",
        "gsf": b"pirate.gsf",
        "skeleton": b"pirate.skeleton.gr2",
        "skin": "pirate_lord_lvl1",
        "weapon_bp": "equipment_weapon_pirate_starter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/piratelord/basic_melee",
            "abilities/piratelord/passive_spawndoubloon",
            "abilities/piratelord/parrot_familiar",
            "abilities/piratelord/pirate_dummy",
            "abilities/piratelord/man_o_war",
        ),
        "hp_max": 2500.0,
        "energy_max": 100.0,
    },
    9: {
        "key": "adventurer",
        "title": "冒险者 (Adventurer)",
        "entitlement": "PLAYERCLASS_BOOMERANGER",
        "gsf": b"adventurer.gsf",
        "skeleton": b"adventurer.skeleton.gr2",
        "skin": "adventurer_lvl1",
        "weapon_bp": "equipment_weapon_bow_001[destral].blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/adventurer/revamp/basic_attack",
            "abilities/adventurer/revamp/passive_dummy",
            "abilities/adventurer/revamp/boomerang",
            "abilities/adventurer/revamp/bomb",
            "abilities/adventurer/revamp/random_throw",
        ),
        "hp_max": 2700.0,
        "energy_max": 100.0,
    },
    10: {
        "key": "tombraiser",
        "title": "墓灵法师 (Tomb Raiser)",
        "entitlement": "PLAYERCLASS_TOMBRAISER",
        "gsf": b"tomb_raiser.gsf",
        "skeleton": b"tomb_raiser.skeleton.gr2",
        "skin": "tomb_raiser_lvl1",
        "weapon_bp": "equipment_weapon_staff_tombraiser.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/tombraiser/basic_attack",
            "abilities/tombraiser/passive_soulbuff",
            "abilities/tombraiser/throw_minion",
            "abilities/tombraiser/heal_minion",
            "abilities/tombraiser/ghost_form",
            "abilities/tombraiser/ultimate_minion",
        ),
        "hp_max": 2600.0,
        "energy_max": 100.0,
    },
    11: {
        "key": "lunarlancer",
        "title": "月影枪兵 (Lunar Lancer)",
        "entitlement": "PLAYERCLASS_LUNARLANCER",
        "gsf": b"lunar_lancer.gsf",
        "skeleton": b"lunar_lancer.skeleton.gr2",
        "skin": "lunarlancer_lvl1",
        "weapon_bp": "equipment_weapon_spear_starter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/lunarlancer/revamp/basic_melee",
            "abilities/lunarlancer/revamp/madness",
            "abilities/lunarlancer/revamp/spear_throw_grapple",
            "abilities/lunarlancer/revamp/lunar_leap",
            "abilities/lunarlancer/revamp/moon_blessing_delegate",
        ),
        "hp_max": 2750.0,
        "energy_max": 100.0,
    },
    12: {
        "key": "revenant",
        "title": "亡魂骑士 (Revenant)",
        "entitlement": "PLAYERCLASS_SPIRITTANK",
        "gsf": b"spirit_tank.gsf",
        "skeleton": b"spirit_tank.skeleton.gr2",
        "skin": "spirittank_lvl1",
        "weapon_bp": "equipment_weapon_1h_spear_spirittankstarter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/spirittank/basic_melee",
            "abilities/spirittank/passive_spiritcharge",
            "abilities/spirittank/active_smash",
            "abilities/spirittank/active_spears",
            "abilities/spirittank/ultimate_spirit_storm",
        ),
        "hp_max": 3500.0,
        "energy_max": 100.0,
    },
    13: {
        "key": "chloromancer",
        "title": "花妖术士 (Chloromancer)",
        "entitlement": "PLAYERCLASS_CHLOROMANCER",
        "gsf": b"chloromancer.gsf",
        "skeleton": b"chloromancer.skeleton.gr2",
        "skin": "chloromancer_lvl1",
        "weapon_bp": "equipment_weapon_staff_chloromancer_starter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/chloromancer/basic_attack",
            "abilities/chloromancer/passive",
            "abilities/chloromancer/seedling_lasher",
            "abilities/chloromancer/seedling",
            "abilities/chloromancer/spawn_random_seedlings",
        ),
        "hp_max": 2500.0,
        "energy_max": 110.0,
    },
    14: {
        "key": "dinotamer",
        "title": "驯龙猎手 (Dino Tamer)",
        "entitlement": "PLAYERCLASS_DINOTAMER",
        "gsf": b"dinotamer.gsf",
        "skeleton": b"dinotamer.skeleton.gr2",
        "skin": "dinotamer_lvl1",
        "weapon_bp": "equipment_weapon_pistol_dinotamer_starter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/dinotamer/basic_attack",
            "abilities/dinotamer/passive_spawnmeatenergy",
            "abilities/dinotamer/clever_snare",
            "abilities/dinotamer/meat_summon",
            "abilities/dinotamer/dinomount",
        ),
        "hp_max": 2450.0,
        "energy_max": 100.0,
    },
    # ---- 461 国际服独有的两个职业（1044 国服没有，本地曾缺失 → 静默回退成枪手，
    #      切过去必然骨架/部件对不上）。15 的资源 461 客户端全带；17 在本地
    #      blueprints/index.tfi 里**一个 mesh 都没有**，只能发骨架，外观是空的。
    15: {
        "key": "crimefighter",
        "title": "义警 (Crimefighter)",
        "entitlement": "PLAYERCLASS_CRIMEFIGHTER",
        "gsf": b"crimefighter.gsf",
        "skeleton": b"crimefighter.skeleton.gr2",
        "skin": "crimefighter_lvl1",
        "weapon_bp": "equipment_weapon_fist_crimefighter_moonsilver.blueprint",
        "dual_wield": True,
        "abilities": (
            "abilities/crimefighter/basic_attack",
            "abilities/crimefighter/passive",
            "abilities/crimefighter/energy_blast",
            "abilities/crimefighter/super_buff",
            "abilities/crimefighter/transform",
        ),
        "hp_max": 2600.0,
        "energy_max": 100.0,
    },
    16: {
        "key": "bard",
        "title": "吟游诗人 (Bard)",
        "entitlement": "PLAYERCLASS_BARD",
        "gsf": b"bard.gsf",
        "skeleton": b"bard.skeleton.gr2",
        "skin": "bard_lvl1",
        "weapon_bp": "equipment_weapon_fist_bard_starter.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/bard/basic_attack",
            "abilities/bard/passive",
            "abilities/bard/nimble_dance",
            "abilities/bard/epic_riff",
            "abilities/bard/ultimate_song",
        ),
        "hp_max": 2600.0,
        "energy_max": 100.0,
    },
    17: {
        "key": "solarion",
        "title": "曜阳 (Solarion)",
        "entitlement": "PLAYERCLASS_SOLARION",
        "gsf": b"solarion.gsf",
        "skeleton": b"solarion.skeleton.gr2",
        "skin": "solarion_lvl1",
        "weapon_bp": "equipment_weapon_bow_solarion_lvl1.blueprint",
        "dual_wield": False,
        "abilities": (
            "abilities/solarion/basic_attack",
            "abilities/solarion/passive",
            "abilities/solarion/solar_flare",
            "abilities/solarion/guiding_light",
            "abilities/solarion/prismatic_burst",
        ),
        "hp_max": 2600.0,
        "energy_max": 100.0,
    },
}

_PACK_TO_ENTITLEMENTS: dict[str, tuple[str, ...]] = {
    "TROVE_CHLOROMANCER_PACK": ("PLAYERCLASS_CHLOROMANCER",),
    "TROVE_DINOTAMER_PACK": ("PLAYERCLASS_DINOTAMER",),
    "TROVE_LUNARLANCER_PACK": ("PLAYERCLASS_LUNARLANCER",),
    "TROVE_PIRATE_PACK": ("PLAYERCLASS_PIRATE",),
    "TROVE_SPIRITTANK_PACK": ("PLAYERCLASS_SPIRITTANK",),
    "TROVE_TOMB_RAISER_PACK": ("PLAYERCLASS_TOMBRAISER",),
    "TROVE_ADVENTURE_PACK": ("PLAYERCLASS_BOOMERANGER",),
    "TROVE_BATTLE_PACK": ("PLAYERCLASS_TRICKSTER",),
}


def expand_product_entitlements(product_id: str) -> list[str]:
    """Expand a Store product ID (including TROVE_*_PACK) to its class/store entitlements."""
    pid = str(product_id or "").strip()
    if not pid:
        return []
    out = [pid]
    for extra in _PACK_TO_ENTITLEMENTS.get(pid, ()):
        if extra not in out:
            out.append(extra)
    return out


_CID83_ENTITLEMENT_BASE_K = 68448580690
_CID83_ENTITLEMENT_U1 = 6181969442
_CID83_ENTITLEMENT_U2 = 772746180
_CID83_ENTITLEMENT_TAIL_SFX = bytes.fromhex(
    "10021e08ae0406ffffffffffffff7f1e5000ae060600000000000000001e1e"
)
_CID83_SUFFIX_MARKER = b"\x08\x1e\x90\x01"
_EXTRA_CLASS_ENTITLEMENTS: dict[str, int] = {
    "PLAYERCLASS_CRIMEFIGHTER": 15,
    "PLAYERCLASS_BARD": 16,
    "PLAYERCLASS_SOLARION": 17,
}


def encode_cid83_entitlement_entry(k_val: int, name: str) -> bytes:
    """Encode one CID=83 field 8 entitlement record matching Trove.exe StoreComponent::SerializeFields."""
    nb = name.encode("ascii")
    return (
        pc.uleb_enc(int(k_val))
        + b"\x08"
        + pc.uleb_enc(len(nb))
        + nb
        + b"\xce\x03\xae\x01\x00"
        + pc.uleb_enc(_CID83_ENTITLEMENT_U1)
        + b"\x00"
        + pc.uleb_enc(_CID83_ENTITLEMENT_U2)
        + _CID83_ENTITLEMENT_TAIL_SFX
    )


def build_store_currency_comp83_delta(cubits: int, credits: int) -> bytes:
    """Minimal 8-byte CID=83 currency-only delta for ComponentDelta (matches real 461 D83 `10 <cubits> 20 <credits> 1e`)."""
    return (
        b"\x10" + pc.uleb_enc(pc.zz_enc(max(0, int(cubits))))
        + b"\x20" + pc.uleb_enc(pc.zz_enc(max(0, int(credits))))
        + b"\x1e"
    )


def build_store_currency_comp83(
    cubits: int,
    credits: int,
    preserve_entitlements: bool = True,
    unlocked_products: list[str] | tuple[str, ...] | None = None,
) -> bytes:
    """Encode full CID=83 with updated Cubits (fid=2) and Credits (fid=4).

    Never overwrites CID=83 with a 7-byte partial delta when the full
    local_player.json CID=83 tail is available, preserving 'USD' and all
    unlocked PLAYERCLASS_*/MOUNT_* entitlements.
    """
    head = (
        b"\x10" + pc.uleb_enc(pc.zz_enc(max(0, int(cubits))))
        + b"\x20" + pc.uleb_enc(pc.zz_enc(max(0, int(credits))))
    )
    if preserve_entitlements:
        tail = _get_base_comp83_tail()
        if len(tail) > 1:
            all_class_ents = [prof["entitlement"] for prof in CLASS_PROFILES.values() if prof.get("entitlement")]
            eff_unlocked = list(unlocked_products or ())
            for ce in all_class_ents:
                if ce not in eff_unlocked:
                    eff_unlocked.append(ce)
            if os.environ.get("TROVE_UNLOCK_ALL", "1") == "1":
                for slot_ent in (
                    "TROVE_PERSONAL_INVENTORY_2",
                    "TROVE_PERSONAL_INVENTORY_3",
                    "TROVE_PERSONAL_INVENTORY_4",
                    "TROVE_PERSONAL_INVENTORY_6",
                ):
                    if slot_ent not in eff_unlocked:
                        eff_unlocked.append(slot_ent)
            if eff_unlocked:
                suf_idx = tail.find(_CID83_SUFFIX_MARKER)
                if suf_idx > 0:
                    existing_region = tail[:suf_idx]
                    extra_chunks: list[bytes] = []
                    seen_extra: set[str] = set()
                    for raw_prod in eff_unlocked:
                        for p in expand_product_entitlements(str(raw_prod).strip()):
                            if not p or p in seen_extra:
                                continue
                            try:
                                nb = p.encode("ascii")
                            except UnicodeEncodeError:
                                continue
                            marker = b"\x08" + pc.uleb_enc(len(nb)) + nb + b"\xce\x03"
                            if marker in existing_region:
                                continue
                            seen_extra.add(p)
                            k_val = _CID83_ENTITLEMENT_BASE_K + 16 * (len(extra_chunks) + 1)
                            extra_chunks.append(encode_cid83_entitlement_entry(k_val, p))
                    if extra_chunks:
                        new_count = 26 + len(extra_chunks)
                        new_tail_prefix = tail[:8] + b"\xae" + pc.uleb_enc(new_count) + tail[10:suf_idx]
                        return head + new_tail_prefix + b"".join(extra_chunks) + tail[suf_idx:]
            return head + tail
    return head + b"\x1e"


def build_comp81_mounted(mounted: bool, slot: int | None = None) -> bytes:
    """Encode CID=81 mount/wings state delta matching captures (`10 18 20 00 1e`, `10 1a 20 04 1e`, `20 01 1e`)."""
    if not mounted:
        return b"\x20\x01\x1e"
    elif slot == 13:
        state_b = b"\x20\x04\x1e"
    elif slot == 14:
        state_b = b"\x20\x06\x1e"
    else:
        state_b = b"\x20\x00\x1e"
    if slot is not None:
        return b"\x10" + pc.uleb_enc(pc.zz_enc(max(0, int(slot)))) + state_b
    return state_b


def build_comp66_hide_slot_delta(slot_idx: int, hidden: bool) -> bytes:
    """Encode 8-byte CID=66 slot hide-state delta matching captures (`be 02 d0 06 <slot_tag> <02|00> 08 1e`)."""
    return (
        b"\xbe\x02\xd0\x06"
        + pc.uleb_enc((max(0, int(slot_idx)) << 4) | 4)
        + (b"\x02" if hidden else b"\x00")
        + b"\x08\x1e"
    )


def _comp137_entry(tag_byte: int, key_bytes: bytes) -> bytes:
    """Encode one active entry in CID=137 (`ae <count>` map)."""
    return (
        bytes([tag_byte])
        + pc.uleb_enc(len(key_bytes)) + key_bytes
        + b"\x08" + pc.uleb_enc(len(key_bytes)) + key_bytes
        + b"\x26\x00\x00\x00\x00\x00\x00\xe0\x3f"
        + b"\x56" + struct.pack("<d", 0.25)
        + b"\x60\x00\x70\x02\x1e"
    )


def build_comp137_mount(mount_prefab: str = "collections/mount/dragon_friend_03", active: bool = True) -> bytes:
    """CID=137 mount appearance matching adv2 / hub retail frames."""
    bname = str(mount_prefab or "").strip().encode("utf-8", "ignore")
    if not bname:
        return b"\xfe\x02\x2e\x00\x00\x04\x00\x1e"
    if not active:
        return (
            b"\xfe\x02\x2e\x03"
            + pc.uleb_enc(len(bname)) + bname
            + b"\x04\x00\x1e"
        )
    return (
        b"\xfe\x02\xae\x01"
        + _comp137_entry(0x01, bname)
        + b"\x04\x00\x1e"
    )


def build_comp10_active_class(class_id: int) -> bytes:
    """Minimal CID=10 delta that changes the active class: ``20 <zigzag class> 1e``.

    ⚠️ 2026-11-17 修正（有抓包铁证）：这个形态就是**真机切职帧里的原样**。
    461 抓包 `adventure2_live_primary.raw` 的 15 个切职帧中，CID=10 一律是 3 字节
    ``20 <zz(class)> 1e``（class12 → ``20 18 1e``，class9 → ``20 12 1e``）。

    旧实现返回 ``08 20 <zz> 30 00 1e``（6B），中间那个 ``00`` 是**非法 tag**
    （字段号 0 + wire type 0），客户端解析该组件即失败 → **整帧 ComponentDelta
    被丢弃**，所以「切了没反应」「图标恒枪手」长期无解。此前的
    "``20 <zz> 1e`` 指向不存在的字段" 结论是错的，已撤销。
    """
    return b"\x20" + pc.uleb_enc(pc.zz_enc(max(0, int(class_id)))) + b"\x1e"


def _patch_cid10_slot_array(slice_bytes: bytes, hdr_len: int, target_slots: set[int], min_val: int = 2) -> bytes:
    """Ensure every matching class slot in a CID=10 packed slot table has encoded value >= min_val."""
    if len(slice_bytes) <= hdr_len or slice_bytes[-1:] != b"\x08" or not target_slots:
        return slice_bytes
    out = bytearray(slice_bytes[:hdr_len])
    pos = hdr_len
    end = len(slice_bytes) - 1
    try:
        while pos < end:
            tag, pos = pc.uleb_dec(slice_bytes, pos)
            val, pos = pc.uleb_dec(slice_bytes, pos)
            if (tag & 0x0F) == 4 and (tag >> 4) in target_slots and val < min_val:
                val = min_val
            out += pc.uleb_enc(tag)
            out += pc.uleb_enc(val)
        if pos != end:
            return slice_bytes
        out.append(0x08)
        return bytes(out)
    except Exception:
        return slice_bytes


def _set_cid10_slot_array(slice_bytes: bytes, hdr_len: int, exact_vals: dict[int, int], *, default_val: int = 0) -> bytes:
    """Write exact zigzag-encoded values per class slot (0..17) inside a CID=10 packed slot table."""
    if len(slice_bytes) <= hdr_len or slice_bytes[-1:] != b"\x08":
        return slice_bytes
    out = bytearray(slice_bytes[:hdr_len])
    pos = hdr_len
    end = len(slice_bytes) - 1
    try:
        while pos < end:
            tag, pos = pc.uleb_dec(slice_bytes, pos)
            val, pos = pc.uleb_dec(slice_bytes, pos)
            if (tag & 0x0F) == 4:
                slot = tag >> 4
                raw_v = int(exact_vals.get(slot, default_val))
                val = pc.zz_enc(max(0, raw_v))
            out += pc.uleb_enc(tag)
            out += pc.uleb_enc(val)
        if pos != end:
            return slice_bytes
        out.append(0x08)
        return bytes(out)
    except Exception:
        return slice_bytes


def _find_cid10_array_end(buf: bytes | bytearray, start_pos: int, hdr_len: int, limit_pos: int) -> int:
    """Locate byte index right after the terminating 0x08 of a CID=10 slot array starting at start_pos."""
    pos = start_pos + hdr_len
    if start_pos < 0 or limit_pos <= pos:
        return -1
    try:
        while pos < limit_pos:
            if buf[pos] == 0x08:
                return pos + 1
            _, pos = pc.uleb_dec(buf, pos)
            _, pos = pc.uleb_dec(buf, pos)
    except Exception:
        return -1
    return -1


def patch_lp_cid10_unlocked(
    raw10: bytes,
    class_id: int = 1,
    unlocked_products: list[str] | tuple[str, ...] | None = None,
    *,
    class_levels: dict | None = None,
    class_xp: dict | None = None,
) -> bytes:
    """Patch CID=10 per-class levels, per-class XP, all 18 class unlocks (`be 04`), and `active_class_id`."""
    ent_to_id = {prof["entitlement"]: cid for cid, prof in CLASS_PROFILES.items()}
    ent_to_id.update(_EXTRA_CLASS_ENTITLEMENTS)
    unlocked_slots: set[int] = set(range(18))
    for raw_prod in unlocked_products or ():
        for prod in expand_product_entitlements(str(raw_prod).strip()):
            cid_match = ent_to_id.get(prod)
            if cid_match is not None:
                unlocked_slots.add(cid_match)

    buf = bytearray(raw10)
    xp_hdr = buf.find(b"\xbe\x01")
    if xp_hdr > 4:
        lvl_slice = bytes(buf[:xp_hdr])
        if class_levels is not None:
            lv_vals = {
                i: max(1, min(30, int(class_levels.get(str(i), class_levels.get(i, 1)))))
                for i in range(18)
            }
            patched_lvl = _set_cid10_slot_array(lvl_slice, 4, lv_vals, default_val=1)
        else:
            patched_lvl = _patch_cid10_slot_array(lvl_slice, 4, unlocked_slots, min_val=60)
        if len(patched_lvl) == len(lvl_slice):
            buf[:xp_hdr] = patched_lvl
        else:
            buf = bytearray(patched_lvl + bytes(buf[xp_hdr:]))

    xp_hdr = buf.find(b"\xbe\x01")
    be04_pos = buf.find(b"\xbe\x04\xf0\x01\x00")
    if be04_pos < 0:
        be04_pos = buf.find(b"\xbe\x04\xa0\x02\x00")
    if class_xp is not None and xp_hdr >= 0 and be04_pos > xp_hdr + 5:
        xp_arr_end = _find_cid10_array_end(buf, xp_hdr, 5, be04_pos)
        if xp_arr_end > xp_hdr + 5:
            xp_vals = {
                i: max(0, int(class_xp.get(str(i), class_xp.get(i, 0))))
                for i in range(18)
            }
            xp_slice = bytes(buf[xp_hdr:xp_arr_end])
            patched_xp = _set_cid10_slot_array(xp_slice, 5, xp_vals, default_val=0)
            if len(patched_xp) == len(xp_slice):
                buf[xp_hdr:xp_arr_end] = patched_xp
            else:
                buf = bytearray(bytes(buf[:xp_hdr]) + patched_xp + bytes(buf[xp_arr_end:]))

    be04_pos = buf.find(b"\xbe\x04\xf0\x01\x00")
    if be04_pos < 0:
        be04_pos = buf.find(b"\xbe\x04\xa0\x02\x00")
    if be04_pos >= 0:
        be05 = buf.find(b"\xbe\x05", be04_pos)
        if be05 > be04_pos + 5:
            be04_slice = bytes(buf[be04_pos:be05])
            patched_be04 = _patch_cid10_slot_array(be04_slice, 5, unlocked_slots, min_val=2)
            buf = bytearray(bytes(buf[:be04_pos]) + patched_be04 + bytes(buf[be05:]))

    # Keep the full native 18-slot body (932B).  Only the level/unlock values and
    # active_class_id are patched in place; trimming the vector tables here used
    # to shrink CID=10 to 249B and crash the client on class switch.
    return _patch_cid10_active_class(bytes(buf), class_id)


def _patch_cid10_active_class(data: bytes, class_id: int) -> bytes:
    """Write the active class id (`20 <zigzag> 30 00`) into a CID=10 body.

    The shipped template only ever carries the gunslinger value (`20 02 30 00`), so the
    previous hard-coded byte pattern did work for fresh saves — but it silently did
    nothing the moment the template or a saved profile held any other class, leaving
    `active_class_id` unwritten (class selection then snaps back / refuses to apply).
    Locate the field structurally instead of matching one fixed value.
    """
    zz = pc.uleb_enc(pc.zz_enc(max(0, int(class_id))))
    pos = 0
    while True:
        k = data.find(b"\x30\x00", pos)
        if k < 0:
            return data
        if k - 2 >= 0 and data[k - 2] == 0x20:          # 1-byte zigzag
            return data[:k - 2] + b"\x20" + zz + b"\x30\x00" + data[k + 2:]
        if k - 3 >= 0 and data[k - 3] == 0x20 and data[k - 2] & 0x80:  # 2-byte zigzag
            return data[:k - 3] + b"\x20" + zz + b"\x30\x00" + data[k + 2:]
        pos = k + 2


_CLASS_APPEARANCES_CACHE: dict[int, dict] | None = None
_BAG_BASE_SLOTS_CACHE: dict[tuple[bool, int], tuple[int, dict[str, tuple[int, int]], list[int]]] = {}
_COLLECTION_BASE_CACHE: tuple[dict[str, int], set[str]] | None = None


def _det_uid3(key: str) -> bytes:
    """Deterministic valid 3-byte ULEB128 UID (bit7 set on first 2 bytes) matching LP item headers."""
    h = zlib.crc32(key.encode("utf-8"))
    return bytes([(h & 0x7F) | 0x80, ((h >> 7) & 0x7F) | 0x80, 0x4C])


def load_class_appearances() -> dict[int, dict]:
    """Load CN 1.0.1044 verified class skin parts & starter weapons from synth_templates."""
    global _CLASS_APPEARANCES_CACHE
    if _CLASS_APPEARANCES_CACHE is not None:
        return _CLASS_APPEARANCES_CACHE
    out: dict[int, dict] = {}
    p = os.path.join(TEMPLATES_DIR, "class_appearances_cn1044.json")
    if os.path.isfile(p):
        try:
            raw = json.load(open(p, "r", encoding="utf-8"))
            for k, v in raw.items():
                out[int(k)] = v
        except Exception:
            out = {}
    _CLASS_APPEARANCES_CACHE = out
    return out


_BP_INDEX_LOW: bytes | None = None


def _blueprint_index_low() -> bytes:
    """461 客户端 blueprints/ 下全部 2077 个 index.tfi 的小写全文（用于校验资源是否存在）。"""
    global _BP_INDEX_LOW
    if _BP_INDEX_LOW is not None:
        return _BP_INDEX_LOW
    bp_dir = os.path.join(_CLIENT461_DIR, "blueprints")
    try:
        parts = []
        for root, _dirs, files in os.walk(bp_dir):
            if "index.tfi" in files:
                parts.append(open(os.path.join(root, "index.tfi"), "rb").read().lower())
        _BP_INDEX_LOW = b"\n".join(parts)
    except Exception:
        _BP_INDEX_LOW = b""
    return _BP_INDEX_LOW


def _encode_attachment_body(
    mesh_or_bp: str, ap: str, vfx: str = "", offset: float | None = None,
    part_flag: int = 0,
) -> bytes:
    """FULL-format CID=40 单槽 body（含 15B 尾串 + 双 1e 结束，用于 LocalPlayer 出生包与 1044 模式）。"""
    mb = mesh_or_bp.encode("ascii", "ignore")
    ab = ap.encode("ascii", "ignore")
    vb = vfx.encode("ascii", "ignore")
    scale = 1.0 if offset is None else float(offset)
    return (
        b"\x08" + pc.uleb_enc(len(mb)) + mb
        + b"\x18" + pc.uleb_enc(len(ab)) + ab
        + b"\x28" + pc.uleb_enc(len(vb)) + vb
        + b"\x34" + struct.pack("<f", scale)
        + b"\x40" + pc.uleb_enc(int(part_flag))
        + b"\x50\x02\xae\x06\x00\x04\x10\x04\x20\x06\x1e\x1e"
    )


# ---- CID=40 帧格式：1044 国服 vs 461 国际服 -------------------------------
# 1044: 08 <skel> | ce 01 ae <cnt> 00 | <key> <body…1e 1e> … | 08 34 ab aa aa 3d 40 00 1e
# 461 : 08 <skel> | ce 01 ae <cnt>    | <key> <body…1e>       … | 08 1e
# 461 比 1044 少了 count 后的 00、单槽双 1e 变单 1e、且**没有**尾部 float 段
# (08 34 ab aa aa 3d 40 00 1e)。1044 格式发到 461 上会被整帧丢弃，客户端于是
# 保留初始冒险者外观 —— 这就是「头部是白色方块 + 两只眼睛」的直接原因
# （2026-11-17 15:26 实测：7 个职业里 6 个白块头，只有靠 costume 的那个正常）。
# 461 的 slot key 是客户端做 diff 用的唯一 id（抓包 class12=16..43、class1=37..56），
# 与 attach point 无固定对应，这里统一从 16 起递增，避开抓包里的旧 key 段。
COMP40_INTL_SLOT_BASE = 16
_COMP40_INTL_TAIL = b"\x08\x1e"

# 进程级 CID=40 槽 key 分配器。真机每次切职都分配一段全新 key，并把上一次的
# key 全部写成墓碑（tag 低 4 位 = 6）删掉；不这么做旧职业的部件会留在身上。
_C40_INTL_TRACKER: dict = {"keys": [], "next_key": COMP40_INTL_SLOT_BASE}

# 因本地客户端缺资源而被跳过的部件（诊断用，见 _comp40_intl_entries）
_MISSING_MESH_SEEN: set[str] = set()

# ⚠️ AP 名**不能**按版本统一改写：attach point 名字是烘在**皮肤资产自己**的骨架里的，
# 同一份 461 客户端里两种写法同时存在（2026-11-17 用 7 个真机切职抓包逐槽核对）：
#   枪手 C_P_gun_slinger_heart_*      → AP_l_hand / AP_r_hand / AP_l_foot / AP_r_foot
#                                        AP_belt / AP_cape_01 / AP_r_shoulder1(左肩!)
#   冰法 C_P_ice_mage_mermaid_*       → AP_L_hand / AP_L_shoulder / AP_hips / AP_cape_L_01
#   暗猎 C_P_shadow_hunter_starfire_* → AP_L_hand / AP_L_leg / AP_L_cape_01
#   灵坦 C_P_spirit_tank_geode_*      → AP_hand_L / AP_shin_L / AP_shoulder_L
# 本地 class_appearances 里的 AP 名本来就是按其皮肤资产写的（与抓包同名皮肤完全一致），
# 任何"归一化"都会把 1044 写法的皮肤（枪手/骑士等）改坏 → 部件挂不上、整块消失。
_AP_461_SIDE_FRONT: set[str] = set()
_AP_1044_TO_461: dict[str, str] = {}


def ap_intl461(ap: str) -> str:
    """原样返回（保留函数名以兼容调用方）。

    历史上这里做过 `AP_l_foot → AP_foot_L` 之类的改写，**是错的**：AP 名属于
    皮肤资产而非协议版本，见上方注释。
    """
    return str(ap or "").strip()


def comp40_is_intl() -> bool:
    """True = 按 461 国际服帧格式生成 CID=40（本独立国服库默认 1044）。"""
    return os.environ.get("TROVE_COMP40_FORMAT", "1044") != "1044"


def _encode_attachment_body_intl(
    mesh_or_bp: str, ap: str, vfx: str = "", offset: float | None = None,
    part_flag: int = 0,
) -> bytes:
    """461 国际服 CID=40 单槽 body：`[08 mesh] [18 ap] [28 vfx] [34 float] [40 flag] 1e`。

    真机样本（7 个职业、241 个槽位逐字节核对）的实际写法：
      * 有网格：`08 <mesh> 18 <ap>`（帽子再带 `34 <float>`）
      * 纯特效槽（武器 VFX）：**没有 08**，只有 `18 VFX_weapon_r [28 <pkfx>]`
      * 空槽根本不是 body —— 槽表里只写一个 `(key<<4)|6` 的 tag，不跟任何字节
    ⚠ 末尾的 `34 <float32>` 是 461 新增的**挂点偏移**，抓包里帽子/面部才有
    （普通头盔 0.5，crafted 帽子 0.588）。漏掉时帽子会浮在头顶上方。
    """
    mb = mesh_or_bp.encode("ascii", "ignore")
    ab = ap.encode("ascii", "ignore")
    vb = vfx.encode("ascii", "ignore")
    out = b""
    if mb:
        out += b"\x08" + pc.uleb_enc(len(mb)) + mb
    if ab:
        out += b"\x18" + pc.uleb_enc(len(ab)) + ab
    if vb:
        out += b"\x28" + pc.uleb_enc(len(vb)) + vb
    if offset is not None:
        out += b"\x34" + struct.pack("<f", float(offset))
    if int(part_flag) != 0:
        out += b"\x40" + pc.uleb_enc(int(part_flag))
    return out + b"\x1e"


def _comp40_intl_meta(raw: bytes) -> tuple[int, list[int]] | None:
    """返回 (body 条目数, 墓碑 key 列表)；用于校验真机格式。"""
    try:
        ln, pos = pc.uleb_dec(raw, 1)
        pos += ln
        if raw[pos:pos + 3] != b"\xce\x01\xae":
            return None
        pos += 3
        cnt, pos = pc.uleb_dec(raw, pos)
        nulls: list[int] = []
        while raw[pos:] != _COMP40_INTL_TAIL:
            tag, pos = pc.uleb_dec(raw, pos)
            key, low = tag >> 4, tag & 0xF
            if low == 6:
                nulls.append(key)
                continue
            while raw[pos] != 0x1E:
                b = raw[pos]
                if b in (0x08, 0x18, 0x28, 0x78, 0xAE):
                    pos += 1
                    l, pos = pc.uleb_dec(raw, pos)
                    pos += l
                elif b == 0x40:
                    pos += 1
                    _v, pos = pc.uleb_dec(raw, pos)
                elif b == 0x34:
                    pos += 5
                else:
                    return None
            pos += 1
        return cnt, nulls
    except Exception:
        return None


def _split_comp40_intl(raw: bytes) -> tuple[bytes, dict, bytes] | None:
    """Parse a 461-framed CID=40 back into (skeleton, {key: body}, tail).

    真机布局（7 个职业逐字节核对）：
        `08 <skel> ce 01 ae <n>` + 若干 `(key<<4)|6` 墓碑（**无 body**）
        + n 个 `(key<<4)|2` + body + `08 1e`
    其中 count 只统计**有 body 的条目**，墓碑是额外的。

    ⚠ 不能用 `find(0x1e)` 找槽尾：槽内字段的长度前缀本身就是 uleb，当某个 mesh /
    ap / vfx 名字正好 30 字节时前缀就是 `0x1e`，会被误判成结束标记。必须按字段走。
    """
    if not raw or raw[0] != 0x08:
        return None
    try:
        ln, pos = pc.uleb_dec(raw, 1)
        skel = raw[pos:pos + ln]
        pos += ln
        if raw[pos:pos + 3] != b"\xce\x01\xae":
            return None
        pos += 3
        _cnt, pos = pc.uleb_dec(raw, pos)
        slots: dict = {}
        while True:
            if raw[pos:] == _COMP40_INTL_TAIL:
                break
            if pos >= len(raw):
                return None
            tag, pos = pc.uleb_dec(raw, pos)
            key, low = tag >> 4, tag & 0xF
            if low == 6:                     # 墓碑：删除该 key
                slots.pop(key, None)
                continue
            if low != 2:
                return None
            start = pos
            while pos < len(raw) and raw[pos] != 0x1E:
                b = raw[pos]
                if b in (0x08, 0x18, 0x28, 0x78):
                    pos += 1
                    l, pos = pc.uleb_dec(raw, pos)
                    pos += l
                elif b == 0x40:
                    pos += 1
                    _v, pos = pc.uleb_dec(raw, pos)
                elif b == 0x34:
                    pos += 5
                elif b == 0xAE:               # 嵌套子消息（蓝图的子附件表）
                    pos += 1
                    l, pos = pc.uleb_dec(raw, pos)
                    pos += l
                else:
                    return None
            if pos >= len(raw):
                return None
            slots[key] = raw[start:pos + 1]
            pos += 1
        return skel, slots, raw[pos:]
    except Exception:
        return None


_COMP188_TAIL = b"\x48\x00\x54\xab\xaa\xaa\x3d\x60\x01\x74\x00\x00\x80\x3f\x80\x01\x00\x1e"
# 16:39 真机进世界成功时使用的 29B 空 CID=188（带 HeadScale=0.5f struct）。
# 9.16 曾尝试改回 9.13 的 7B，但同批改动里有 202 职业路径导致启动崩溃，无法
# 分离验证 7B 是否安全；先保留 29B 这个已被真机验证过「能进世界」的版本止血。
_EMPTY_COMP188 = b"\xbe\x01\xae\x00\x00\x08" + b"\x24\x00\x00\x00\x3f" + _COMP188_TAIL


def empty_comp188() -> bytes:
    """Empty CID=188 costume-attachment map (29B, byte-identical to the 16:39 build)."""
    return _EMPTY_COMP188


BIOME_WORLD_CONFIG_SPECS: dict[str, tuple[str, str]] = {
    "highlands": ("forest", "rain"),
    "dragonfire": ("dragon", "embers"),
    "candoria": ("candy", "pollen"),
    "neoncity": ("neon", "matrix_rain"),
    "faeforest": ("fae", "pollen"),
    "cursedvale": ("undead", "default"),
    "desert": ("desert", "sandstorm"),
    "spires": ("spires", "default"),
    "geode": ("geode_vug", "geode_cave_b"),
    "club": ("peaceful", "pollen"),
    "shadow": ("shadow", "realitytearing"),
    "tundra": ("frost", "snow"),
    "jurassic": ("dinosaur", "pollen"),
    "treasure_isles": ("isletreasure", "pollen"),
    "drowned": ("isletreasure", "pollen"),
    "lava_sea": ("shadow", "realitytearing"),
    "sky_void": ("spires", "pollen"),
}

OFFICIAL_BIOME_WCFG_SPECS: dict[str, dict[str, str]] = {
    "highlands":      {"f0": "$Objective_MedievalHighlands", "f1": "biome/highlands02",                         "f5": "Set_State_mus_biome_01",           "f6": "prefabs/zonelighting/forest",       "f11": "ff12ad49", "f15": "prefabs/zonefx/rain"},
    "dragonfire":     {"f0": "$Objective_DragonfirePeaks",   "f1": "biome/dragon01",                            "f5": "Set_State_mus_biome_06",           "f6": "prefabs/zonelighting/dragon",       "f11": "00102553", "f15": "prefabs/zonefx/embers"},
    "candoria":       {"f0": "$Objective_Candoria",          "f1": "biome/candy01",                             "f5": "Set_State_mus_biome_08",           "f6": "prefabs/zonelighting/candy",        "f11": "00c3a7ef", "f15": ""},
    "neoncity":       {"f0": "$Objective_NeonCity",          "f1": "biome/neoncity01",                          "f5": "Set_State_mus_biome_07",           "f6": "prefabs/zonelighting/neon",         "f11": "ff373330", "f15": "prefabs/zonefx/matrix_rain"},
    "faeforest":      {"f0": "$Objective_FaeForest",         "f1": "biome/faewilds01",                          "f5": "Set_State_mus_biome_04",           "f6": "prefabs/zonelighting/fae",          "f11": "ff25330c", "f15": ""},
    "cursedvale":     {"f0": "$Objective_CursedVale",        "f1": "biome/highlands_undead",                    "f5": "Set_State_mus_biome_05",           "f6": "prefabs/zonelighting/undead",       "f11": "ff74483f", "f15": ""},
    "desert":         {"f0": "$Objective_DesertFrontier",    "f1": "biome/frontier01",                          "f5": "Set_State_mus_biome_02",           "f6": "prefabs/zonelighting/desert",       "f11": "ff244aff", "f15": ""},
    "spires":         {"f0": "$Objective_ForbiddenSpires",   "f1": "biome/spires01",                            "f5": "Set_State_mus_biome_11",           "f6": "prefabs/zonelighting/spires",       "f11": "002fb8ef", "f15": "prefabs/zonefx/pollen"},
    "geode":          {"f0": "$Geode_Surface",               "f1": "biome/geode_vug_startzone",                 "f5": "Set_State_mus_geode_HUB",          "f6": "prefabs/zonelighting/geode_vug",    "f11": "ff7273ef", "f15": ""},
    "club":           {"f0": "$Objective_PeacefulHills",     "f1": "biome/peacefulhills_falltrees_caves",       "f5": "Set_State_mus_biome_01",           "f6": "prefabs/zonelighting/peaceful",     "f11": "ff006147", "f15": ""},
    "shadow":         {"f0": "$Objective_ForbiddenShadows",  "f1": "biome/adventure2/shadow/shadow_01",         "f5": "Set_State_mus_dungeon_shadow_arena","f6": "prefabs/zonelighting/shadow",      "f11": "ff550f32", "f15": "prefabs/zonefx/realitytearing"},
    "tundra":         {"f0": "$Objective_Permafrost",        "f1": "biome/tundra02",                            "f5": "Set_State_mus_biome_03",           "f6": "prefabs/zonelighting/frost",        "f11": "fff0e8da", "f15": "prefabs/zonefx/snow"},
    "jurassic":       {"f0": "$Objective_PrimalPreserve",    "f1": "biome/dinosaur_forest_01",                  "f5": "Set_State_mus_biome_10",           "f6": "prefabs/zonelighting/dinosaur",     "f11": "ff347421", "f15": "prefabs/zonefx/rain"},
    "treasure_isles": {"f0": "$Objective_TheLostIsles",      "f1": "biome/pirate01",                            "f5": "Set_State_mus_biome_00",           "f6": "prefabs/zonelighting/isletreasure", "f11": "00bfb745", "f15": ""},
    "drowned":        {"f0": "$Objective_TheLostIsles",      "f1": "biome/pirate01",                            "f5": "Set_State_mus_biome_00",           "f6": "prefabs/zonelighting/isletreasure", "f11": "00bfb745", "f15": ""},
    "lava_sea":       {"f0": "$Objective_StygianSea",        "f1": "biome/adventure2/flood/flood_ocean_lava_01", "f5": "Set_State_mus_biome_06",           "f6": "prefabs/zonelighting/shadow",       "f11": "ff194d90", "f15": "prefabs/zonefx/realitytearing"},
    "sky_void":       {"f0": "$Objective_ForbiddenSpires",   "f1": "biome/spires01",                            "f5": "Set_State_mus_biome_09",           "f6": "prefabs/zonelighting/spires",       "f11": "002fb8ef", "f15": "prefabs/zonefx/pollen"},
    "endoftheworld":  {"f0": "$Objective_SeaofRegret",       "f1": "biome/endoftheworld",                       "f5": "Set_State_mus_biome_05",           "f6": "prefabs/zonelighting/forest",       "f11": "00a2893b", "f15": "prefabs/zonefx/rain"},
    "giantlands":     {"f0": "$Objective_Giantlands",        "f1": "biome/giantlands_01",                       "f5": "Set_State_mus_biome_12",           "f6": "prefabs/zonelighting/dinosaur",     "f11": "ff347421", "f15": "prefabs/zonefx/pollen"},
}


def _encode_twn_varint_bytes(val: int) -> bytes:
    out = bytearray()
    v = int(val)
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


_WORLD_CONFIG_20261122_CACHE: dict | None = None


def get_captured_world_config_20261122(world_key: str) -> bytes | None:
    """Return raw S2C 0x019F2382 WorldConfig bytes captured on 2026-11-22 for real worlds, if present."""
    global _WORLD_CONFIG_20261122_CACHE
    if _WORLD_CONFIG_20261122_CACHE is None:
        cfg_p = os.path.join(TEMPLATES_DIR, "world_configs_20261122.json")
        try:
            _WORLD_CONFIG_20261122_CACHE = json.load(open(cfg_p, "r", encoding="utf-8")) if os.path.isfile(cfg_p) else {}
        except Exception:
            _WORLD_CONFIG_20261122_CACHE = {}
    ent = _WORLD_CONFIG_20261122_CACHE.get(str(world_key))
    if isinstance(ent, dict) and ent.get("world_config_b64"):
        try:
            return base64.b64decode(ent["world_config_b64"])
        except Exception:
            return None
    return None


_BIOME_WORLD_DISPLAY_NAMES: dict[str, str] = {
    "highlands": "Medieval Highlands",
    "dragonfire": "Dragonfire Peaks",
    "candoria": "Candoria",
    "neoncity": "Neon City",
    "faeforest": "Fae Forest",
    "cursedvale": "Cursed Vale",
    "desert": "Desert Frontier",
    "spires": "Forbidden Spires",
    "geode": "Geode Surface",
    "club": "Peaceful Hills",
    "shadow": "Everdark",
    "tundra": "Permafrost",
    "jurassic": "Jurassic Jungle",
    "treasure_isles": "Treasure Isles",
    "drowned": "Drowned World",
    "lava_sea": "Stygian Sea",
    "sky_void": "Spires Sky",
    "endoftheworld": "Sea of Regret",
    "giantlands": "Sundered Uplands",
}


def _patch_wcfg_entry(
    eb: bytes,
    spec: dict[str, str],
    disp_name: str = "",
    *,
    gx: int | None = None,
    gz: int | None = None,
    mode: int | None = None,
) -> bytes:
    """Patch one WorldConfig fid=8 region entry (f0, f1, axial (gx, gz, mode), f5 mus, f6, f11, f15, be11)."""
    if not (eb and eb[0] == 0x08):
        return eb
    l0, p0 = pc.uleb_dec(eb, 1)
    p0 += l0
    if p0 >= len(eb) or eb[p0] != 0x18:
        return eb
    l1, p1 = pc.uleb_dec(eb, p0 + 1)
    rest = eb[p1 + l1:]

    if gx is not None and gz is not None and mode is not None and len(rest) >= 6 and rest[0] == 0x20:
        _, mp = pc.uleb_dec(rest, 1)
        if mp + 2 <= len(rest) and rest[mp:mp + 2] == b"\x3c\x20":
            cp = mp + 2
            _, cp = pc.uleb_dec(rest, cp)
            _, cp = pc.uleb_dec(rest, cp)
            if cp < len(rest) and rest[cp] == 0x40:
                _, cp = pc.uleb_dec(rest, cp + 1)
                new_coords = (
                    b"\x3c\x20"
                    + pc.uleb_enc(pc.zz_enc(int(gx)))
                    + pc.uleb_enc(pc.zz_enc(int(gz)))
                    + b"\x40"
                    + pc.uleb_enc(pc.zz_enc(int(mode)))
                )
                rest = rest[:mp] + new_coords + rest[cp:]

    f0_b = spec["f0"].encode("ascii")
    f1_b = spec["f1"].encode("ascii")
    f5_s = spec.get("f5", "")
    f6_b = spec["f6"].encode("ascii")
    f11_b = bytes.fromhex(spec["f11"])
    f15_b = spec["f15"].encode("ascii")
    if f5_s:
        f5_b = f5_s.encode("ascii")
        rest = re.sub(
            rb"\x58(?:\x00|[\x01-\x7f]Set_State_[A-Za-z0-9_]+?)(?=\x68[\x01-\x7f]prefabs/zonelighting/)",
            lambda _m: b"\x58" + _encode_twn_varint_bytes(len(f5_b)) + f5_b,
            rest,
            count=1,
            flags=re.S,
        )
    rest = re.sub(
        rb"\x68[\x01-\x7f]prefabs/zonelighting/[A-Za-z0-9_]+",
        lambda _m: b"\x68" + _encode_twn_varint_bytes(len(f6_b)) + f6_b,
        rest,
        count=1,
    )
    rest = re.sub(
        rb"\xb4\x01.{4}(?=\xc0\x01)",
        lambda _m: b"\xb4\x01" + f11_b,
        rest,
        count=1,
        flags=re.S,
    )
    rest = re.sub(
        rb"\xf8\x01(?:\x00|[\x01-\x7f][^\xbe]*?)(?=\xbe\x11)",
        lambda _m: b"\xf8\x01" + (_encode_twn_varint_bytes(len(f15_b)) + f15_b if f15_b else b"\x00"),
        rest,
        count=1,
        flags=re.S,
    )
    if disp_name:
        dn_b = disp_name.encode("ascii", "ignore")[:40]
        if dn_b:
            rest = re.sub(
                rb"\xbe\x11.*?(?=\x08\xa8\x02|\xa8\x02)",
                lambda _m: b"\xbe\x11\x18\x00\x04" + _encode_twn_varint_bytes(len(dn_b)) + dn_b,
                rest,
                count=1,
                flags=re.S,
            )
    return (
        b"\x08" + _encode_twn_varint_bytes(len(f0_b)) + f0_b
        + b"\x18" + _encode_twn_varint_bytes(len(f1_b)) + f1_b
        + rest
    )


WORLD_DIFFICULTY_PROFILES: dict[int, dict] = {
    37012: {"tier": 0,  "label": "主城大厅",     "zone_level": "$ZoneLevel_Novice",  "pr": 0,    "rec_pr": 0,    "rec_lv": 1,  "mob_hp": 260,    "boss1_hp": 900,    "boss3_hp": 2200,    "mob_atk": 22,   "boss_atk": 55,    "xp_mob": 45,    "xp_boss": 160,   "drop_tier_min": 0, "drop_tier_max": 1,  "hp_mult": 0.50,  "dmg_mult": 0.50,  "reward_mult": 0.8},
    37017: {"tier": 0,  "label": "经典主城",     "zone_level": "$ZoneLevel_Novice",  "pr": 0,    "rec_pr": 0,    "rec_lv": 1,  "mob_hp": 260,    "boss1_hp": 900,    "boss3_hp": 2200,    "mob_atk": 22,   "boss_atk": 55,    "xp_mob": 45,    "xp_boss": 160,   "drop_tier_min": 0, "drop_tier_max": 1,  "hp_mult": 0.50,  "dmg_mult": 0.50,  "reward_mult": 0.8},
    37014: {"tier": 0,  "label": "公会领地",     "zone_level": "$ZoneLevel_Novice",  "pr": 0,    "rec_pr": 0,    "rec_lv": 1,  "mob_hp": 260,    "boss1_hp": 900,    "boss3_hp": 2200,    "mob_atk": 22,   "boss_atk": 55,    "xp_mob": 45,    "xp_boss": 160,   "drop_tier_min": 0, "drop_tier_max": 1,  "hp_mult": 0.50,  "dmg_mult": 0.50,  "reward_mult": 0.8},
    37020: {"tier": 1,  "label": "新手",         "zone_level": "$ZoneLevel_Novice",  "pr": 0,    "rec_pr": 0,    "rec_lv": 1,  "mob_hp": 280,    "boss1_hp": 1100,   "boss3_hp": 2600,    "mob_atk": 28,   "boss_atk": 70,    "xp_mob": 55,    "xp_boss": 220,   "drop_tier_min": 0, "drop_tier_max": 2,  "hp_mult": 0.70,  "dmg_mult": 0.80,  "reward_mult": 1.0},
    37002: {"tier": 2,  "label": "超越(1)",      "zone_level": "$ZoneLevel_Adept",   "pr": 120,  "rec_pr": 120,  "rec_lv": 4,  "mob_hp": 650,    "boss1_hp": 2600,   "boss3_hp": 6200,    "mob_atk": 65,   "boss_atk": 155,   "xp_mob": 140,   "xp_boss": 560,   "drop_tier_min": 1, "drop_tier_max": 3,  "hp_mult": 1.10,  "dmg_mult": 1.15,  "reward_mult": 1.3},
    37026: {"tier": 3,  "label": "超越(2)",      "zone_level": "$ZoneLevel_Elite",   "pr": 260,  "rec_pr": 260,  "rec_lv": 7,  "mob_hp": 1400,   "boss1_hp": 5600,   "boss3_hp": 13000,   "mob_atk": 130,  "boss_atk": 310,   "xp_mob": 310,   "xp_boss": 1250,  "drop_tier_min": 2, "drop_tier_max": 4,  "hp_mult": 1.45,  "dmg_mult": 1.50,  "reward_mult": 1.6},
    37027: {"tier": 4,  "label": "超越(3)",      "zone_level": "$ZoneLevel_Master",  "pr": 480,  "rec_pr": 480,  "rec_lv": 10, "mob_hp": 2800,   "boss1_hp": 11500,  "boss3_hp": 26000,   "mob_atk": 250,  "boss_atk": 580,   "xp_mob": 620,   "xp_boss": 2500,  "drop_tier_min": 3, "drop_tier_max": 5,  "hp_mult": 1.90,  "dmg_mult": 2.00,  "reward_mult": 2.1},
    37023: {"tier": 5,  "label": "超越(4)",      "zone_level": "$ZoneLevel_Uber_1",  "pr": 780,  "rec_pr": 780,  "rec_lv": 13, "mob_hp": 5500,   "boss1_hp": 22000,  "boss3_hp": 52000,   "mob_atk": 460,  "boss_atk": 1050,  "xp_mob": 1150,  "xp_boss": 4600,  "drop_tier_min": 4, "drop_tier_max": 6,  "hp_mult": 2.50,  "dmg_mult": 2.65,  "reward_mult": 2.7},
    37028: {"tier": 6,  "label": "超越(5)",      "zone_level": "$ZoneLevel_Uber_2",  "pr": 1200, "rec_pr": 1200, "rec_lv": 16, "mob_hp": 10500,  "boss1_hp": 42000,  "boss3_hp": 98000,   "mob_atk": 820,  "boss_atk": 1850,  "xp_mob": 2100,  "xp_boss": 8400,  "drop_tier_min": 5, "drop_tier_max": 7,  "hp_mult": 3.30,  "dmg_mult": 3.45,  "reward_mult": 3.4},
    37024: {"tier": 7,  "label": "超越(6)",      "zone_level": "$ZoneLevel_Uber_3",  "pr": 1850, "rec_pr": 1850, "rec_lv": 19, "mob_hp": 19500,  "boss1_hp": 78000,  "boss3_hp": 185000,  "mob_atk": 1450, "boss_atk": 3200,  "xp_mob": 3600,  "xp_boss": 14500, "drop_tier_min": 6, "drop_tier_max": 8,  "hp_mult": 4.30,  "dmg_mult": 4.50,  "reward_mult": 4.2},
    37021: {"tier": 8,  "label": "超越(7)",      "zone_level": "$ZoneLevel_Uber_4",  "pr": 2750, "rec_pr": 2750, "rec_lv": 22, "mob_hp": 36000,  "boss1_hp": 145000, "boss3_hp": 340000,  "mob_atk": 2500, "boss_atk": 5500,  "xp_mob": 6000,  "xp_boss": 24000, "drop_tier_min": 7, "drop_tier_max": 9,  "hp_mult": 5.60,  "dmg_mult": 5.90,  "reward_mult": 5.2},
    37030: {"tier": 8,  "label": "超越(7)",      "zone_level": "$ZoneLevel_Uber_4",  "pr": 2750, "rec_pr": 2750, "rec_lv": 22, "mob_hp": 36000,  "boss1_hp": 145000, "boss3_hp": 340000,  "mob_atk": 2500, "boss_atk": 5500,  "xp_mob": 6000,  "xp_boss": 24000, "drop_tier_min": 7, "drop_tier_max": 9,  "hp_mult": 5.60,  "dmg_mult": 5.90,  "reward_mult": 5.2},
    37025: {"tier": 9,  "label": "超越(8)",      "zone_level": "$ZoneLevel_Uber_5",  "pr": 4000, "rec_pr": 4000, "rec_lv": 25, "mob_hp": 65000,  "boss1_hp": 260000, "boss3_hp": 620000,  "mob_atk": 4200, "boss_atk": 9200,  "xp_mob": 9500,  "xp_boss": 38000, "drop_tier_min": 8, "drop_tier_max": 10, "hp_mult": 7.20,  "dmg_mult": 7.50,  "reward_mult": 6.5},
    37031: {"tier": 9,  "label": "超越(8)",      "zone_level": "$ZoneLevel_Uber_5",  "pr": 4000, "rec_pr": 4000, "rec_lv": 25, "mob_hp": 65000,  "boss1_hp": 260000, "boss3_hp": 620000,  "mob_atk": 4200, "boss_atk": 9200,  "xp_mob": 9500,  "xp_boss": 38000, "drop_tier_min": 8, "drop_tier_max": 10, "hp_mult": 7.20,  "dmg_mult": 7.50,  "reward_mult": 6.5},
    37022: {"tier": 10, "label": "超越(9)",      "zone_level": "$ZoneLevel_Uber_6",  "pr": 5800, "rec_pr": 5800, "rec_lv": 28, "mob_hp": 115000, "boss1_hp": 460000, "boss3_hp": 1100000, "mob_atk": 7000, "boss_atk": 15000, "xp_mob": 14500, "xp_boss": 58000, "drop_tier_min": 9, "drop_tier_max": 11, "hp_mult": 9.20,  "dmg_mult": 9.50,  "reward_mult": 8.0},
    37029: {"tier": 11, "label": "超越(9)/晶洞", "zone_level": "$ZoneLevel_Uber_8",  "pr": 7500, "rec_pr": 7500, "rec_lv": 30, "mob_hp": 160000, "boss1_hp": 680000, "boss3_hp": 1650000, "mob_atk": 9500, "boss_atk": 21000, "xp_mob": 18000, "xp_boss": 75000, "drop_tier_min": 9, "drop_tier_max": 11, "hp_mult": 10.50, "dmg_mult": 10.80, "reward_mult": 9.0},
    37011: {"tier": 11, "label": "暗影塔",       "zone_level": "$ZoneLevel_Uber_12", "pr": 7500, "rec_pr": 7500, "rec_lv": 30, "mob_hp": 160000, "boss1_hp": 680000, "boss3_hp": 1650000, "mob_atk": 9500, "boss_atk": 21000, "xp_mob": 18000, "xp_boss": 75000, "drop_tier_min": 9, "drop_tier_max": 11, "hp_mult": 11.50, "dmg_mult": 12.00, "reward_mult": 10.0},
}


def calc_player_max_hp(class_id: int = 1, level: int = 1, equipped_gear: dict | None = None) -> int:
    """Compute class-differentiated player MaxHP scaled cleanly across Lv.1..30 and gear tiers."""
    if is_authentic_progression() or equipped_gear is not None:
        return int(calc_player_stats(class_id, level, equipped_gear=equipped_gear)["max_hp"])
    prof = CLASS_PROFILES.get(int(class_id)) or CLASS_PROFILES[1]
    base_hp = float(prof.get("hp_max", 2360.0))
    return max(80000, int(base_hp * 52.0 * (1.0 + 0.03 * max(0, int(level) - 1))))


def get_world_difficulty_profile(server_port: int = 0, world_key_or_biome: str = "highlands") -> dict:
    """Return authoritative Power Rank / Uber HP & damage scaling profile for a world."""
    p_int = int(server_port or 0)
    if p_int in WORLD_DIFFICULTY_PROFILES:
        return dict(WORLD_DIFFICULTY_PROFILES[p_int])
    k = str(world_key_or_biome or "").lower()
    _by_key = {
        "hub_live": 37012, "hub": 37017, "hub_outer": 37012, "club": 37014,
        "adventure": 37020, "tundra": 37030, "jurassic": 37031,
        "desert": 37027, "cursedvale": 37026, "candoria": 37023,
        "drowned": 37002, "neoncity": 37024, "adv_live": 37021, "adv2_live": 37025,
        "faeforest": 37025, "dragonfire": 37022, "spires": 37028, "geode": 37029, "shadow": 37011,
    }
    if k in _by_key:
        return dict(WORLD_DIFFICULTY_PROFILES[_by_key[k]])
    return dict(WORLD_DIFFICULTY_PROFILES[37002])


def _cn1044_safe_wcfg_spec(spec: dict[str, str]) -> dict[str, str]:
    """Sanitize WorldConfig zonefx (f15) and zonelighting (f6) for CN 1.0.1044."""
    if comp40_is_intl():
        return spec
    out = dict(spec)
    f6 = str(out.get("f6") or "")
    if f6 and not is_cn1044_valid_prefab(f6):
        out["f6"] = "prefabs/zonelighting/spires"
    f15 = str(out.get("f15") or "")
    if f15 and not is_cn1044_valid_prefab(f15):
        out["f15"] = "prefabs/zonefx/rain"
    return out


def build_world_config_for_generator(
    terrain_gen,
    base_wcfg_bytes: bytes,
    world_title: str = "",
    zone_level_tag: str = "",
) -> bytes:
    """Build exact 1:1 axial hexagonal WorldConfig (0x019F2382) from ProceduralTerrainGenerator."""
    if not base_wcfg_bytes or terrain_gen is None or not hasattr(terrain_gen, "get_world_hex_biome_map"):
        return build_biome_world_config(getattr(terrain_gen, "biome", "highlands"), base_wcfg_bytes)
    biome_key = str(getattr(terrain_gen, "biome", "highlands") or "highlands")
    world_type = str(getattr(terrain_gen, "world_type", "prime_continent") or "prime_continent")
    if not comp40_is_intl() and biome_key == "geode":
        bspec_main = {
            **OFFICIAL_BIOME_WCFG_SPECS["spires"],
            "f0": "$Objective_ForbiddenSpires",
            "f5": "Set_State_mus_biome_11",
            "f6": "prefabs/zonelighting/spires",
        }
    else:
        bspec_main = OFFICIAL_BIOME_WCFG_SPECS.get(biome_key, OFFICIAL_BIOME_WCFG_SPECS["highlands"])
    bspec_main = _cn1044_safe_wcfg_spec(bspec_main)
    try:
        decoded = pc.decode_primary_message(0x019F2382, base_wcfg_bytes)
        fields = list(decoded[0]) if decoded and isinstance(decoded[0], list) else []
        if len(fields) < 2 or not isinstance(fields[1][2], (bytes, bytearray)):
            return build_biome_world_config(biome_key, base_wcfg_bytes)
        v1 = bytes(fields[1][2])
        def _swap_top_lstr(buf: bytes, old_s: str, new_s: str) -> bytes:
            old_b = _encode_twn_varint_bytes(len(old_s)) + old_s.encode("ascii")
            new_b = _encode_twn_varint_bytes(len(new_s)) + new_s.encode("ascii")
            return buf.replace(old_b, new_b)
        disp_top = _BIOME_WORLD_DISPLAY_NAMES.get(biome_key, str(world_title or "Adventure World"))[:40]
        zl_s = str(zone_level_tag or "").strip()
        wt_low = str(world_title or "").lower()
        wname_low = str(getattr(terrain_gen, "world_name", "") or "").lower()
        is_prime_multi = (
            biome_key == "highlands"
            and (
                "adv_live" in wt_low
                or "prime" in wt_low
                or "sunder" in wt_low
                or "主世界" in wt_low
                or "断裂高地" in wt_low
                or "adv_live" in wname_low
                or "主世界" in wname_low
                or int(getattr(terrain_gen, "seed", 0) or 0) == 37021
            )
        )
        if biome_key == "shadow":
            top_title_target = "$ShoresOfTheEverdark"
        elif biome_key == "geode":
            top_title_target = (
                (f"{zl_s} $Geode_Surface" if zl_s else "$Geode_Surface")
                if comp40_is_intl()
                else (f"{zl_s} $Objective_ForbiddenSpires" if zl_s else "$Objective_ForbiddenSpires")
            )
        elif biome_key == "club":
            top_title_target = "$Objective_PeacefulHills"
        elif biome_key == "drowned":
            top_title_target = f"{zl_s} $Objective_TheLostIsles" if zl_s else "$Objective_TheLostIsles"
        elif is_prime_multi:
            top_title_target = f"{zl_s} $Objective_Giantlands" if zl_s else "$Objective_Giantlands"
        else:
            top_title_target = f"{zl_s} {bspec_main['f0']}" if zl_s else bspec_main["f0"]
        v1 = _swap_top_lstr(v1, "$ZoneLevel_Adept $AdventureWorld", top_title_target)
        for old_zl in ("$ZoneLevel_Novice", "$ZoneLevel_Adept", "$ZoneLevel_Uber_7", "$ZoneLevel_Uber_8"):
            if zl_s and zl_s != old_zl:
                v1 = _swap_top_lstr(v1, old_zl, zl_s)
        v1 = _swap_top_lstr(v1, "Adventure World", disp_top)
        idx_arr = v1.find(b"\xbe\x02\xae")
        if idx_arr == -1:
            return build_biome_world_config(biome_key, base_wcfg_bytes)
        p = idx_arr + 3
        old_cnt, p = pc.uleb_dec(v1, p)
        if p >= len(v1) or v1[p] != 0x00 or old_cnt < 3:
            return build_biome_world_config(biome_key, base_wcfg_bytes)
        p += 1
        tpl_entries: list[bytes] = []
        for _ in range(old_cnt):
            _, p = pc.uleb_dec(v1, p)
            e_end = v1.find(b"\xbe\x21\x08\x00\x08\x1e", p)
            if e_end == -1:
                return build_biome_world_config(biome_key, base_wcfg_bytes)
            e_end += 6
            tpl_entries.append(v1[p:e_end])
            p = e_end
        v1_tail = v1[p:]
        tpl_border = tpl_entries[0]
        tpl_hex = tpl_entries[2] if len(tpl_entries) > 2 else tpl_entries[-1]

        border_key = "lava_sea" if world_type == "volcanic_islands" else (
            "sky_void" if world_type == "floating_skylands" else "endoftheworld"
        )
        border_spec = _cn1044_safe_wcfg_spec(OFFICIAL_BIOME_WCFG_SPECS[border_key])
        border_disp = _BIOME_WORLD_DISPLAY_NAMES.get(border_key, "")

        compass_coords = ((0, 0), (8, 0), (-8, 0), (0, 8), (0, -8), (4, -4), (-4, 4), (-4, -4), (4, 4))
        wcfg_specs: list[tuple[int, int, int, str]] = []
        if is_prime_multi:
            prime_biomes = (
                "highlands", "faeforest", "tundra", "desert",
                "candoria", "neoncity", "cursedvale", "jurassic",
            )
            for idx_p, (q, r) in enumerate(compass_coords):
                bk = "highlands" if idx_p == 0 else prime_biomes[(idx_p - 1) % len(prime_biomes)]
                wcfg_specs.append((q, r, 1, bk))
            for bk in prime_biomes:
                wcfg_specs.append((100, 0, 2, bk))
            wcfg_specs.append((160, 1, 2, "treasure_isles"))
        elif world_type == "drowned_archipelago":
            for idx_d, (q, r) in enumerate(compass_coords):
                bk = "treasure_isles" if (idx_d == 0 or (idx_d & 1) == 0) else "drowned"
                wcfg_specs.append((q, r, 1, bk))
            wcfg_specs.append((200, 0, 2, "drowned"))
            wcfg_specs.append((120, 0, 2, "treasure_isles"))
        else:
            for q, r in compass_coords:
                wcfg_specs.append((q, r, 1, biome_key))
            wcfg_specs.append((100, 0, 2, biome_key))

        new_cnt = 1 + len(wcfg_specs)
        rebuilt = bytearray(v1[:idx_arr] + b"\xbe\x02\xae" + pc.uleb_enc(new_cnt) + b"\x00")
        b0 = _patch_wcfg_entry(tpl_border, border_spec, border_disp, gx=30, gz=30, mode=0)
        rebuilt += pc.uleb_enc((0 << 4) | 4) + b0
        entry_cache: dict[tuple[str, int], bytes] = {}
        for idx_c, (q, r, mode, bk) in enumerate(wcfg_specs, start=1):
            sp_c = bspec_main if bk == biome_key else _cn1044_safe_wcfg_spec(OFFICIAL_BIOME_WCFG_SPECS.get(bk, bspec_main))
            dn_c = _BIOME_WORLD_DISPLAY_NAMES.get(bk, bk)
            ckey = (bk, mode)
            eb = entry_cache.get(ckey)
            if eb is None:
                eb = _patch_wcfg_entry(tpl_hex, sp_c, dn_c, gx=q, gz=r, mode=mode)
                entry_cache[ckey] = eb
            else:
                cidx = eb.find(b"\x3c\x20")
                if cidx != -1:
                    cp = cidx + 2
                    _, cp = pc.uleb_dec(eb, cp)
                    _, cp = pc.uleb_dec(eb, cp)
                    if cp < len(eb) and eb[cp] == 0x40:
                        _, cp = pc.uleb_dec(eb, cp + 1)
                        eb = (
                            eb[:cidx + 2]
                            + pc.uleb_enc(pc.zz_enc(int(q)))
                            + pc.uleb_enc(pc.zz_enc(int(r)))
                            + b"\x40"
                            + pc.uleb_enc(pc.zz_enc(int(mode)))
                            + eb[cp:]
                        )
            rebuilt += pc.uleb_enc((idx_c << 4) | 4) + eb
        rebuilt += v1_tail
        fields[1] = (fields[1][0], fields[1][1], bytes(rebuilt))
        out = pc.encode_twn_fields(fields)
        pc.decode_primary_message(0x019F2382, out)
        return out
    except Exception:
        return build_biome_world_config(biome_key, base_wcfg_bytes)


def build_biome_world_config(biome_key: str, hub_wcfg_bytes: bytes) -> bytes:
    """Synthesize a valid Client461 WorldConfig body for a biome (rewriting biome f0/f1/f6/f11/f15 entries)."""
    lighting, zonefx = BIOME_WORLD_CONFIG_SPECS.get(biome_key, ("forest", "rain"))
    bspec = _cn1044_safe_wcfg_spec(OFFICIAL_BIOME_WCFG_SPECS.get(biome_key, OFFICIAL_BIOME_WCFG_SPECS["highlands"]))
    if not comp40_is_intl():
        if lighting and not is_cn1044_valid_prefab(f"prefabs/zonelighting/{lighting}"):
            lighting = "spires"
        if zonefx and not is_cn1044_valid_prefab(f"prefabs/zonefx/{zonefx}"):
            zonefx = "rain"
    if not hub_wcfg_bytes:
        return hub_wcfg_bytes
    try:
        decoded = pc.decode_primary_message(0x019F2382, hub_wcfg_bytes)
        fields = list(decoded[0]) if decoded and isinstance(decoded[0], list) else []
        if len(fields) < 2 or not isinstance(fields[1][2], (bytes, bytearray)):
            return hub_wcfg_bytes
        v1 = bytes(fields[1][2])
        def _swap_top_lstr(buf: bytes, old_s: str, new_s: str) -> bytes:
            old_b = _encode_twn_varint_bytes(len(old_s)) + old_s.encode("ascii")
            new_b = _encode_twn_varint_bytes(len(new_s)) + new_s.encode("ascii")
            return buf.replace(old_b, new_b)

        disp_name = _BIOME_WORLD_DISPLAY_NAMES.get(biome_key, "Adventure World")
        v1 = _swap_top_lstr(v1, "$ZoneLevel_Adept $AdventureWorld", bspec["f0"])
        v1 = _swap_top_lstr(v1, "Adventure World", disp_name)
        idx_arr = v1.find(b"\xbe\x02\xae")
        if idx_arr != -1:
            p = idx_arr + 3
            cnt, p = pc.uleb_dec(v1, p)
            if p < len(v1) and v1[p] == 0x00 and 2 <= cnt <= 128:
                p += 1
                rebuilt = bytearray(v1[:p])
                f0_b = bspec["f0"].encode("ascii")
                f1_b = bspec["f1"].encode("ascii")
                f5_s = bspec.get("f5", "")
                f5_b = f5_s.encode("ascii") if f5_s else b""
                f6_b = bspec["f6"].encode("ascii")
                f11_b = bytes.fromhex(bspec["f11"])
                f15_b = bspec["f15"].encode("ascii")
                parsed_ok = True
                for ei in range(cnt):
                    tag_start = p
                    _, p = pc.uleb_dec(v1, p)
                    tag_bytes = v1[tag_start:p]
                    e_end = v1.find(b"\xbe\x21\x08\x00\x08\x1e", p)
                    if e_end == -1:
                        parsed_ok = False
                        break
                    e_end += 6
                    eb = v1[p:e_end]
                    p = e_end
                    if ei == 0:
                        rebuilt += tag_bytes + eb
                        continue
                    if not (eb and eb[0] == 0x08):
                        parsed_ok = False
                        break
                    l0, p0 = pc.uleb_dec(eb, 1)
                    p0 += l0
                    if p0 >= len(eb) or eb[p0] != 0x18:
                        parsed_ok = False
                        break
                    l1, p1 = pc.uleb_dec(eb, p0 + 1)
                    rest = eb[p1 + l1:]
                    if f5_b:
                        rest = re.sub(
                            rb"\x58(?:\x00|[\x01-\x7f]Set_State_[A-Za-z0-9_]+?)(?=\x68[\x01-\x7f]prefabs/zonelighting/)",
                            lambda _m: b"\x58" + _encode_twn_varint_bytes(len(f5_b)) + f5_b,
                            rest,
                            count=1,
                            flags=re.S,
                        )
                    rest = re.sub(
                        rb"\x68[\x01-\x7f]prefabs/zonelighting/[A-Za-z0-9_]+",
                        lambda _m: b"\x68" + _encode_twn_varint_bytes(len(f6_b)) + f6_b,
                        rest,
                        count=1,
                    )
                    rest = re.sub(
                        rb"\xb4\x01.{4}(?=\xc0\x01)",
                        lambda _m: b"\xb4\x01" + f11_b,
                        rest,
                        count=1,
                        flags=re.S,
                    )
                    rest = re.sub(
                        rb"\xf8\x01(?:\x00|[\x01-\x7f][^\xbe]*?)(?=\xbe\x11)",
                        lambda _m: b"\xf8\x01" + (_encode_twn_varint_bytes(len(f15_b)) + f15_b if f15_b else b"\x00"),
                        rest,
                        count=1,
                        flags=re.S,
                    )
                    new_prefix = (
                        b"\x08" + _encode_twn_varint_bytes(len(f0_b)) + f0_b
                        + b"\x18" + _encode_twn_varint_bytes(len(f1_b)) + f1_b
                    )
                    rebuilt += tag_bytes + new_prefix + rest
                if parsed_ok:
                    rebuilt += v1[p:]
                    fields[1] = (fields[1][0], fields[1][1], bytes(rebuilt))
                    out = pc.encode_twn_fields(fields)
                    pc.decode_primary_message(0x019F2382, out)
                    return out

        def _swap_lstr(buf: bytes, old_s: str, new_s: str) -> bytes:
            old_b = _encode_twn_varint_bytes(len(old_s)) + old_s.encode("ascii")
            new_b = _encode_twn_varint_bytes(len(new_s)) + new_s.encode("ascii")
            return buf.replace(old_b, new_b)

        new_light = f"prefabs/zonelighting/{lighting}"
        new_fx = f"prefabs/zonefx/{zonefx}"
        for old_light in ("forest", "desert", "frost", "isletreasure", "peaceful", "spires"):
            src = f"prefabs/zonelighting/{old_light}"
            if src != new_light:
                v1 = _swap_lstr(v1, src, new_light)
        for old_fx in ("rain", "snow", "pollen"):
            src_fx = f"prefabs/zonefx/{old_fx}"
            if src_fx != new_fx:
                v1 = _swap_lstr(v1, src_fx, new_fx)
        fields[1] = (fields[1][0], fields[1][1], v1)
        out = pc.encode_twn_fields(fields)
        pc.decode_primary_message(0x019F2382, out)
        return out
    except Exception:
        return hub_wcfg_bytes


_CLASS_DEFAULT_WEAPON_FID: dict[int, int] = {
    0: 14,  # knight: 1h_sword (Weapon_Melee)
    1: 4,   # gunslinger: Weapon_Pistol
    2: 6,   # faetrickster: Weapon_Staff
    3: 6,   # dracolyte: Weapon_Staff
    4: 14,  # neonninja: 1h_sword
    5: 14,  # candybarbarian: 1h_axe
    6: 6,   # icemage: Weapon_Staff
    7: 5,   # shadowhunter: Weapon_Bow
    8: 14,  # pirate: pirate_starter
    9: 5,   # boomeranger: Weapon_Bow
    10: 6,  # tombraiser: Weapon_Staff
    11: 8,  # lunarlancer: Weapon_Spear
    12: 8,  # revenant: Weapon_Spear
    13: 6,  # chloromancer: Weapon_Staff
    14: 4,  # dinotamer: Weapon_Pistol
}


def style_slot_fid(blueprint: str, class_id: int | None = None) -> int:
    """Map a style blueprint string to its CID=219 per-class slot fid (0..30)."""
    low = str(blueprint or "").strip().lower()
    if low.startswith(("equipment_hat", "equipment_helm", "equipment_helmet", "hide_hat")):
        return 12
    if low.startswith(("equipment_face", "hide_face")):
        return 13
    if "banner" in low:
        return 20
    if low.startswith("equipment_weapon_pistol") or low.startswith("equipment_pistol"):
        return 4
    if low.startswith("equipment_weapon_bow") or low.startswith("equipment_bow"):
        return 5
    if low.startswith("equipment_weapon_staff") or low.startswith("equipment_staff"):
        return 6
    if low.startswith("equipment_weapon_spear") or low.startswith("equipment_weapon_1h_spear"):
        return 8
    if low.startswith((
        "equipment_weapon_1h",
        "equipment_weapon_sword",
        "equipment_sword",
        "equipment_weapon_fist",
        "equipment_weapon_pirate",
    )):
        return 14
    if class_id is not None and int(class_id) in _CLASS_DEFAULT_WEAPON_FID:
        return _CLASS_DEFAULT_WEAPON_FID[int(class_id)]
    return 14


def parse_comp219(raw219: bytes) -> dict[int, dict[int, str]]:
    """Parse a CID=219 payload (`3e ae 0f 00` / `3e ae 12 00`) into `{cls_idx: {fid: blueprint}}`."""
    out: dict[int, dict[int, str]] = {i: {20: "hide_banner.blueprint"} for i in range(_CN1044_MAX_CLASSES)}
    if not raw219 or not raw219.startswith(b"\x3e"):
        return out
    try:
        cnt, _ew, pos = _twn_read_tag(raw219, 1)
        if raw219[pos:pos + 1] != b"\x00":
            return out
        pos += 1
        for _ in range(cnt):
            tag, pos = pc.uleb_dec(raw219, pos)
            if raw219[pos:pos + 4] != b"\x3e\xf8\x03\x00":
                return out
            pos += 4
            slots: dict[int, str] = {}
            while pos < len(raw219):
                t2, pos = pc.uleb_dec(raw219, pos)
                if t2 == 0x1E:
                    break
                if t2 == 0x08 and raw219[pos:pos + 5] == b"\x18\x00\x28\x00\x1e":
                    pos += 5
                    break
                ln, pos = pc.uleb_dec(raw219, pos)
                s = raw219[pos:pos + ln].decode("utf-8", "replace")
                pos += ln
                if s:
                    slots[t2 >> 4] = s
            ci = tag >> 4
            if 0 <= ci < _CN1044_MAX_CLASSES:
                out[ci] = slots
    except Exception:
        pass
    return out


def build_comp219_class(
    equipped_collections: dict | None = None,
    base_c219: bytes | None = None,
    class_id: int | None = None,
) -> bytes:
    """Build CID=219 (equipped class style blueprints) with CN 1.0.1044 15-class 31-slot layout."""
    if base_c219 is None:
        base_c219 = load_base_lp_components().get(219, b"")
    cls_map = parse_comp219(base_c219) if base_c219 else {i: {20: "hide_banner.blueprint"} for i in range(_CN1044_MAX_CLASSES)}

    eq_col = equipped_collections if isinstance(equipped_collections, dict) else {}
    for k, v in eq_col.items():
        if not str(k).isdigit() or not isinstance(v, dict):
            continue
        ci = int(k)
        if not (0 <= ci < _CN1044_MAX_CLASSES):
            continue
        slots = cls_map.setdefault(ci, {})
        style_slots = v.get("style_slots")
        if isinstance(style_slots, dict):
            for sfid, sbp in style_slots.items():
                if str(sfid).isdigit():
                    fid = int(sfid)
                    if str(sbp or "").strip():
                        slots[fid] = str(sbp).strip()
                    else:
                        slots.pop(fid, None)
        for key_name, fixed_fid in (("hat", 12), ("face", 13), ("banner", 20), ("weapon", None), ("style", None)):
            if key_name in v:
                val = str(v.get(key_name) or "").strip()
                fid = fixed_fid if fixed_fid is not None else style_slot_fid(val, ci)
                if val:
                    slots[fid] = val

    out = bytearray(b"\x3e" + _twn_encode_tag(_CN1044_MAX_CLASSES, 0x17) + b"\x00")
    for ci in range(_CN1044_MAX_CLASSES):
        out += pc.uleb_enc((ci << 4) | 4)
        out += b"\x3e\xf8\x03\x00"
        slots = cls_map.get(ci, {})
        for fid in range(31):
            b = str(slots.get(fid, "")).encode("utf-8")
            out += pc.uleb_enc((fid << 4) | 4)
            out += pc.uleb_enc(len(b)) + b
        out += b"\x08\x18\x00\x28\x00\x1e"
    out += b"\x08\x1e"
    return bytes(out)


def build_comp41_class(class_id: int, *, delta: bool = False) -> bytes:
    """CID=41 model component with `.gsf` string swapped for `class_id`.

    * `delta=False` (LocalPlayer spawn): full 40B native layout with the four `2e` lists.
    * `delta=True` (ComponentDelta): minimal 461 delta `08 <len> <gsf> 1e`.
    """
    prof = CLASS_PROFILES.get(int(class_id)) or CLASS_PROFILES[1]
    gsf = prof["gsf"]
    head = b"\x08" + pc.uleb_enc(len(gsf)) + gsf
    if delta:
        return head + b"\x1e"
    raw = load_base_lp_components().get(41, b"")
    if not raw or raw[0] != 0x08:
        return head + b"\x1e"
    try:
        ln, pos = pc.uleb_dec(raw, 1)
    except Exception:
        return head + b"\x1e"
    return head + raw[pos + ln:]


# Native gunslinger CID=40 is 20 slots (5 weapon/VFX/head/face + 15 body parts).
# Classes with more body parts legitimately need more slots; keep the native
# baseline here and let build_comp40_full extend only when a class requires it.
_COMP40_SLOT_COUNT = 20
_COMP40_TAIL = b"\x08\x34\xab\xaa\xaa\x3d\x40\x00\x1e"
_COMP40_PARSE_CACHE: dict[int, tuple[bytes, dict, bytes] | None] = {}


def _split_comp40(raw: bytes) -> tuple[bytes, dict, bytes] | None:
    """Split native CID=40 into (skeleton, {slot_idx: body}, tail).

    Layout verified against the shipped 1561-byte blob::

        08 <len> <skeleton>
        ce 01 ae <uleb 20> 00
        20 x ( <uleb (idx<<4)|2> + body ... 1e 1e )
        08 34 ab aa aa 3d 40 00 1e
    """
    if not raw or raw[0] != 0x08:
        return None
    try:
        ln, pos = pc.uleb_dec(raw, 1)
        skel = raw[pos:pos + ln]
        pos += ln
        _tag, pos = pc.uleb_dec(raw, pos)
        if raw[pos] != 0xAE:
            return None
        pos += 1
        cnt, pos = pc.uleb_dec(raw, pos)
        if raw[pos] != 0x00:
            return None
        pos += 1
        slots: dict = {}
        for _ in range(cnt):
            tag, pos = pc.uleb_dec(raw, pos)
            end = raw.find(b"\x1e\x1e", pos)
            if end < 0:
                return None
            slots[tag >> 4] = raw[pos:end + 2]
            pos = end + 2
        return skel, slots, raw[pos:]
    except Exception:
        return None


def _parse_attachment(body: bytes) -> tuple[str, str, str]:
    """Extract (mesh/blueprint, attach-point, vfx) from one CID=40 slot body."""
    vals: dict = {}
    pos = 0
    try:
        while pos < len(body):
            tag = body[pos]
            if tag == 0x1E:
                break
            pos += 1
            if tag in (0x08, 0x18, 0x28):
                ln, pos = pc.uleb_dec(body, pos)
                vals[tag] = body[pos:pos + ln].decode("ascii", "ignore")
                pos += ln
            elif tag == 0x34:
                pos += 4
            elif tag in (0x40, 0x50):
                _v, pos = pc.uleb_dec(body, pos)
            else:
                break
    except Exception:
        pass
    return vals.get(0x08, ""), vals.get(0x18, ""), vals.get(0x28, "")


def _comp40_native() -> tuple[bytes, dict, bytes] | None:
    raw = load_base_lp_components().get(40, b"")
    key = len(raw)
    if key not in _COMP40_PARSE_CACHE:
        _COMP40_PARSE_CACHE[key] = _split_comp40(raw)
    return _COMP40_PARSE_CACHE[key]


def _comp40_native_ap(slots: dict, idx: int, fallback: str) -> str:
    """Attach-point name the CN client itself used for slot `idx`."""
    body = slots.get(idx)
    if not body:
        return fallback
    _mesh, ap, _vfx = _parse_attachment(body)
    return ap or fallback


_HELM_INDEX_CACHE: list[str] | None = None
_DEFAULT_HAT_CACHE: dict[tuple[bool, int], str] = {}
_CN1044_DEFAULT_HELMS: dict[int, str] = {
    0: "equipment_helm_knight_moonsilver",
    1: "equipment_helm_gunslinger_moonsilver",
    2: "equipment_helm_faetrickster_moonsilver",
    3: "equipment_helm_dracolyte_moonsilver",
    4: "equipment_helm_neonninja_moonsilver",
    5: "equipment_helm_candybarbarian_moonsilver",
    6: "equipment_helm_icemage_moonsilver",
    7: "equipment_helm_shadowhunter_moonsilver",
    8: "equipment_helm_pirate_moonsilver",
    9: "equipment_helm_adventurer_moonsilver",
    10: "equipment_helm_tombraiser_moonsilver",
    11: "equipment_helm_lunarlancer_moonsilver",
    12: "equipment_helm_spirittank_moonsilver",
    13: "equipment_helm_chloromancer_moonsilver",
    14: "equipment_helm_dinotamer_moonsilver",
}


def _helm_index() -> list[str]:
    """Local 461 client's `equipment_helm_*` blueprint names (lowercase, no ext)."""
    global _HELM_INDEX_CACHE
    if _HELM_INDEX_CACHE is not None:
        return _HELM_INDEX_CACHE
    found: set[str] = set()
    try:
        bp_map, exact_bps = _load_client461_blueprint_path_map()
        for bp in list(bp_map.keys()) + list(exact_bps):
            base = bp.rsplit("/", 1)[-1]
            b = base[:-10] if base.endswith(".blueprint") else base
            if b.startswith("equipment_helm_"):
                found.add(b)
    except Exception:
        pass
    try:
        raw = _blueprint_index_low()
        if raw:
            for m in re.finditer(rb"equipment_helm_[a-z0-9_]+(?:\[[a-z0-9_]*\])?", raw):
                found.add(m.group(0).decode("ascii", "ignore"))
    except Exception:
        pass
    out = sorted(found)
    _HELM_INDEX_CACHE = out
    return out


def default_hat_blueprint(class_id: int) -> str:
    """该职业在本地 461 客户端里确实存在的默认头盔蓝图。

    ⚠ 玩家不戴帽子时 CID=40 的 AP_hat 槽为空 → 客户端没有头部网格可挂，直接露出
    默认"白方块 + 两只黑眼睛"占位头（2026-11-17 15:30 用户实测：切 6 个职业全是
    白块头，只有戴了帽子的那个正常）。Trove 的"头"就是 hat 槽，所以未装备帽子时
    必须补上职业默认 lvl1 头盔，否则永远是白块。

    本地命名不统一（`ice_mage` vs `icemage`、`fae_trickster` vs `faetrickster`），
    因此去掉下划线后做等值匹配。
    """
    cid = int(class_id)
    intl = comp40_is_intl()
    ckey = (intl, cid)
    if ckey in _DEFAULT_HAT_CACHE:
        return _DEFAULT_HAT_CACHE[ckey]
    app = load_class_appearances().get(cid, {})
    prof = CLASS_PROFILES.get(cid) or {}
    pick = ""
    if not intl:
        _, cn_bps, _ = load_cn1044_valid_assets()
        cand_cn = _CN1044_DEFAULT_HELMS.get(cid, "")
        if cand_cn and ((cand_cn + ".blueprint") in cn_bps or cand_cn in cn_bps):
            pick = cand_cn
        else:
            skin_c = str(app.get("skin") or prof.get("skin") or prof.get("name") or "").strip().lower()
            slug_c = skin_c.replace("_", "")
            for cand in (f"equipment_helm_{slug_c}_moonsilver", f"equipment_helm_{skin_c}_moonsilver", f"equipment_hat_{slug_c}_helm_001"):
                if (cand + ".blueprint") in cn_bps:
                    pick = cand
                    break
            if not pick:
                for b in sorted(cn_bps):
                    if b.startswith(("equipment_helm_", "equipment_hat_")) and b.endswith("_moonsilver.blueprint") and slug_c and slug_c in b:
                        pick = b[:-10]
                        break
        if not pick:
            fb_cid = _CN1044_SKILL_CLASS_FALLBACK.get(cid, 0)
            pick = _CN1044_DEFAULT_HELMS.get(fb_cid, _CN1044_DEFAULT_HELMS.get(0, "equipment_helm_knight_moonsilver"))
        _DEFAULT_HAT_CACHE[ckey] = pick
        return pick
    skin = str(app.get("skin") or prof.get("skin") or prof.get("name") or "").strip().lower()
    names = _helm_index()
    if names:
        def _bare(n: str) -> str:
            """去掉蓝图名里的 `[作者]` 后缀，只用于匹配。"""
            return n.split("[")[0]

        by_norm: dict[str, str] = {}
        for n in names:
            by_norm.setdefault(_bare(n)[len("equipment_helm_"):].replace("_", ""), n)
        cand = [skin, skin + "_lvl1"] if skin and not skin.endswith("lvl1") else [skin]
        raw_skel = prof.get("skeleton") or ""
        if isinstance(raw_skel, (bytes, bytearray)):
            raw_skel = raw_skel.decode("ascii", "ignore")
        # ⚠ 别写 str(bytes) —— 会得到 "b'pirate.skeleton.gr2'"，前缀全废，8 号船长
        #   曾因此拿不到默认头盔（白块头）。
        skel = str(raw_skel).split(".")[0].strip().lower()
        if skel:
            cand += [skel + "_lvl1", skel]
        for c in cand:
            key = c.replace("_", "").replace("equipmenthelm", "")
            if key in by_norm:
                pick = by_norm[key]
                break
        if not pick:
            # 最后兜底：同职业前缀的 lvl1
            pref = (skin or skel).replace("_", "")
            for n in names:
                body = _bare(n)[len("equipment_helm_"):]
                if body.replace("_", "").startswith(pref.split("lvl")[0]) and body.endswith("_lvl1"):
                    pick = n
                    break
    if not pick and not intl:
        fb_cid = _CN1044_SKILL_CLASS_FALLBACK.get(cid, 0)
        pick = _CN1044_DEFAULT_HELMS.get(fb_cid, _CN1044_DEFAULT_HELMS.get(0, "equipment_helm_knight_moonsilver"))
    _DEFAULT_HAT_CACHE[ckey] = pick
    return pick


def resolve_cn1044_costume_helm(class_id: int, equipped_costume: str | None = None) -> str:
    """Resolve CN 1.0.1044 costume-matched helmet `.blueprint` (fallback to `default_hat_blueprint`)."""
    cid = int(class_id)
    sk = _normalize_skin_name(equipped_costume).lower()
    if sk:
        _, cn_bps, _ = load_cn1044_valid_assets()
        prof = CLASS_PROFILES.get(cid) or {}
        cls_key = str(prof.get("key") or "").strip().lower()
        skin_base = str(prof.get("skin") or "").strip().lower().split("_lvl")[0]
        prefixes = []
        for pfx in (cls_key, skin_base.replace("_", ""), skin_base, sk.split("_")[0]):
            if pfx and pfx not in prefixes:
                prefixes.append(pfx)
        for direct_name in (sk, sk.replace("_", "")):
            if direct_name:
                exact_d = f"equipment_helm_{direct_name}.blueprint"
                if exact_d in cn_bps:
                    return exact_d
                matches_d = sorted(b for b in cn_bps if b.startswith(f"equipment_helm_{direct_name}[") and b.endswith(".blueprint"))
                if matches_d:
                    return matches_d[0]
        variant = sk
        for pfx in sorted((skin_base, skin_base.replace("_", ""), cls_key, "pirate_lord", "fae_trickster", "tomb_raiser", "shadow_hunter", "ice_mage", "neon_ninja", "gun_slinger"), key=len, reverse=True):
            if pfx and variant.startswith(pfx + "_"):
                variant = variant[len(pfx) + 1:]
                break
        if variant and variant not in ("lvl1", "start", "starter"):
            for pfx in prefixes:
                exact_bp = f"equipment_helm_{pfx}_{variant}.blueprint"
                if exact_bp in cn_bps:
                    return exact_bp
                pref_dot = f"equipment_helm_{pfx}_{variant}["
                matches = sorted(b for b in cn_bps if b.startswith(pref_dot) and b.endswith(".blueprint"))
                if matches:
                    return matches[0]
                pref_loose = f"equipment_helm_{pfx}_{variant}"
                matches_l = sorted(b for b in cn_bps if b.startswith(pref_loose) and b.endswith(".blueprint") and not b.endswith("_s.blueprint"))
                if matches_l:
                    return matches_l[0]
    dflt = default_hat_blueprint(cid)
    return (dflt + ".blueprint") if dflt else ""


def _comp40_intl_resolve(class_id: int, weapon_bp, helm_bp, hide_hat, equipped_costume: str | None = None):
    """解析出 (skel, weapon_bp, dual_wield, parts, helm, vfx_r, vfx_l)。"""
    prof = CLASS_PROFILES.get(int(class_id)) or CLASS_PROFILES[1]
    app = load_class_appearances().get(int(class_id), {})
    skel = prof["skeleton"]
    skel = skel.encode("ascii", "ignore") if isinstance(skel, str) else bytes(skel)
    if not weapon_bp:
        weapon_bp = str(app.get("weapon_bp") or prof.get("weapon_bp", "equipment_weapon_pistol_001.blueprint"))
    weapon_bp = _resolve_client461_blueprint(str(weapon_bp))
    dual_wield = bool(app.get("dual_wield", prof.get("dual_wield", False)))
    skin_name = str(equipped_costume or prof.get("skin") or "").strip()
    parts = list(_load_client461_skin_parts(skin_name)) if skin_name else []
    if not parts:
        parts = [
            (_resolve_client461_blueprint(str(p[0] or "")), str(p[1] or ""), str(p[2]) if len(p) > 2 else "")
            for p in (app.get("parts") or ())
        ]

    parsed = _comp40_native()
    native_slots = parsed[1] if parsed else {}
    native_weapon = _parse_attachment(native_slots.get(0, b""))[0]
    same_weapon = bool(native_weapon) and weapon_bp == native_weapon
    vfx_r = _parse_attachment(native_slots.get(1, b""))[2] if same_weapon else ""
    vfx_l = _parse_attachment(native_slots.get(3, b""))[2] if same_weapon else ""

    helm = str(helm_bp or "").strip()
    if hide_hat or not helm or "hide_hat" in helm.lower():
        # 未装备帽子或勾选隐藏帽子 → 补该职业的默认 lvl1 头盔/发型（否则 hat 槽为空，
        # 客户端只剩白方块占位头）。见 default_hat_blueprint() 的说明。
        helm = ""
        dflt = default_hat_blueprint(class_id)
        if dflt:
            helm = dflt + ".blueprint"
    if helm:
        helm = _resolve_client461_blueprint(helm)
    return skel, weapon_bp, dual_wield, parts, helm, vfx_r, vfx_l


def _is_valid_461_blueprint(mesh: str) -> bool:
    ml = str(mesh or "").strip().lower()
    if not ml:
        return False
    bp_map, exact_bps = _load_client461_blueprint_path_map()
    if exact_bps:
        return (
            ml in exact_bps
            or (ml + ".blueprint") in exact_bps
            or ml in bp_map
            or (ml + ".blueprint") in bp_map
        )
    idx = _blueprint_index_low()
    return (not idx) or (ml.encode("ascii", "ignore") in idx)


CLASS_WEAPON_MOUNTS: dict[int, list[tuple[str, str, int]]] = {
    0:  [("AP_r_prop", "AP_r_prop", 0x00)],
    1:  [("prop_r_JNT", "VFX_weapon_r", 0x00), ("prop_l_JNT", "VFX_weapon_l", 0x06)],
    2:  [("prop_r_JNT", "prop_r_JNT", 0x00)],
    3:  [("prop_r_JNT", "prop_r_JNT", 0x00)],
    4:  [("prop_r_JNT", "prop_r_JNT", 0x00)],
    5:  [("prop_r_JNT", "prop_r_JNT", 0x00), ("prop_l_JNT", "prop_l_JNT", 0x06)],
    6:  [("prop_r_JNT", "prop_r_JNT", 0x00)],
    7:  [("AP_bow_up", "VFX_weapon_l", 0x02), ("AP_bow_lo", "", 0x04)],
    8:  [("prop_r_JNT", "VFX_weapon_r", 0x00)],
    9:  [("AP_bow_up", "VFX_weapon_l", 0x02), ("AP_bow_lo", "", 0x04)],
    10: [("prop_r_JNT", "prop_r_JNT", 0x00)],
    11: [("prop_r_JNT", "prop_r_JNT", 0x00)],
    12: [("prop_r_JNT", "prop_r_JNT", 0x00)],
    13: [("prop_r_JNT", "prop_r_JNT", 0x00)],
    14: [("prop_l_JNT", "VFX_weapon_l", 0x00)],
    15: [("prop_r_JNT", "prop_r_JNT", 0x00), ("prop_l_JNT", "prop_l_JNT", 0x06)],
    16: [("prop_r_JNT", "prop_r_JNT", 0x00)],
    17: [("prop_r_JNT", "prop_r_JNT_90", 0x18), ("prop_r_JNT2", "", 0x1A)],
}


def _get_class_weapon_mounts(class_id: int, weapon_bp: str) -> list[tuple[str, str, int]]:
    cid = int(class_id)
    if cid == 9:
        if "bow" in str(weapon_bp or "").lower():
            return [("AP_bow_up", "VFX_weapon_l", 0x02), ("AP_bow_lo", "", 0x04)]
        return [("prop_r_JNT", "prop_r_JNT", 0x00)]
    return list(CLASS_WEAPON_MOUNTS.get(cid, [("prop_r_JNT", "prop_r_JNT", 0x00)]))


def _comp40_intl_entries(
    class_id: int,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    equipped_costume: str | None = None,
) -> tuple[bytes, list[tuple[str, str, str, float | None, int]]]:
    """461 CID=40 的条目表，顺序与真机抓包一致：hat → face → 武器 → 部件。

    真机 7 个职业 241 个槽位逐字节核对：只有 `08 mesh / 18 ap / 28 vfx / 34 float / 40 flag`
    五个字段，空槽**不写 body**（只写 tag），所以这里只产出真正有内容的条目。
    """
    skel, weapon_bp, _dual_wield, parts, helm, vfx_r, vfx_l = _comp40_intl_resolve(
        class_id, weapon_bp, helm_bp, hide_hat, equipped_costume=equipped_costume
    )
    hat_off = 0.5
    entries: list[tuple[str, str, str, float | None, int]] = []
    if helm and _is_valid_461_blueprint(helm):
        entries.append((helm, "AP_hat", "", hat_off, 0))
        face_res = _resolve_client461_blueprint(str(face_bp or "").strip()) if face_bp else ""
        if face_res and _is_valid_461_blueprint(face_res):
            entries.append((face_res, "AP_face", "", hat_off, 0))
        elif _comp40_hide_face():
            entries.append(("hide_face.blueprint", "AP_face", "", hat_off, 0))
    elif face_bp:
        face_res = _resolve_client461_blueprint(str(face_bp).strip())
        if face_res and _is_valid_461_blueprint(face_res):
            entries.append((face_res, "AP_face", "", hat_off, 0))
    if not hide_weapons and str(weapon_bp or "").strip() and _is_valid_461_blueprint(str(weapon_bp)):
        for idx_m, (w_ap, w_vfx_ap, w_flag) in enumerate(_get_class_weapon_mounts(class_id, str(weapon_bp))):
            entries.append((str(weapon_bp), w_ap, "", None, w_flag))
            if idx_m == 0 and w_vfx_ap and str(vfx_r or "").strip():
                entries.append(("", w_vfx_ap, str(vfx_r), None, 0))
            if idx_m == 1 and w_vfx_ap and str(vfx_l or "").strip():
                entries.append(("", w_vfx_ap, str(vfx_l), None, 0))
    for part in parts:
        mesh, ap = _resolve_client461_blueprint(str(part[0] or "")), str(part[1] or "")
        vfx = str(part[2]) if len(part) > 2 and part[2] else ""
        if not mesh.strip():
            continue
        if not _is_valid_461_blueprint(mesh):
            _MISSING_MESH_SEEN.add(mesh)
            continue
        entries.append((mesh, ap, vfx, None, 0))
    return skel, entries


def _comp40_hide_face() -> bool:
    """是否额外挂 `hide_face.blueprint @ AP_face`。

    默认**关**：真机 7 个职业里只有 2 个带 AP_face（冒险者是猫帽 hide_face、
    亡魂骑士是 crafted_face_physical），其余 5 个整头头盔都没有——头盔网格本身
    就盖住了默认方块脸。默认职业头盔都是整头式，多发一条反而可能把露脸款式的
    脸抹掉。需要时设 TROVE_COMP40_HIDEFACE=1。
    """
    return os.environ.get("TROVE_COMP40_HIDEFACE", "0") == "1"


def _comp40_intl_base(prev_keys, next_key) -> int:
    """461 的槽 key 是**逐次切职递减分配**的（真机：0..15 → 16..43 → 80..103 …），
    每次切换都要落到全新的 key 段，旧的 key 用墓碑删掉。"""
    base = int(next_key) if next_key else COMP40_INTL_SLOT_BASE
    if prev_keys:
        base = max(base, max(int(k) for k in prev_keys) + 1)
    return max(base, COMP40_INTL_SLOT_BASE)


def _comp40_intl_emit(skel: bytes, entries, keys, prev_keys) -> bytes:
    out = bytearray(b"\x08" + pc.uleb_enc(len(skel)) + skel)
    # count = **有 body 的条目数**（不含墓碑）
    out += b"\xce\x01\xae" + pc.uleb_enc(len(entries))
    for k in (prev_keys or ()):
        out += pc.uleb_enc((int(k) << 4) | 6)          # 6 = 删除该 key
    for key, (mesh, ap, vfx, off, pflag) in zip(keys, entries):
        out += pc.uleb_enc((int(key) << 4) | 2) + _encode_attachment_body_intl(
            mesh, ap, vfx, off, part_flag=pflag
        )
    out += _COMP40_INTL_TAIL
    return bytes(out)


def build_comp40_full_ex(
    class_id: int,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    prev_keys: list[int] | tuple[int, ...] | None = None,
    next_key: int | None = None,
    equipped_costume: str | None = None,
) -> tuple[bytes, list[int], int]:
    """Build a complete CID=40 body-part map → (payload, keys, next_key).

    461 模式（默认）按真机抓包格式输出：
        `08 <skel> ce 01 ae <n> { (旧key<<4)|6 } { (新key<<4)|2 + body } 08 1e`
    其中 n = 有 body 的条目数；旧 key 段是墓碑（删除上一次切职的附件），
    新 key 段从 next_key 起单调分配。

    `prev_keys`/`next_key` 都不传时使用进程级追踪器（初始 LocalPlayer 的 40 由
    spawn 包建立，切职必须把那一批 key 全部墓碑掉，否则旧职业的部件会残留在身上）。

    1044 模式保留原「20 固定槽」布局（slot 0..4 固定 + 5.. 部件）。
    """
    if comp40_is_intl():
        skel, entries = _comp40_intl_entries(
            class_id, weapon_bp=weapon_bp, helm_bp=helm_bp, face_bp=face_bp,
            hide_weapons=hide_weapons, hide_hat=hide_hat, equipped_costume=equipped_costume,
        )
        if prev_keys is None and next_key is None:
            prev_keys = [int(k) for k in _C40_INTL_TRACKER["keys"]]
            next_key = int(_C40_INTL_TRACKER["next_key"])
        if not entries:
            # 如果没有额外部件，仍必须下发骨架与墓碑，清除旧职业的装备挂点，防止骨骼越界闪退
            base = _comp40_intl_base(prev_keys, next_key)
            data = _comp40_intl_emit(skel, [], [], prev_keys)
            _C40_INTL_TRACKER["keys"] = []
            _C40_INTL_TRACKER["next_key"] = base
            return data, [], base
        base = _comp40_intl_base(prev_keys, next_key)
        keys = list(range(base, base + len(entries)))
        data = _comp40_intl_emit(skel, entries, keys, prev_keys)
        _C40_INTL_TRACKER["keys"] = keys
        _C40_INTL_TRACKER["next_key"] = base + len(entries)
        return data, keys, base + len(entries)

    return _build_comp40_full_spawn_wire(
        class_id,
        weapon_bp=weapon_bp,
        helm_bp=helm_bp,
        face_bp=face_bp,
        hide_weapons=hide_weapons,
        hide_hat=hide_hat,
        filter_461_missing=False,
        equipped_costume=equipped_costume,
    )


def _cn1044_clean_body_parts(
    class_id: int,
    equipped_costume: str | None = None,
) -> list[tuple[str, str, str]]:
    """Return validated bare-mesh `(mesh, ap, vfx)` body parts for CN 1.0.1044 `CID=40`."""
    parts: list = []
    if str(equipped_costume or "").strip():
        parts = list(_load_cn1044_skin_parts(str(equipped_costume)))
    if not parts:
        app = load_class_appearances().get(int(class_id), {})
        parts = list(app.get("parts") or ())
    clean: list[tuple[str, str, str]] = []
    for part in parts:
        mesh = str(part[0] or "").strip()
        ap = str(part[1] or "").strip()
        vfx = str(part[2]) if len(part) > 2 else ""
        if mesh.lower().startswith("c_p_") and mesh.lower().endswith(".blueprint"):
            mesh = mesh[:-10]
        if (mesh or vfx) and ap and (not mesh or is_cn1044_valid_blueprint(mesh)):
            clean.append((mesh, ap, vfx))
    return clean


def _build_comp40_full_spawn_wire(
    class_id: int,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    filter_461_missing: bool = False,
    equipped_costume: str | None = None,
) -> tuple[bytes, list[int], int]:
    """Build FULL-format CID=40 (`08 <skel> ce 01 ae <n> 00 ... 08 34 abaaaa3d 40 00 1e`) for LocalPlayer spawn & CN 1044."""
    if filter_461_missing:
        skel, entries = _comp40_intl_entries(
            class_id,
            weapon_bp=weapon_bp,
            helm_bp=helm_bp,
            face_bp=face_bp,
            hide_weapons=hide_weapons,
            hide_hat=hide_hat,
            equipped_costume=equipped_costume,
        )
        parsed = _comp40_native()
        tail = parsed[2] if parsed else _COMP40_TAIL
        out = bytearray(b"\x08" + pc.uleb_enc(len(skel)) + skel)
        out += b"\xce\x01\xae" + pc.uleb_enc(len(entries)) + b"\x00"
        for i, (mesh, ap, vfx, off, pflag) in enumerate(entries):
            out += pc.uleb_enc((i << 4) | 2) + _encode_attachment_body(
                mesh, ap, vfx, offset=off, part_flag=pflag
            )
        out += tail
        return bytes(out), list(range(len(entries))), len(entries)

    prof = CLASS_PROFILES.get(int(class_id)) or CLASS_PROFILES[1]
    app = load_class_appearances().get(int(class_id), {})
    raw_skel = prof["skeleton"]
    skel = raw_skel.encode("ascii", "ignore") if isinstance(raw_skel, str) else bytes(raw_skel)
    if not weapon_bp or not is_cn1044_valid_blueprint(str(weapon_bp)):
        weapon_bp = str(app.get("weapon_bp") or prof.get("weapon_bp", "equipment_weapon_pistol_001.blueprint"))
        if not is_cn1044_valid_blueprint(weapon_bp):
            weapon_bp = str(prof.get("weapon_bp", "equipment_weapon_pistol_001.blueprint"))
    dual_wield = bool(app.get("dual_wield", prof.get("dual_wield", False)))
    clean_parts = _cn1044_clean_body_parts(class_id, equipped_costume=equipped_costume)

    parsed = _comp40_native()
    native_slots = parsed[1] if parsed else {}
    tail = parsed[2] if parsed else _COMP40_TAIL
    native_weapon = _parse_attachment(native_slots.get(0, b""))[0]
    same_weapon = bool(native_weapon) and weapon_bp == native_weapon
    vfx_r = _parse_attachment(native_slots.get(1, b""))[2] if same_weapon else ""
    vfx_l = _parse_attachment(native_slots.get(3, b""))[2] if same_weapon else ""

    enc = _encode_attachment_body

    helm = str(helm_bp or "").strip()
    hide_hat_flag = bool(hide_hat) or ("hide_hat" in helm.lower())
    if hide_hat_flag:
        helm = ""
    elif not helm or not is_cn1044_valid_blueprint(helm):
        helm = resolve_cn1044_costume_helm(class_id, equipped_costume)
    face = str(face_bp or "").strip()
    if not face or "hide_face" in face.lower() or not is_cn1044_valid_blueprint(face):
        face = ""

    skin_name_hs = _normalize_skin_name(equipped_costume) or _normalize_skin_name(str(prof.get("skin", "") or ""))
    head_scale = float(_load_cn1044_skin_meta(skin_name_hs).get("head_scale", 0.5) or 0.5)
    if head_scale < 0.48 or head_scale > 0.62:
        head_scale = 0.5

    slot_count = max(_COMP40_SLOT_COUNT, 5 + len(clean_parts) + (1 if face else 0))

    empty = enc("", "", "")
    slots: dict = {i: empty for i in range(slot_count)}
    if not hide_weapons:
        slots[0] = enc(weapon_bp, _comp40_native_ap(native_slots, 0, "prop_r_JNT"), "")
        slots[1] = enc("", _comp40_native_ap(native_slots, 1, "VFX_weapon_r"), vfx_r)
        if dual_wield:
            slots[2] = enc(weapon_bp, _comp40_native_ap(native_slots, 2, "prop_l_JNT"), "")
            slots[3] = enc("", _comp40_native_ap(native_slots, 3, "VFX_weapon_l"), vfx_l)
    if helm:
        slots[4] = enc(helm, _comp40_native_ap(native_slots, 4, "AP_hat"), "", offset=head_scale)
    for pidx, (mesh, ap, vfx) in enumerate(clean_parts):
        part_scale = head_scale if ap in ("AP_head", "AP_hair", "AP_hat", "AP_face") else 1.0
        slots[5 + pidx] = enc(mesh, ap, vfx, offset=part_scale)
    if face:
        slots[5 + len(clean_parts)] = enc(face, "AP_face", "", offset=head_scale)

    out = bytearray(b"\x08" + pc.uleb_enc(len(skel)) + skel)
    out += b"\xce\x01\xae" + pc.uleb_enc(slot_count) + b"\x00"
    for i in range(slot_count):
        out += pc.uleb_enc((i << 4) | 2) + slots[i]
    out += tail
    return bytes(out), list(range(slot_count)), slot_count


def build_comp40_full(
    class_id: int,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    prev_keys: list[int] | tuple[int, ...] | None = None,
    next_key: int | None = None,
    equipped_costume: str | None = None,
) -> bytes:
    """CID=40 payload（见 `build_comp40_full_ex`）。"""
    return build_comp40_full_ex(
        class_id, weapon_bp=weapon_bp, helm_bp=helm_bp, face_bp=face_bp,
        hide_weapons=hide_weapons, hide_hat=hide_hat,
        prev_keys=prev_keys, next_key=next_key, equipped_costume=equipped_costume,
    )[0]


def comp40_slot_count(
    class_id: int,
    helm_bp: str = "",
    hide_hat: bool = False,
    weapon_bp: str | None = None,
    hide_weapons: bool = False,
    equipped_costume: str | None = None,
) -> int:
    """`build_comp40_full` 会写多少**条目**（461 模式含 hat/face/武器）。

    切职时要用它算 key 区间，和 build_comp40_full 必须严格一致。"""
    if comp40_is_intl():
        _skel, entries = _comp40_intl_entries(
            class_id, weapon_bp=weapon_bp, helm_bp=helm_bp,
            hide_weapons=hide_weapons, hide_hat=hide_hat, equipped_costume=equipped_costume,
        )
        return len(entries)
    return max(_COMP40_SLOT_COUNT, 5 + len(_cn1044_clean_body_parts(class_id, equipped_costume=equipped_costume)))


def build_comp40_class_delta(
    class_id: int,
    prev_keys: list[int] | tuple[int, ...] | None = None,
    next_key: int | None = None,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    equipped_costume: str | None = None,
) -> tuple[bytes, list[int], int]:
    """Class-switch CID=40 payload: 完整槽表 + 上一次 key 段的墓碑。

    `prev_keys`/`next_key` 不传时自动用进程级追踪器（推荐：spawn 建立、
    每次切职递增，旧 key 自动墓碑）。
    """
    return build_comp40_full_ex(
        class_id,
        weapon_bp=weapon_bp,
        helm_bp=helm_bp,
        face_bp=face_bp,
        hide_weapons=hide_weapons,
        hide_hat=hide_hat,
        prev_keys=prev_keys,
        next_key=next_key,
        equipped_costume=equipped_costume,
    )


def build_comp40_spawn(
    class_id: int,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_hat: bool = False,
    equipped_costume: str | None = None,
) -> bytes:
    """CID=40 payload for the initial LocalPlayer spawn (always FULL format `ce 01 ae <n> 00 ...`)."""
    if comp40_is_intl():
        data, keys, next_k = _build_comp40_full_spawn_wire(
            class_id,
            weapon_bp=weapon_bp,
            helm_bp=helm_bp,
            face_bp=face_bp,
            hide_hat=hide_hat,
            filter_461_missing=True,
            equipped_costume=equipped_costume,
        )
        _C40_INTL_TRACKER["keys"] = list(keys)
        _C40_INTL_TRACKER["next_key"] = max(int(next_k), COMP40_INTL_SLOT_BASE)
        return data
    return _build_comp40_full_spawn_wire(
        class_id, weapon_bp=weapon_bp, helm_bp=helm_bp,
        face_bp=face_bp, hide_hat=hide_hat, filter_461_missing=False,
        equipped_costume=equipped_costume,
    )[0]


def build_comp40_class(
    class_id: int,
    prev_keys: list[int] | tuple[int, ...] | None = None,
    next_key: int = 20,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
) -> bytes:
    """Build CID=40 delta bytes (convenience wrapper over `build_comp40_class_delta`)."""
    data, _, _ = build_comp40_class_delta(
        class_id,
        prev_keys=prev_keys,
        next_key=next_key,
        weapon_bp=weapon_bp,
        helm_bp=helm_bp,
        face_bp=face_bp,
    )
    return data


def build_comp188_class(class_id: int, equipped_costume: str | None = None) -> bytes:
    """Build native CID=188 costume-override payload (`fid=1` body parts, `fid=2` head scale, `fid=3` skin VFX)."""
    if comp40_is_intl():
        return empty_comp188()
    cid = int(class_id)
    prof = CLASS_PROFILES.get(cid) or CLASS_PROFILES.get(_CN1044_SKILL_CLASS_FALLBACK.get(cid, 1)) or CLASS_PROFILES[1]
    cands: list[str] = []
    sk_eq = _normalize_skin_name(equipped_costume)
    if sk_eq:
        cands.append(sk_eq)
    sk_base = _normalize_skin_name(str(prof.get("skin") or ""))
    if sk_base:
        cands.append(sk_base)
        if sk_base.endswith("_lvl1"):
            cands.append(sk_base[:-5] + "_moonsilver")
    chosen_meta = None
    for cand in cands:
        meta = _load_cn1044_skin_meta(cand)
        if meta.get("parts"):
            chosen_meta = meta
            break
    if not chosen_meta:
        return empty_comp188()
    parts = list(chosen_meta["parts"])
    out = bytearray(b"\xbe\x01\xae" + pc.uleb_enc(len(parts)) + b"\x00")
    for idx_p, (mesh, ap, vfx) in enumerate(parts):
        out += pc.uleb_enc((idx_p << 4) | 4) + _encode_attachment_body(mesh, ap, vfx, offset=1.0)
    out += b"\x08"
    hs_val = float(chosen_meta.get("head_scale", 0.5) or 0.5)
    if hs_val < 0.48 or hs_val > 0.62:
        hs_val = 0.5
    out += b"\x24" + struct.pack("<f", hs_val)
    vfx_bytes = bytes(chosen_meta.get("vfx_bytes") or b"")
    if vfx_bytes.startswith(b"\xae\x03"):
        out += vfx_bytes
    out += _COMP188_TAIL
    return bytes(out)


def _split_comp214(raw: bytes) -> tuple[list[str], bytes] | None:
    """Split native CID=214 into (costume slots, raw remainder) supporting 15-slot (`be 01 f8 01 00`) and 18-slot (`be 01 a8 02 00`)."""
    if not raw.startswith(b"\xbe\x01"):
        return None
    slots: list[str] = []
    try:
        cnt, _ew, pos = _twn_read_tag(raw, 2)
        if raw[pos:pos + 1] != b"\x00":
            return None
        pos += 1
        for _ in range(cnt):
            _tag, pos = pc.uleb_dec(raw, pos)
            ln, pos = pc.uleb_dec(raw, pos)
            slots.append(raw[pos:pos + ln].decode("ascii", "ignore"))
            pos += ln
    except Exception:
        return None
    return slots, raw[pos:]


def build_comp214_class(
    class_id: int,
    costume: str | None = None,
    equipped_collections: dict | None = None,
) -> bytes:
    """CID=214 costume payload: CN 1.0.1044 18-slot table (`fid=1`) with bare skin names."""
    prof = CLASS_PROFILES.get(int(class_id)) or CLASS_PROFILES[1]
    raw = load_base_lp_components().get(214, b"")
    split = _split_comp214(raw)
    cls = max(0, min(_CN1044_MAX_CLASSES - 1, int(class_id)))
    costume_s = _normalize_skin_name(costume)
    skin = costume_s if costume_s else _normalize_skin_name(str(prof.get("skin", "") or ""))
    if not split:
        slots = [""] * _CN1044_MAX_CLASSES
        tail = b"\x08\x1e"
    else:
        slots, tail = split
        slots = (list(slots[:_CN1044_MAX_CLASSES]) + [""] * _CN1044_MAX_CLASSES)[:_CN1044_MAX_CLASSES]
    for ci in range(_CN1044_MAX_CLASSES):
        if ci in CLASS_PROFILES and not str(slots[ci] or "").strip():
            slots[ci] = _normalize_skin_name(str(CLASS_PROFILES[ci].get("skin", "") or ""))
        elif slots[ci]:
            slots[ci] = _normalize_skin_name(slots[ci])
    if isinstance(equipped_collections, dict):
        for k, v in equipped_collections.items():
            if str(k).isdigit() and isinstance(v, dict):
                ci = int(k)
                if 0 <= ci < _CN1044_MAX_CLASSES:
                    c_skin = _normalize_skin_name(str(v.get("costume") or ""))
                    if c_skin:
                        slots[ci] = c_skin
                    elif ci in CLASS_PROFILES and not slots[ci]:
                        slots[ci] = _normalize_skin_name(str(CLASS_PROFILES[ci].get("skin", "") or ""))
    if skin:
        slots[cls] = skin
    out = bytearray(b"\xbe\x01" + _twn_encode_tag(_CN1044_MAX_CLASSES, 4) + b"\x00")
    for i, val in enumerate(slots):
        vb = val.encode("ascii", "ignore")
        out += pc.uleb_enc((i << 4) | 4) + pc.uleb_enc(len(vb)) + vb
    out += tail if tail else b"\x08\x1e"
    return bytes(out)


_COMP110_LAYOUT_CACHE: dict[tuple[int, int], dict] = {}


_C110_NAME_RE = re.compile(rb"[A-Za-z0-9_.\-/]+")


def _scan_comp110_structs(c110: bytes) -> list[tuple[int, int]]:
    """Locate every appearance struct inside native CID=110.

    Each struct is `08 <len> head 18 <len> hair 28 <len> eyes 34 <4B> 44 <4B>
    78 <len> name 80 01 <flag> 1e`; the closing `80 01 xx 1e` marker lets us slice
    it exactly.

    ⚠ The head blueprint is **not always** a `C_P_*` mesh: class 12 (spirit_tank)
    ships the placeholder `empty` head / `C_P_hair_bald` / name `Headless`.  An
    earlier version only accepted `C_P_` heads, so that slot was skipped and every
    class index >= 12 shifted one slot early (class 17 fell back to the active
    struct).  Accept any printable prefab-looking token instead.
    """
    out: list[tuple[int, int]] = []
    n = len(c110)
    i = 0
    while i < n - 8:
        if c110[i] == 0x08:
            ln = c110[i + 1]
            if 1 <= ln < 0x60:
                name = c110[i + 2:i + 2 + ln]
                if len(name) == ln and _C110_NAME_RE.fullmatch(name):
                    j = c110.find(b"\x80\x01", i + 2 + ln)
                    if j > 0 and j + 4 <= n and c110[j + 3] == 0x1E:
                        out.append((i, j + 4))
                        i = j + 4
                        continue
        i += 1
    return out


def _comp110_layout(c110: bytes) -> dict | None:
    """Split native CID=110 into (map structs, active-appearance struct, trailing fields)."""
    key = (len(c110), hash(c110))
    hit = _COMP110_LAYOUT_CACHE.get(key)
    if hit is not None:
        return hit
    structs = _scan_comp110_structs(c110)
    if len(structs) < 2:
        return None
    cur_start, cur_end = structs[-1]
    marker_start = cur_start - 3 if c110[max(0, cur_start - 3):cur_start] == b"\x08\xae\x06" else cur_start
    layout = {
        "structs": structs[:-1],
        "cur": (cur_start, cur_end),
        "marker": c110[marker_start:cur_start],
    }
    _COMP110_LAYOUT_CACHE[key] = layout
    return layout


def _set_leb_field(buf: bytes, tag: bytes, value: int) -> bytes:
    """Replace the ULEB payload that follows `tag` (used for 70 <zz class> / a0 01 <flag>)."""
    i = buf.find(tag)
    if i < 0:
        return buf
    p = i + len(tag)
    try:
        _, q = pc.uleb_dec(buf, p)
    except Exception:
        return buf
    return buf[:p] + pc.uleb_enc(int(value)) + buf[q:]


def _set_str_field(buf: bytes, tag: bytes, text: str) -> bytes:
    """Replace the length-prefixed string payload that follows `tag` (88 01 <helm>)."""
    i = buf.find(tag)
    if i < 0:
        return buf
    p = i + len(tag)
    try:
        ln, q = pc.uleb_dec(buf, p)
    except Exception:
        return buf
    body = str(text or "").encode("ascii", "ignore")
    return buf[:p] + pc.uleb_enc(len(body)) + body + buf[q + ln:]


def _sanitize_comp110_headless(c110: bytes) -> bytes:
    """Replace any Headless/empty placeholder slots (e.g. slot 12) with a valid human head struct."""
    structs = _scan_comp110_structs(c110)
    if len(structs) < 2:
        return c110
    fallback = None
    for s, e in structs[:-1]:
        chunk = c110[s:e]
        if not chunk.startswith(b"\x08\x05empty") and b"Headless" not in chunk:
            fallback = chunk
            break
    if not fallback:
        return c110
    out = bytearray(c110)
    for s, e in reversed(structs):
        chunk = c110[s:e]
        if chunk.startswith(b"\x08\x05empty") or b"Headless" in chunk:
            out[s:e] = fallback
    return bytes(out)


def _comp110_rewrite_tail(
    c110: bytes,
    cur_end: int,
    cls: int,
    helm_blueprint: str | None,
    face_blueprint: str | None = None,
    hide_hat: bool = False,
) -> bytes:
    """Rewrite trailing CID=110 fields: active class slot (70), hat (88 01), face (98 01), head flag (a0 01)."""
    suffix = c110[cur_end:]
    suffix = _set_leb_field(suffix, b"\x70", pc.zz_enc(cls))
    eff_helm = "" if hide_hat else str(helm_blueprint or "").strip()
    if helm_blueprint is not None or hide_hat:
        suffix = _set_str_field(suffix, b"\x88\x01", eff_helm)
    if face_blueprint is not None:
        suffix = _set_str_field(suffix, b"\x98\x01", str(face_blueprint or "").strip())
    suffix = _set_leb_field(suffix, b"\xa0\x01", 1)
    return suffix


def _comp110_pieces(
    target_cls: int,
    helm_blueprint: str | None,
    face_blueprint: str | None = None,
) -> tuple[bytes, bytes] | None:
    """Return (active-struct, trailing fields) for `target_cls` taken from the native component."""
    c110 = load_base_lp_components().get(110, b"")
    layout = _comp110_layout(c110) if c110 else None
    if not layout:
        return None
    cls = max(0, int(target_cls))
    structs = layout["structs"]
    cur_start, cur_end = layout["cur"]
    struct_k = c110[structs[cls][0]:structs[cls][1]] if cls < len(structs) else c110[cur_start:cur_end]
    if struct_k.startswith(b"\x08\x05empty") or b"Headless" in struct_k:
        struct_k = c110[structs[0][0]:structs[0][1]]
    return struct_k, _comp110_rewrite_tail(c110, cur_end, cls, helm_blueprint, face_blueprint=face_blueprint)


def _calc_comp110_entry_vis_bits(
    helm_blueprint: str | None,
    face_blueprint: str | None = None,
    hide_hat: bool = False,
) -> int:
    """Compute per-race CID=110 entry 0x80_01 visibility bitmask (`0x01`=hide_head, `0x02`=hide_hair, `0x04`=hide_face)."""
    hb = str(helm_blueprint or "").strip().lower()
    fb = str(face_blueprint or "").strip().lower()
    if hide_hat or not hb or "hide_hat" in hb:
        vis = 0x00
    elif "equipment_helm_" in hb or "_helm_" in hb:
        # Full closed helm must hide BOTH head and hair so wide racial heads (e.g. Lunar Lancer fox) never clip through.
        vis = 0x03
    else:
        vis = 0x02
    if fb and "hide_face" not in fb:
        vis |= 0x04
    return vis


def _resolve_cn1044_head_scale(class_id: int, equipped_costume: str | None = None) -> float:
    """Resolve matching head scale [0.48..0.62] from active skin/class metadata (default 0.5)."""
    cid = int(class_id)
    prof = CLASS_PROFILES.get(cid) or CLASS_PROFILES.get(_CN1044_SKILL_CLASS_FALLBACK.get(cid, 1)) or CLASS_PROFILES[1]
    cands: list[str] = []
    sk_eq = _normalize_skin_name(equipped_costume)
    if sk_eq:
        cands.append(sk_eq)
    sk_base = _normalize_skin_name(str(prof.get("skin") or ""))
    if sk_base:
        cands.append(sk_base)
        if sk_base.endswith("_lvl1"):
            cands.append(sk_base[:-5] + "_moonsilver")
    for cand in cands:
        meta = _load_cn1044_skin_meta(cand)
        if meta.get("parts"):
            hs_val = float(meta.get("head_scale", 0.5) or 0.5)
            if 0.48 <= hs_val <= 0.62:
                return hs_val
            return 0.5
    return 0.5


def _comp110_calc_cn_flags(
    helm_blueprint: str | None,
    face_blueprint: str | None = None,
    hide_hat: bool = False,
) -> int:
    """Compute zigzag-encoded CID=110 fid=0 visibility bitmask (`zz_enc(mask)`: 1=open_hat, 2=closed_helm, 4=face)."""
    hb = str(helm_blueprint or "").strip().lower()
    fb = str(face_blueprint or "").strip().lower()
    mask = 0
    if not hide_hat and hb and "hide_hat" not in hb:
        mask |= 2 if ("equipment_helm_" in hb or "_helm_" in hb) else 1
    if fb and "hide_face" not in fb:
        mask |= 4
    return pc.zz_enc(mask)


def patch_comp110_active_class(
    c110: bytes,
    target_cls: int,
    helm_blueprint: str | None = None,
    face_blueprint: str | None = None,
    hide_hat: bool = False,
    equipped_costume: str | None = None,
) -> bytes:
    """Swap active customization struct and rewrite head scale (`fid=1`) + flags (`fid=0`) of CN1044 CID=110."""
    c110 = _sanitize_comp110_headless(c110)
    layout = _comp110_layout(c110)
    if not layout:
        return c110
    cls = max(0, int(target_cls))
    structs = layout["structs"]
    cur_start, cur_end = layout["cur"]
    struct_k = c110[structs[cls][0]:structs[cls][1]] if cls < len(structs) else c110[cur_start:cur_end]
    if struct_k.startswith(b"\x08\x05empty") or b"Headless" in struct_k:
        struct_k = c110[structs[0][0]:structs[0][1]]
    out = c110[:cur_start] + struct_k + _comp110_rewrite_tail(
        c110, cur_end, cls, helm_blueprint, face_blueprint=face_blueprint, hide_hat=hide_hat
    )
    if out.startswith(b"\x00"):
        try:
            _, pos0 = pc.uleb_dec(out, 1)
            flags = _comp110_calc_cn_flags(helm_blueprint, face_blueprint, hide_hat=hide_hat)
            head_scale = _resolve_cn1044_head_scale(cls, equipped_costume=equipped_costume)
            voxel_scale_bytes = struct.pack("<f", (1.0 / 12.0) * head_scale)
            tail_after_f0 = out[pos0:]
            # Patch fid=1 (0x14 <float32>) right after fid=0 so ComponentDelta never resets head scale to 2.0x (1/12)
            if tail_after_f0.startswith(b"\x14") and len(tail_after_f0) >= 5:
                tail_after_f0 = b"\x14" + voxel_scale_bytes + tail_after_f0[5:]
            out = b"\x00" + pc.uleb_enc(flags) + tail_after_f0
        except Exception:
            pass
    return out


def build_comp110_class(
    class_id: int,
    helm_blueprint: str | None = None,
    face_blueprint: str | None = None,
    hide_hat: bool = False,
    equipped_costume: str | None = None,
) -> bytes:
    """Build full CID=110 payload for a class/style switch."""
    c110 = load_base_lp_components().get(110, b"")
    if not c110:
        return b"\x08\x1e"
    return patch_comp110_active_class(
        c110,
        class_id,
        helm_blueprint=helm_blueprint,
        face_blueprint=face_blueprint,
        hide_hat=hide_hat,
        equipped_costume=equipped_costume,
    )


_BASE_461_COMP110_CACHE: bytes | None = None


def _get_base_461_comp110() -> bytes:
    global _BASE_461_COMP110_CACHE
    if _BASE_461_COMP110_CACHE is not None:
        return _BASE_461_COMP110_CACHE
    pure_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "synth_templates", "pure_captured_lp_131.json")
    raw = b""
    if os.path.isfile(pure_path):
        try:
            obj = json.load(open(pure_path, "r", encoding="utf-8"))
            for c in obj.get("comps") or ():
                if int(c.get("cid", -1)) == 110 and c.get("data_b64"):
                    raw = _b64d(c["data_b64"])
                    break
        except Exception:
            raw = b""
    if not raw:
        raw = load_base_lp_components().get(110, b"")
    _BASE_461_COMP110_CACHE = raw
    return raw


def _resolve_comp110_intl_fields(
    class_id: int,
    helm_blueprint: str = "",
    face_blueprint: str = "",
    hide_hat: bool = False,
) -> tuple[int, int, bytes, bytes]:
    """Resolve (cid_int, flags, helm_bytes, face_bytes) matching 461 CID=110 semantics."""
    cid_int = max(0, int(class_id))
    helm = str(helm_blueprint or "").strip()
    if hide_hat or not helm or "hide_hat" in helm.lower():
        helm = ""
        dflt = default_hat_blueprint(cid_int)
        if dflt:
            helm = dflt + ".blueprint"
    if helm:
        helm = _resolve_client461_blueprint(helm)
        if not _is_valid_461_blueprint(helm):
            helm = ""
    face = _resolve_client461_blueprint(str(face_blueprint or "").strip()) if face_blueprint else ""
    if face and not _is_valid_461_blueprint(face):
        face = ""

    # Official 461 fid=0 bitmask: 0x00=no hat, 0x02=open hat (keep hair/head), 0x04=full helm, |0x08=face mask
    if not helm:
        flags = 0x00
    elif "equipment_helm_" in helm.lower():
        flags = 0x04
    else:
        flags = 0x02
    if face and "hide_face" not in face.lower():
        flags |= 0x08
    return cid_int, flags, helm.encode("ascii", "ignore"), face.encode("ascii", "ignore")


def patch_comp110_intl_461(
    c110_bytes: bytes,
    class_id: int,
    helm_blueprint: str = "",
    face_blueprint: str = "",
    hide_hat: bool = False,
) -> bytes:
    """Patch FULL 461 CID=110 head/hat/face metadata (fid=0/7/8/9) while preserving head meshes & base layout."""
    if not c110_bytes:
        return b"\x08\x1e"
    cid_int, flags, hb, fb = _resolve_comp110_intl_fields(
        class_id, helm_blueprint=helm_blueprint, face_blueprint=face_blueprint, hide_hat=hide_hat
    )
    pos = 0
    n = len(c110_bytes)
    out = bytearray()
    seen: set[int] = set()
    try:
        while pos < n:
            fid, fw, np = _twn_read_tag(c110_bytes, pos)
            if fw == 0x0F:
                break
            ve = _twn_skip_val(c110_bytes, np, fw)
            tag_bytes = c110_bytes[pos:np]
            if fid == 0 and fw == 0:
                out += tag_bytes + pc.uleb_enc(flags)
                seen.add(0)
            elif fid == 7 and fw == 0:
                out += tag_bytes + pc.uleb_enc(pc.zz_enc(cid_int))
                seen.add(7)
            elif fid == 8 and fw == 4:
                out += tag_bytes + pc.uleb_enc(len(hb)) + hb
                seen.add(8)
            elif fid == 9 and fw == 4:
                out += tag_bytes + pc.uleb_enc(len(fb)) + fb
                seen.add(9)
            else:
                out += c110_bytes[pos:ve]
            pos = ve
        out += c110_bytes[pos:] if pos < n else b"\x1e"
        if not out or out[-1] != 0x1E:
            out.append(0x1E)
        return bytes(out)
    except Exception:
        return c110_bytes


def build_comp110_intl_461(
    class_id: int,
    helm_blueprint: str = "",
    face_blueprint: str = "",
    hide_hat: bool = False,
) -> bytes:
    """Build exact 461 compact CID=110 delta (`00 <flags> 70 <zz_cls> 88 01 <hb> 98 01 <fb> 1e`)."""
    cid_int, flags, hb, fb = _resolve_comp110_intl_fields(
        class_id, helm_blueprint=helm_blueprint, face_blueprint=face_blueprint, hide_hat=hide_hat
    )
    return (
        b"\x00" + pc.uleb_enc(flags)
        + b"\x70" + pc.uleb_enc(pc.zz_enc(cid_int))
        + b"\x88\x01" + pc.uleb_enc(len(hb)) + hb
        + b"\x98\x01" + pc.uleb_enc(len(fb)) + fb
        + b"\x1e"
    )


_COMP202_SLOTS_CACHE: dict[int, bytes] | None = None


def _get_native_comp202_slots() -> dict[int, bytes]:
    global _COMP202_SLOTS_CACHE
    if _COMP202_SLOTS_CACHE is not None:
        return _COMP202_SLOTS_CACHE
    c202 = load_base_lp_components().get(202, b"")
    slots: dict[int, bytes] = {}
    if c202.startswith(b"\x3e\xae\x3c\x00"):
        pos = 4
        for _ in range(60):
            try:
                tag, p1 = pc.uleb_dec(c202, pos)
                if p1 >= len(c202) or c202[p1] != 0x5E:
                    break
                ln, p2 = pc.uleb_dec(c202, p1 + 1)
                p_after = p2 + ln
                if c202[p_after:p_after + 3] in (b"\x10\x02\x1e", b"\x10\x00\x1e"):
                    end = p_after + 3
                elif p_after < len(c202) and c202[p_after] == 0x1E:
                    end = p_after + 1
                else:
                    break
                slots[tag >> 4] = c202[p1:end]
                pos = end
            except Exception:
                break
    _COMP202_SLOTS_CACHE = slots
    return slots


def _encode_comp202_ability_slot(class_id: int, idx: int, ability_path: str) -> bytes:
    ab = ability_path.encode("ascii", "ignore")
    uid3 = _det_uid3(f"ab:{int(class_id)}:{idx}:{ability_path}")
    rest = (
        b"\x00" + pc.uleb_enc(len(ab) + 5) + b"\x08" + pc.uleb_enc(len(ab)) + ab + b"\x20\x04\x1e"
        + b"\x62\x04\xe0\x02\x02\x1e\x68\x0b\x00\x02\x10\x00\x20\x02\x30\x00\x40\x00\x1e"
        + b"\xc4\x02\x04\x1e\x00\x26\x1e"
    )
    blob = b"\x01\x01\x36" + uid3 + pc.uleb_enc(len(rest)) + rest
    return b"\x5e" + pc.uleb_enc(len(blob)) + blob + b"\x10\x02\x1e"


def _patch_native_ability_path(slot_bytes: bytes, new_path: str) -> bytes:
    """Point-replace the primary `abilities/...` string inside a native CID=202 slot.

    The native slot embeds the main ability path as `08 <len> <path>` followed by
    a long tail of related bullet/effect prefabs.  Only that first path string and
    its length prefix are swapped; every other byte of the slot (and hence all
    associated config) is preserved verbatim.
    """
    m = re.search(rb"\x08([\x01-\x7f])(abilities/[A-Za-z0-9_/\-]+)", slot_bytes)
    if not m:
        return slot_bytes
    path = str(new_path or "").strip().encode("ascii", "ignore")
    if not path or len(path) > 127:
        return slot_bytes
    return slot_bytes[:m.start()] + b"\x08" + pc.uleb_enc(len(path)) + path + slot_bytes[m.end():]


# CID=202 技能栏：真机抓包证明每个职业都有独立的 202 整包（内部主技能 prefab 路径
# 决定技能栏图标）。9.13/9.15 把 202 永久钉死在枪手原生包，导致切职后图标一直是枪手。
# 这里以 1044 原生枪手 202 为**结构模板**，只把前 5 个技能槽的**主技能入口路径**
# 换成目标职业（路径取自 CLASS_PROFILES.abilities，均为 1044 解包资产里真实存在
# 的 prefab）。关键：换路径会改变字节长度，必须同步重算 `08 <pathlen>` 与外层
# `5e <bloblen>` 两级前缀（9.15 崩溃正是因为漏改 5e）。槽内其余 bullet/effect
# 关联路径保持枪手原样——它们在 1044 客户端一定存在，不会被加载失败。
# revamp 目录是按职业/版本的固有属性：真机只有 gunslinger/shadowhunter/adventurer
# 带 revamp，其余职业（icemage/spirittank/knight/...）不带，据此决定是否保留该段。
_REVAMP_CLASSES = frozenset({"gunslinger", "shadowhunter", "adventurer"})
# 原生 202 模板前 5 槽的真实主技能入口（决定图标的那条路径）
_GUNSLINGER_MAIN_SKILLS = ("basic_shoot", "passive_instant_charge_shot", "charge_shot",
                           "charge_shot_normal", "charge_shot_full_charge")


def _parse_comp202_slots(buf: bytes) -> list[dict]:
    """解析 1044 原生 202: 4B head + N*(tag uleb + 5e + len uleb + blob + tail3) + 08 1e."""
    slots: list[dict] = []
    pos = 4
    while pos < len(buf) - 2:
        try:
            tag, p1 = pc.uleb_dec(buf, pos)
            if buf[p1] != 0x5E:
                break
            ln, p2 = pc.uleb_dec(buf, p1 + 1)
            p3 = p2 + ln
            if buf[p3:p3 + 3] in (b"\x10\x02\x1e", b"\x10\x00\x1e"):
                end = p3 + 3
            else:
                break
            slots.append({"idx": tag >> 4, "tag_start": pos, "p1": p1, "p2": p2,
                          "bloblen": ln, "p3": p3, "end": end, "blob": buf[p2:p3]})
            pos = end
        except (IndexError, EOFError, ValueError):
            break
    return slots


def _patch_comp202_main_path(blob: bytes, tgt_cls: str, main_skill: str) -> tuple[bytes, bool]:
    """只替换槽内第一条主技能路径，同步重算 08 <pathlen>；其余字节原样。"""
    out = bytearray()
    pos = 0
    replaced = False
    while pos < len(blob):
        if blob[pos] == 0x08 and pos + 1 < len(blob):
            try:
                ln, p2 = pc.uleb_dec(blob, pos + 1)
            except (EOFError, ValueError):
                out.append(blob[pos]); pos += 1; continue
            seg = blob[p2:p2 + ln]
            m = re.fullmatch(rb"abilities/gunslinger(/revamp)?/([a-z0-9_]+)", seg)
            if m and len(seg) == ln:
                name = m.group(2).decode("latin1")
                # 第一条枪手技能入口路径 → 换成目标职业主技能；其余 bullet/effect 原样
                if not replaced and name in _GUNSLINGER_MAIN_SKILLS:
                    rev = m.group(1) if tgt_cls in _REVAMP_CLASSES else b""
                    newpath = b"abilities/" + tgt_cls.encode() + rev + b"/" + main_skill.encode("latin1")
                    out += b"\x08" + pc.uleb_enc(len(newpath)) + newpath
                    pos = p2 + ln
                    replaced = True
                    continue
        out.append(blob[pos])
        pos += 1
    return bytes(out), replaced


_INTL202_CACHE: dict[int, bytes] | None = None


def load_intl_class_202() -> dict[int, bytes]:
    """Load 461 international full class-specific CID=202 ComponentDelta blobs.

    Source: data/synth_templates/intl_202_captures.json, extracted byte-for-byte
    from adventure2_live/adventure primary captures. These are complete packages
    (main ability + all matching bullet/effect paths), never partial path swaps.
    """
    global _INTL202_CACHE
    if _INTL202_CACHE is not None:
        return _INTL202_CACHE
    out: dict[int, bytes] = {}
    path = os.path.join(TEMPLATES_DIR, "intl_202_captures.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        for key, rec in (obj.get("classes") or {}).items():
            data = base64.b64decode(rec["data_b64"])
            if len(data) > 10000:
                out[int(key)] = data
    except Exception:
        out = {}
    _INTL202_CACHE = out
    return out


_INTL_SWITCH_CACHE: dict[int, list[tuple[int, bytes]]] | None = None


def load_intl_class_switch_comps() -> dict[int, list[tuple[int, bytes]]]:
    """Load the 461 real class-switch ComponentDelta component sets, verbatim.

    Source: data/synth_templates/intl_class_switch_comps.json — each entry is the
    complete component list a real 461 server sent in one ComponentDelta frame when
    that player switched class (typically 12~15 cids: 202/224/41/40/66/10/110/
    129/214/188/229/7/230/81/1055).

    为什么必须整份照搬：我们自建的 8 组件包（41/40/10/110/188/214/219/202）
    少了 7/66/129/224/229/230，其中 229 是职业专属 VFX、129 是技能树/解锁态、
    7 是账号级玩家档，缺了它们客户端不会刷新模型与技能栏。而且真机 CID=188
    是 2.5~7KB 的外观附件表，我们只发 29B 空表 —— 外观自然不变。

    只用于**入场后的切职增量**；LocalPlayer 出生包仍发原生组件，避免启动即崩。
    """
    global _INTL_SWITCH_CACHE
    if _INTL_SWITCH_CACHE is not None:
        return _INTL_SWITCH_CACHE
    out: dict[int, list[tuple[int, bytes]]] = {}
    path = os.path.join(TEMPLATES_DIR, "intl_class_switch_comps.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            obj = json.load(f)
        for key, rec in (obj.get("classes") or {}).items():
            comps = [(int(c), base64.b64decode(d)) for c, d in (rec.get("comps") or [])]
            if any(c == 202 and len(d) > 10000 for c, d in comps):
                out[int(key)] = comps
    except Exception:
        out = {}
    _INTL_SWITCH_CACHE = out
    return out


_LP202_UTILITY_SLOTS_CACHE: list[bytes] | None = None


def _get_lp202_utility_slots() -> list[bytes]:
    """Extract slots 7..22 (subclass, mount, pet, magrider, flask, wings, boat, sail, fishing, abilities) from LP CID=202."""
    global _LP202_UTILITY_SLOTS_CACHE
    if _LP202_UTILITY_SLOTS_CACHE is not None:
        return _LP202_UTILITY_SLOTS_CACHE
    raw = load_base_lp_components().get(202, b"")
    slots_out: list[bytes] = []
    if raw.startswith(b"\x3e\xae") and len(raw) > 6:
        try:
            _cnt, pos = pc.uleb_dec(raw, 2)
            if pos < len(raw) and raw[pos] == 0x00:
                pos += 1
            while pos < len(raw) - 2 and raw[pos:pos + 2] != b"\x08\x1e":
                tag, pos = pc.uleb_dec(raw, pos)
                idx = tag >> 4
                if raw[pos] != 0x5E:
                    break
                pos += 1
                ulen, pos = pc.uleb_dec(raw, pos)
                blob = raw[pos:pos + ulen]
                pos += ulen
                while pos < len(raw) and raw[pos] != 0x1E:
                    b = raw[pos]
                    pos += 1
                    wt = b & 7
                    if wt == 0:
                        _, pos = pc.uleb_dec(raw, pos)
                    elif wt == 4:
                        pos += 4
                    elif wt == 6:
                        l, pos = pc.uleb_dec(raw, pos)
                        pos += l
                pos += 1
                if idx >= 7 and len(blob) > 2:
                    slots_out.append(blob)
        except Exception:
            pass
    _LP202_UTILITY_SLOTS_CACHE = slots_out
    return _LP202_UTILITY_SLOTS_CACHE


_CLASS_HOTBAR_BINDINGS: dict[int, dict[str, str]] = {
    0: dict(lmb="abilities/knight/basic_melee", rmb="abilities/knight/smash", k1="abilities/knight/charge", k2="abilities/knight/shield_heal", pas="abilities/knight/passive_target_debuff"),
    1: dict(lmb="abilities/gunslinger/revamp/basic_shoot", rmb="abilities/gunslinger/revamp/charge_shot", k1="abilities/gunslinger/revamp/blast_jump", k2="abilities/gunslinger/revamp/fast_attack", pas="abilities/gunslinger/revamp/passive_instant_charge_shot", a18="abilities/gunslinger/revamp/charge_shot_normal", a19="abilities/gunslinger/revamp/charge_shot_full_charge"),
    2: dict(lmb="abilities/trickster/basic_attack", rmb="abilities/trickster/blink", k1="abilities/trickster/glitterbomb", k2="abilities/trickster/summon_turrets", pas="abilities/trickster/passive_attack_swap", a18="abilities/trickster/basic_attack_normal", a19="abilities/trickster/basic_attack_debuffed"),
    3: dict(lmb="abilities/dracolyte/basic_attack", rmb="abilities/dracolyte/dragon", k1="abilities/dracolyte/idol_bomb", k2="abilities/dracolyte/dragonman", pas="abilities/dracolyte/passive_master_buff", a18="abilities/dracolyte/basic_attack_normal", a19="abilities/dracolyte/basic_attack_buffed"),
    4: dict(lmb="abilities/neonninja/basic_attack", rmb="abilities/neonninja/shadow_flip", k1="abilities/neonninja/stasis_blade", k2="abilities/neonninja/mark_for_death", pas="abilities/neonninja/shuriken", a18="abilities/neonninja/basic_attack_normal", a19="abilities/neonninja/shadow_flip_effect_shoot"),
    5: dict(lmb="abilities/candybarbarian/basic_melee", rmb="abilities/candybarbarian/swirlwind", k1="abilities/candybarbarian/sugarcrash", k2="abilities/candybarbarian/eiscromcone", pas="abilities/candybarbarian/passive_spawncandy"),
    6: dict(lmb="abilities/icemage/basic_attack", rmb="abilities/icemage/icicledrop", k1="abilities/icemage/freezeblast", k2="abilities/icemage/iceward", pas="abilities/icemage/passive_icewalking"),
    7: dict(lmb="abilities/shadowhunter/revamp/basic_attack", rmb="abilities/shadowhunter/revamp/seeker_minion_fuelmanager", k1="abilities/shadowhunter/revamp/sun_snare", k2="abilities/shadowhunter/revamp/sacred_shooter", pas="abilities/shadowhunter/revamp/passive_shadowwhispers"),
    8: dict(lmb="abilities/piratelord/basic_melee", rmb="abilities/piratelord/cannon", k1="abilities/piratelord/pirate_dummy", k2="abilities/piratelord/man_o_war", pas="abilities/piratelord/passive_spawndoubloon"),
    9: dict(lmb="abilities/adventurer/revamp/basic_attack", rmb="abilities/adventurer/revamp/boomerang", k1="abilities/adventurer/revamp/bomb", k2="abilities/adventurer/revamp/random_throw", pas="abilities/adventurer/revamp/passive_dummy", a18="abilities/adventurer/revamp/basic_attack_bow", a19="abilities/adventurer/revamp/basic_attack_melee"),
    10: dict(lmb="abilities/tombraiser/basic_attack", rmb="abilities/tombraiser/primary_base", k1="abilities/tombraiser/ghost_form", k2="abilities/tombraiser/ultimate_minion", pas="abilities/tombraiser/passive_soulbuff", a18="abilities/tombraiser/basic_attack_normal", a19="abilities/tombraiser/basic_attack_ghost"),
    11: dict(lmb="abilities/lunarlancer/revamp/basic_melee", rmb="abilities/lunarlancer/revamp/spear_throw_grapple", k1="abilities/lunarlancer/revamp/lunar_leap", k2="abilities/lunarlancer/revamp/moon_blessing_delegate", pas="abilities/lunarlancer/revamp/madness", a18="abilities/lunarlancer/revamp/basic_melee_delegate", a19="abilities/lunarlancer/revamp/spear_throw_delegate"),
    12: dict(lmb="abilities/spirittank/basic_melee", rmb="abilities/spirittank/active_smash", k1="abilities/spirittank/active_spears", k2="abilities/spirittank/ultimate_spirit_storm", pas="abilities/spirittank/passive_spiritcharge"),
    13: dict(lmb="abilities/chloromancer/basic_attack", rmb="abilities/chloromancer/seedling", k1="abilities/chloromancer/seedling_lasher", k2="abilities/chloromancer/spawn_random_seedlings", pas="abilities/chloromancer/passive"),
    14: dict(lmb="abilities/dinotamer/basic_attack", rmb="abilities/dinotamer/clever_snare", k1="abilities/dinotamer/meat_summon", k2="abilities/dinotamer/dinomount", pas="abilities/dinotamer/passive_spawnmeatenergy"),
    15: dict(lmb="abilities/crimefighter/basic_attack", rmb="abilities/crimefighter/energy_blast", k1="abilities/crimefighter/super_buff", k2="abilities/crimefighter/transform", pas="abilities/crimefighter/passive", a18="abilities/crimefighter/basic_attack_melee", a19="abilities/crimefighter/fast_attack_melee"),
    16: dict(lmb="abilities/bard/basic_attack_01", rmb="abilities/bard/nimble_dance", k1="abilities/bard/singing_crystal", k2="abilities/bard/ultimate_song", pas="abilities/bard/passive", a18="abilities/bard/basic_attack_02", a19="abilities/bard/basic_attack_03"),
    17: dict(lmb="abilities/solarion/basic_attack", rmb="abilities/solarion/solar_flare", k1="abilities/solarion/guiding_light", k2="abilities/solarion/prismatic_burst", pas="abilities/solarion/passive"),
}


_CLASS_HOTBAR_BINDINGS_CN1044: dict[int, dict[str, str]] = {
    0: dict(lmb="abilities/knight/basic_melee", rmb="abilities/knight/smash", k1="abilities/knight/charge", k2="abilities/knight/shield_heal", pas="abilities/knight/passive_target_debuff"),
    1: dict(lmb="abilities/gunslinger/basic_shoot", rmb="abilities/gunslinger/charge_shot", k1="abilities/gunslinger/blast_jump", k2="abilities/gunslinger/fast_attack", pas="abilities/gunslinger/passive_instant_charge_shot", a18="abilities/gunslinger/charge_shot_normal", a19="abilities/gunslinger/charge_shot_full_charge"),
    2: dict(lmb="abilities/trickster/basic_attack", rmb="abilities/trickster/blink", k1="abilities/trickster/glitterbomb", k2="abilities/trickster/summon_turrets", pas="abilities/trickster/passive_attack_swap", a18="abilities/trickster/basic_attack_normal", a19="abilities/trickster/basic_attack_debuffed"),
    3: dict(lmb="abilities/dracolyte/basic_attack", rmb="abilities/dracolyte/dragon", k1="abilities/dracolyte/idol_bomb", k2="abilities/dracolyte/dragonman", pas="abilities/dracolyte/passive_master_buff", a18="abilities/dracolyte/basic_attack_normal", a19="abilities/dracolyte/basic_attack_buffed"),
    4: dict(lmb="abilities/neonninja/basic_attack", rmb="abilities/neonninja/shadow_flip", k1="abilities/neonninja/stasis_blade", k2="abilities/neonninja/mark_for_death", pas="abilities/neonninja/shuriken", a18="abilities/neonninja/basic_attack_normal", a19="abilities/neonninja/shadow_flip_effect_shoot"),
    5: dict(lmb="abilities/candybarbarian/basic_melee", rmb="abilities/candybarbarian/swirlwind", k1="abilities/candybarbarian/sugarcrash", k2="abilities/candybarbarian/eiscromcone", pas="abilities/candybarbarian/passive_spawncandy"),
    6: dict(lmb="abilities/icemage/basic_attack", rmb="abilities/icemage/icicledrop", k1="abilities/icemage/freezeblast", k2="abilities/icemage/iceward", pas="abilities/icemage/passive_icewalking"),
    7: dict(lmb="abilities/shadowhunter/basic_attack", rmb="abilities/shadowhunter/radiantarrow", k1="abilities/shadowhunter/sun_snare", k2="abilities/shadowhunter/arrowofthegoddess", pas="abilities/shadowhunter/passive_shadowwhispers", a18="abilities/shadowhunter/radiantarrow_normal", a19="abilities/shadowhunter/radiantarrow_ultimate"),
    8: dict(lmb="abilities/piratelord/basic_melee", rmb="abilities/piratelord/cannon", k1="abilities/piratelord/pirate_dummy", k2="abilities/piratelord/man_o_war", pas="abilities/piratelord/passive_spawndoubloon"),
    9: dict(lmb="abilities/adventurer/basic_attack", rmb="abilities/adventurer/boomerang", k1="abilities/adventurer/bomb", k2="abilities/adventurer/random_throw", pas="abilities/adventurer/passive_dummy", a18="abilities/adventurer/basic_attack_bow", a19="abilities/adventurer/basic_attack_melee"),
    10: dict(lmb="abilities/tombraiser/basic_attack", rmb="abilities/tombraiser/throw_minion", k1="abilities/tombraiser/ghost_form", k2="abilities/tombraiser/ultimate_minion", pas="abilities/tombraiser/passive_soulbuff", a18="abilities/tombraiser/basic_attack_normal", a19="abilities/tombraiser/basic_attack_ghost"),
    11: dict(lmb="abilities/lunarlancer/basic_melee", rmb="abilities/lunarlancer/spear_throw", k1="abilities/lunarlancer/two_hit_combo", k2="abilities/lunarlancer/moon_blessing", pas="abilities/lunarlancer/madness", a18="abilities/lunarlancer/spear_throw_grapple", a19="abilities/lunarlancer/moon_blessing_delegate"),
    12: dict(lmb="abilities/spirittank/basic_melee", rmb="abilities/spirittank/active_smash", k1="abilities/spirittank/active_spears", k2="abilities/spirittank/ultimate_spirit_storm", pas="abilities/spirittank/passive_spiritcharge"),
    13: dict(lmb="abilities/chloromancer/basic_attack", rmb="abilities/chloromancer/seedling", k1="abilities/chloromancer/seedling_lasher", k2="abilities/chloromancer/spawn_random_seedlings", pas="abilities/chloromancer/passive"),
    14: dict(lmb="abilities/dinotamer/basic_attack", rmb="abilities/dinotamer/clever_snare", k1="abilities/dinotamer/meat_summon", k2="abilities/dinotamer/dinomount", pas="abilities/dinotamer/passive_spawnmeatenergy"),
}


def get_class_hotbar_bindings(class_id: int) -> dict[str, str]:
    """Return hotbar skill prefab mapping for the active client (461 or CN 1.0.1044)."""
    cid = int(class_id)
    if comp40_is_intl():
        return _CLASS_HOTBAR_BINDINGS.get(cid, {})
    if cid in _CLASS_HOTBAR_BINDINGS_CN1044:
        return _CLASS_HOTBAR_BINDINGS_CN1044[cid]
    fb = _CN1044_SKILL_CLASS_FALLBACK.get(cid, 0)
    return _CLASS_HOTBAR_BINDINGS_CN1044.get(fb, _CLASS_HOTBAR_BINDINGS_CN1044[0])


def _clone_eq_blob_with_uid(blob: bytes, new_uid: int) -> bytes:
    """Clone a CID=224 equipment entity blob replacing its entity UID cleanly."""
    if len(blob) < 6 or blob[:2] != b"\x01\x01":
        return blob
    _, p = pc.uleb_dec(blob, 3)
    ilen, p = pc.uleb_dec(blob, p)
    inner = blob[p:p + ilen]
    return blob[:3] + pc.uleb_enc(int(new_uid)) + pc.uleb_enc(len(inner)) + inner


def _populate_comp224_slots(base_c224: bytes, *, total_classes: int, total_slots: int) -> bytes:
    """Populate missing per-class Hat/Face/Ring/Weapon slots up to `total_classes` in a CID=224 equipment array."""
    if not base_c224.startswith(b"\x3e\xae") or len(base_c224) < 8:
        return base_c224
    slots: dict[int, bytes] = {}
    try:
        _, pos = pc.uleb_dec(base_c224, 2)
        if pos < len(base_c224) and base_c224[pos] == 0x00:
            pos += 1
        while pos < len(base_c224) - 4:
            if base_c224[pos:] == b"\x08\x10\x02\x1e":
                break
            tag, p1 = pc.uleb_dec(base_c224, pos)
            if base_c224[p1] != 0x5E:
                break
            ln, p2 = pc.uleb_dec(base_c224, p1 + 1)
            blob = base_c224[p2:p2 + ln]
            suf_end = base_c224.find(b"\x1e", p2 + ln)
            if suf_end < 0:
                break
            pos = suf_end + 1
            if blob != b"\x00":
                slots[tag >> 4] = blob
    except Exception:
        return base_c224

    if 0 not in slots or 1 not in slots or 3 not in slots:
        return base_c224

    magic_classes = {1, 2, 3, 6, 8, 10, 13, 14, 16}
    wep_template_for_cls = {}
    for c in (0, 4, 5):
        wep_template_for_cls[c] = 3
    for c in (1, 8, 14):
        wep_template_for_cls[c] = 9
    for c in (2, 3, 6, 10, 13):
        wep_template_for_cls[c] = 15
    for c in (7, 9, 17):
        wep_template_for_cls[c] = 57
    for c in (11, 12):
        wep_template_for_cls[c] = 69
    for c in (15, 16):
        wep_template_for_cls[c] = 93

    for cid in range(total_classes):
        base = cid * 6
        if base + 0 not in slots:
            slots[base + 0] = _clone_eq_blob_with_uid(slots[0], 0x400000 + base + 0)
        if base + 1 not in slots:
            slots[base + 1] = _clone_eq_blob_with_uid(slots[1], 0x400000 + base + 1)
        if base + 2 not in slots:
            ring_tpl = slots.get(8 if cid in magic_classes else 56) or slots.get(56) or slots.get(8)
            if ring_tpl:
                slots[base + 2] = _clone_eq_blob_with_uid(ring_tpl, 0x400000 + base + 2)
        if base + 3 not in slots:
            w_tpl = slots.get(wep_template_for_cls.get(cid, 3)) or slots[3]
            slots[base + 3] = _clone_eq_blob_with_uid(w_tpl, 0x400000 + base + 3)

    out = bytearray(b"\x3e\xae" + pc.uleb_enc(total_slots) + b"\x00")
    for s in range(total_slots):
        tag_b = pc.uleb_enc((s << 4) | 4)
        blob = slots.get(s)
        if blob:
            out += tag_b + b"\x5e" + pc.uleb_enc(len(blob)) + blob + b"\x10\x02\x1e"
        else:
            out += tag_b + b"\x5e\x01\x00\x10\x00\x1e"
    out += b"\x08\x10\x02\x1e"
    return bytes(out)


def build_comp224_full_18_classes(base_c224: bytes) -> bytes:
    """Expand PURE LP CID=224 (96 slots) to 108 slots (`18 * 6`) populating missing per-class Hat/Face/Ring/Weapon slots."""
    return _populate_comp224_slots(base_c224, total_classes=18, total_slots=108)


def build_comp224_cn1044_15_classes(base_c224: bytes) -> bytes:
    """Preserve CN 1.0.1044 96-slot CID=224 layout (`16 * 6`) while filling missing per-class gear across classes 0..14."""
    return _populate_comp224_slots(base_c224, total_classes=15, total_slots=96)


def _slot_blob_prefab(blob: bytes) -> str:
    """Extract subcomponent-0 prefab path from a CID=202 slot blob."""
    try:
        if len(blob) < 6 or blob[:2] != b"\x01\x01":
            return ""
        _, p = pc.uleb_dec(blob, 3)
        ilen, p = pc.uleb_dec(blob, p)
        inner = blob[p:p + ilen]
        q = 0
        while q < len(inner):
            scid, q = pc.uleb_dec(inner, q)
            sclen, q = pc.uleb_dec(inner, q)
            scdata = inner[q:q + sclen]
            q += sclen
            if scid == 0 and len(scdata) >= 2 and scdata[0] == 0x08:
                plen, sp = pc.uleb_dec(scdata, 1)
                return scdata[sp:sp + plen].decode("ascii", "ignore")
    except Exception:
        pass
    return ""


def _get_binfab_c130_slot(bf: bytes) -> int | None:
    """Extract the expected CID=66 hotbar slot declared by CID=130 inside a `.binfab`."""
    try:
        if not bf or len(bf) < 4:
            return None
        _, pos = pc.uleb_dec(bf, 1)
        ilen, pos = pc.uleb_dec(bf, pos)
        inner = bf[pos:pos + ilen]
        q = 0
        while q < len(inner):
            scid, q = pc.uleb_dec(inner, q)
            sclen, q = pc.uleb_dec(inner, q)
            scdata = inner[q:q + sclen]
            q += sclen
            if scid == 130 and len(scdata) >= 2 and scdata[0] == 0:
                v, _ = pc.uleb_dec(scdata, 1)
                return (v >> 1) ^ -(v & 1)
    except Exception:
        pass
    return None


def _extract_mount_ability_slots(mount_pf: str) -> dict[int, str]:
    """Return `{cid66_slot: ability_prefab}` declared by a mount's CID=160 and validated by CID=130."""
    out: dict[int, str] = {}
    if not mount_pf:
        return out
    mraw = _load_active_binfab(mount_pf)
    if not mraw or len(mraw) < 4:
        return out
    c160 = b""
    try:
        _, pos = pc.uleb_dec(mraw, 1)
        ilen, pos = pc.uleb_dec(mraw, pos)
        inner = mraw[pos:pos + ilen]
        q = 0
        while q < len(inner):
            scid, q = pc.uleb_dec(inner, q)
            sclen, q = pc.uleb_dec(inner, q)
            if scid == 160:
                c160 = inner[q:q + sclen]
                break
            q += sclen
    except Exception:
        c160 = b""
    if not c160:
        return out
    for m in re.findall(rb"abilities/[A-Za-z0-9_/]+", c160):
        raw_s = m.decode("ascii", "ignore").strip("/")
        low_s = raw_s.lower()
        if not raw_s or low_s == "abilities/equipment/mount_block_harvester":
            continue
        if any(skip in low_s for skip in ("periodic", "passive", "explosion", "projectile")):
            continue
        cands = []
        if raw_s.endswith("0"):
            cands.append(raw_s[:-1])
            cands.append(raw_s.rstrip("0"))
        cands.append(raw_s)
        ab_resolved = ""
        abf = None
        for cand in cands:
            if not cand:
                continue
            bf_try = _load_active_binfab(cand)
            if bf_try is not None:
                ab_resolved = cand
                abf = bf_try
                break
        if abf is None or not ab_resolved:
            continue
        sl = _get_binfab_c130_slot(abf)
        if sl in (24, 29, 35) and sl not in out:
            out[sl] = ab_resolved
    return out


def build_comp202_and_slot_map(
    class_id: int,
    *,
    spawn: bool = False,
    equipped_collections: dict | None = None,
    mount_prefab: str = "",
    wings_prefab: str = "",
) -> tuple[bytes, dict[str, int]]:
    """Build exact 461 60-slot CID=202 from Client461 `.binfab` files and return `(bytes, path_and_cat_to_slot_map)`."""
    cid = max(0, int(class_id))
    intl = comp40_is_intl()
    ability_paths = list(_load_client461_class_abilities(cid))
    bindings = get_class_hotbar_bindings(cid)
    for ab in bindings.values():
        if ab and ab not in ability_paths and _load_active_binfab(ab) is not None:
            ability_paths.append(ab)
    lmb_ab = str(bindings.get("lmb") or "").strip()
    if lmb_ab and lmb_ab in ability_paths and ability_paths[0] != lmb_ab:
        ability_paths.remove(lmb_ab)
        ability_paths.insert(0, lmb_ab)

    cls_eq = (equipped_collections or {}).get(str(cid), {}) if isinstance(equipped_collections, dict) else {}
    g_eq = (equipped_collections or {}).get("global", {}) if isinstance(equipped_collections, dict) else {}
    raw_wings = str(cls_eq.get("wings") or g_eq.get("wings") or wings_prefab or "").strip()
    if not raw_wings or _load_active_binfab(raw_wings) is None:
        raw_wings = "collections/wings/energy"
    raw_emblem1 = str(cls_eq.get("emblem") or g_eq.get("emblem") or "collections/flask/effect_magicdamage").strip()
    if _load_active_binfab(raw_emblem1) is None:
        raw_emblem1 = "collections/flask/effect_magicdamage"
    raw_emblem2 = str(cls_eq.get("emblem2") or g_eq.get("emblem2") or "collections/flask/effect_physicaldamage").strip()
    if raw_emblem2 == raw_emblem1:
        raw_emblem2 = (
            "collections/flask/effect_energyregen"
            if raw_emblem1 == "collections/flask/effect_physicaldamage"
            else "collections/flask/effect_physicaldamage"
        )
    if _load_active_binfab(raw_emblem2) is None:
        raw_emblem2 = "collections/flask/effect_physicaldamage"
    overrides = {
        "mount": str(cls_eq.get("mount") or g_eq.get("mount") or mount_prefab or "").strip(),
        "wings": raw_wings,
        "pet": str(cls_eq.get("pet") or g_eq.get("pet") or "").strip(),
        "magrider": str(cls_eq.get("magrider") or g_eq.get("magrider") or "").strip(),
        "flask": str(cls_eq.get("flask") or g_eq.get("flask") or "").strip(),
        "tome": str(cls_eq.get("tome") or g_eq.get("tome") or "").strip(),
        "boat": str(cls_eq.get("boat") or g_eq.get("boat") or "").strip(),
        "sail": str(cls_eq.get("sail") or g_eq.get("sail") or "").strip(),
        "fishing": str(cls_eq.get("fishing") or g_eq.get("fishing") or "").strip(),
        "emblem": raw_emblem1,
    }

    entries: list[tuple[str, bytes]] = []
    used_uids: set[int] = set()

    def _alloc_even_uid(candidate: int) -> int:
        u = int(candidate) & ~1
        if u <= 0:
            u = 0x200002
        while u in used_uids:
            u += 2
        used_uids.add(u)
        return u

    for idx, ab_path in enumerate(ability_paths):
        bf = _load_active_binfab(ab_path)
        if bf is None:
            continue
        uid = _alloc_even_uid(0x200000 + cid * 0x200 + idx * 2)
        entries.append((ab_path, binfab_to_slot_blob(bf, ab_path, uid)))

    utility_blobs = _get_lp202_utility_slots()
    tome_added = False
    emblem2_added = False
    for u_idx, u_blob in enumerate(utility_blobs):
        pf = _slot_blob_prefab(u_blob)
        if not intl and pf and (pf == "abilities/jump/multi" or not is_cn1044_valid_prefab(pf)):
            continue
        cat_match = None
        if pf.startswith("collections/mount/"):
            cat_match = "mount"
        elif pf.startswith("collections/wings/"):
            cat_match = "wings"
        elif pf.startswith("collections/pet/"):
            cat_match = "pet"
        elif pf.startswith("collections/magrider/"):
            cat_match = "magrider"
        elif pf.startswith("collections/flask/effect_"):
            cat_match = "emblem"
        elif pf.startswith("collections/flask/"):
            cat_match = "flask"
        elif pf.startswith("collections/tome/"):
            cat_match = "tome"
            tome_added = True
        elif pf.startswith("collections/boat/"):
            cat_match = "boat"
        elif pf.startswith("collections/sail/"):
            cat_match = "sail"
        elif pf.startswith("collections/fishing/"):
            cat_match = "fishing"

        if pf == "ability_delete_block" and not tome_added and overrides["tome"]:
            t_bf = _load_active_binfab(overrides["tome"])
            if t_bf is not None:
                t_uid = _alloc_even_uid(0x208000 + cid * 0x200 + len(entries) * 2)
                entries.append((overrides["tome"], binfab_to_slot_blob(t_bf, overrides["tome"], t_uid)))
                tome_added = True

        ov_pf = overrides.get(cat_match, "") if cat_match else ""
        added_override = False
        if ov_pf:
            ov_bf = _load_active_binfab(ov_pf)
            if ov_bf is not None:
                ov_uid = _alloc_even_uid(0x208000 + ((zlib.crc32(f"{cid}:{cat_match}:{ov_pf}".encode("utf-8")) & 0x3FFFE) | 2))
                entries.append((ov_pf, binfab_to_slot_blob(ov_bf, ov_pf, ov_uid)))
                added_override = True
        if not added_override:
            if not intl and pf:
                cn_bf = _load_active_binfab(pf)
                if cn_bf is not None:
                    cn_uid = _alloc_even_uid(0x208000 + ((zlib.crc32(f"{cid}:base:{pf}".encode("utf-8")) & 0x3FFFE) | 2))
                    entries.append((pf, binfab_to_slot_blob(cn_bf, pf, cn_uid)))
                else:
                    entries.append((pf, u_blob))
            else:
                if len(u_blob) >= 5 and u_blob[:2] == b"\x01\x01":
                    u_existing, _ = pc.uleb_dec(u_blob, 3)
                    used_uids.add(int(u_existing))
                entries.append((pf, u_blob))
        if cat_match == "emblem" and not emblem2_added and raw_emblem2:
            em2_bf = _load_active_binfab(raw_emblem2)
            if em2_bf is not None:
                em2_uid = _alloc_even_uid(0x208400 + cid * 0x200 + len(entries) * 2)
                entries.append((raw_emblem2, binfab_to_slot_blob(em2_bf, raw_emblem2, em2_uid)))
                emblem2_added = True

    drg_m_pf = str(overrides.get("mount") or "").strip()
    if not drg_m_pf:
        drg_m_pf = next((p for p, _ in entries if p.startswith("collections/mount/")), "")
    mount_ab_by_slot = _extract_mount_ability_slots(drg_m_pf) if drg_m_pf else {}
    mount_ab_to_slot: dict[str, int] = {}
    for m_slot, m_ab_pf in sorted(mount_ab_by_slot.items()):
        mount_ab_to_slot[m_ab_pf] = m_slot
        if all(p != m_ab_pf for p, _ in entries):
            dbf = _load_active_binfab(m_ab_pf)
            if dbf is not None:
                duid = _alloc_even_uid(0x248000 + ((zlib.crc32(f"{cid}:drg:{m_slot}:{m_ab_pf}".encode("utf-8")) & 0x3FFFE) | 2))
                entries.append((m_ab_pf, binfab_to_slot_blob(dbf, m_ab_pf, duid)))

    entries = entries[:60]
    total_slots = 60
    out = bytearray(b"\x3e\xae\x3c" + (b"\x00" if spawn else b""))
    slot_map: dict[str, int] = {}
    for s in range(total_slots):
        tag_b = pc.uleb_enc((s << 4) | 4)
        if s < len(entries):
            pf, blob = entries[s]
            out += tag_b + b"\x5e" + pc.uleb_enc(len(blob)) + blob + b"\x10\x02\x1e"
            if pf:
                slot_map[pf] = s
                for sk_k, sk_ab in bindings.items():
                    if pf == sk_ab:
                        slot_map.setdefault(f"_cat_{sk_k}", s)
                if pf in mount_ab_to_slot:
                    ms = mount_ab_to_slot[pf]
                    slot_map[f"_cat_mount_slot_{ms}"] = s
                    if ms == 29:
                        slot_map.setdefault("_cat_dragon_cannon", s)
                if pf.startswith("abilities/subclass/"):
                    slot_map.setdefault("_cat_subclass", s)
                elif pf.startswith("collections/mount/"):
                    slot_map.setdefault("_cat_mount", s)
                elif pf.startswith("collections/pet/"):
                    slot_map.setdefault("_cat_pet", s)
                elif pf.startswith("collections/magrider/"):
                    slot_map.setdefault("_cat_magrider", s)
                elif pf.startswith("collections/flask/effect_"):
                    if "_cat_emblem1" not in slot_map:
                        slot_map["_cat_emblem1"] = s
                    else:
                        slot_map.setdefault("_cat_emblem2", s)
                elif pf.startswith("collections/flask/"):
                    slot_map.setdefault("_cat_flask", s)
                elif pf.startswith("collections/tome/"):
                    slot_map.setdefault("_cat_tome", s)
                elif pf.startswith("collections/wings/"):
                    slot_map.setdefault("_cat_wings", s)
                elif pf.startswith("collections/boat/"):
                    slot_map.setdefault("_cat_boat", s)
                elif pf.startswith("collections/sail/"):
                    slot_map.setdefault("_cat_sail", s)
                elif pf.startswith("collections/fishing/"):
                    slot_map.setdefault("_cat_fishing", s)
        else:
            out += tag_b + b"\x5e\x01\x00\x10\x00\x1e"
    out += b"\x08\x1e"
    return bytes(out), slot_map


def build_comp202_from_binfabs(class_id: int, *, spawn: bool) -> bytes:
    """Build exact 461 CID=202 from Client461 `.binfab` files (`spawn=True` includes `00` for FULL LP, `False` omits `00` for DELTA)."""
    data, _ = build_comp202_and_slot_map(class_id, spawn=spawn)
    return data


BUILD_BLOCK_MATERIAL_MAP: dict[int, tuple[int, int]] = {
    200: (23, 0x708C939E),  # primal grey
    201: (23, 0x703A7BD5),  # primal blue
    202: (23, 0x704CAF50),  # primal green
    203: (23, 0x70F58220),  # primal orange
    204: (23, 0x708E44AD),  # primal purple
    205: (23, 0x70D93838),  # primal red
    206: (23, 0x70F2C94C),  # primal yellow
    207: (23, 0x706E7785),  # cornerstone metal
    213: (23, 0x70DCEEF8),  # glass white
    214: (23, 0x70F4F6F8),  # color white
    215: (23, 0x7000E5FF),  # glow blue
    216: (23, 0x70FFEE58),  # glow yellow
    217: (23, 0x70FF66CC),  # glow pink
    218: (23, 0x704DFF88),  # glow green
    219: (23, 0x702E7D52),  # metal green
    220: (23, 0x70B388FF),  # music note a
}
BUILD_BAR_DEFAULT_IDS: tuple[int, ...] = (214, 207, 201, 221, 222, 223, 224, 226)


def build_set_mode_deltas(build_mode: bool, active_block_id: int = 207) -> list[tuple[int, bytes]]:
    """Build exact 461 S2C CID=66 & CID=47 deltas for SetMode (Enter/Exit Build Mode)."""
    blk_val = max(200, int(active_block_id))
    if build_mode:
        c66 = b"\x3e\xd0\x06\x94\x01" + pc.uleb_enc(blk_val * 2) + b"\x08\xbe\x02\xd0\x06\x04\x10\x08\x1e"
        c47 = b"\x10\x02\x1e"
    else:
        c66 = b"\x3e\xd0\x06\x94\x01\x01\x08\xbe\x02\xd0\x06\x04\x00\x08\x1e"
        c47 = b"\x10\x00\x1e"
    return [(66, c66), (47, c47)]


def build_active_build_block_deltas(active_block_id: int, in_build_mode: bool = True) -> list[tuple[int, bytes]]:
    """Build S2C CID=47 (+ CID=66 slot 9 if building) delta when active build block changes."""
    blk_val = max(200, int(active_block_id))
    out: list[tuple[int, bytes]] = [(47, b"\x40" + pc.uleb_enc(blk_val * 2) + b"\x1e")]
    if in_build_mode:
        out.append((66, b"\x3e\xd0\x06\x94\x01" + pc.uleb_enc(blk_val * 2) + b"\x08\x1e"))
    return out


def build_comp66_hotbar(
    class_id: int,
    slot_map: dict[str, int],
    *,
    spawn: bool = False,
    build_mode: bool = False,
    active_block_id: int = 207,
) -> bytes:
    """Build exact CID=66 action-bar & gear-slot binding table matching `slot_map` and `CID=224[cid*6..+3]`."""
    cid = max(0, min(17, int(class_id)))
    bindings = get_class_hotbar_bindings(cid)

    def _ab_val(key: str) -> int:
        p = bindings.get(key)
        if not p or p not in slot_map:
            return -1
        return 400 + int(slot_map[p])

    def _util_val(key: str) -> int:
        if key not in slot_map:
            return -1
        return 400 + int(slot_map[key])

    eq_base = 700 + cid * 6
    slot_vals: dict[int, int] = {
        0: eq_base + 3,  # Weapon
        1: _ab_val("rmb"),
        2: _ab_val("k1"),
        3: _ab_val("k2"),
        4: eq_base + 0,  # Hat
        5: eq_base + 1,  # Face
        6: eq_base + 2,  # Ring
        7: _util_val("_cat_flask"),
        8: _util_val("_cat_tome"),
        9: int(active_block_id) if build_mode else -1,
        10: _util_val("ability_delete_block"),
        11: _util_val("_cat_pet"),
        12: _util_val("_cat_mount"),
        13: _util_val("_cat_wings"),
        14: _util_val("_cat_boat"),
        15: _ab_val("pas"),
        16: _util_val("ability_homeworld"),
        17: _ab_val("lmb"),
        18: _ab_val("a18"),
        19: _ab_val("a19"),
        20: _util_val("ability_dodge"),
        21: _util_val("ability_reviver"),
        22: _util_val("_cat_magrider"),
        24: _util_val("_cat_mount_slot_24"),
        25: _util_val("ability_friend_finder"),
        26: _util_val("_cat_sail"),
        27: _util_val("_cat_fishing"),
        29: _util_val("_cat_mount_slot_29"),
        30: _util_val("_cat_emblem1"),
        31: _util_val("_cat_emblem2"),
        34: _util_val("_cat_subclass"),
        35: _util_val("_cat_mount_slot_35"),
        40: _util_val("abilities/jump/multi"),
        50: -1,
    }

    def _enc_val(v: int) -> bytes:
        return b"\x01" if v < 0 else pc.uleb_enc(v * 2)

    out = bytearray(b"\x3e\xd0\x06" + (b"\x00" if spawn else b""))
    if spawn:
        for s in range(53):
            out += pc.uleb_enc((s << 4) | 4) + _enc_val(slot_vals.get(s, -1))
        out += b"\x08\xbe\x02\xd0\x06\x00"
        for s in range(53):
            out += pc.uleb_enc((s << 4) | 4) + (b"\x10" if s == 5 else b"\x00")
        out += b"\x08\xbe\x04\x2e\x00\x08\x1e"
    else:
        for s in sorted(slot_vals):
            out += pc.uleb_enc((s << 4) | 4) + _enc_val(slot_vals[s])
        out += b"\x08\xbe\x02\xd0\x06\x54\x10\x08\x1e"
    return bytes(out)


def build_comp202_class_abilities(class_id: int, *, spawn: bool = False) -> bytes:
    """Return CID=202 ability bar bytes for ``class_id`` built from active client `.binfab` archives."""
    cid = max(0, int(class_id))
    active_dir = _CLIENT461_DIR if comp40_is_intl() else _CN_CLIENT_DIR
    if os.path.isdir(active_dir):
        return build_comp202_from_binfabs(cid, spawn=spawn)
    if spawn:
        return load_base_lp_components().get(202, b"")
    if comp40_is_intl():
        captured = load_intl_class_202().get(cid)
        if captured and captured.startswith(b"\x3e\xae\x3c\x04"):
            return captured
    return load_base_lp_components().get(202, b"")


def build_class_delta_comps(
    class_id: int,
    unlocked_products: list[str] | tuple[str, ...] | None = None,
    full_c10: bool = True,
    include_abilities: bool = True,
    full_delta: bool = True,
    prev_c40_keys: list[int] | tuple[int, ...] | None = None,
    next_c40_key: int = 38,
    c40_state: dict | None = None,
    equipped_costume: str | None = None,
    equipped_helmet: str | None = None,
    equipped_face: str | None = None,
    equipped_weapon: str | None = None,
    hide_weapons: bool = False,
    hide_hat: bool = False,
    equipped_collections: dict | None = None,
    mount_prefab: str = "",
    wings_prefab: str = "",
    build_mode: bool = False,
    active_block_id: int = 207,
    class_levels: dict | None = None,
    class_xp: dict | None = None,
    player_stats: dict | None = None,
    max_flask_charges: int | None = None,
) -> list[tuple[int, bytes]]:
    """Build complete class switch / restore deltas (461: 202, 66, 41, 10, 40 + real 229; CN 1044: 41, 40, 10, 110, 188, 214, 219, 202)."""
    cid_int = max(0, int(class_id))
    prof = CLASS_PROFILES.get(cid_int) or CLASS_PROFILES[1]
    base_comps = load_base_lp_components()

    # ---- 461 国际服切职增量路径 -------------------------------
    if comp40_is_intl():
        skip = {
            int(x) for x in
            os.environ.get("TROVE_INTL_CLASS_FULLDELTA_SKIP", "").split(",")
            if x.strip().isdigit()
        }
        mix = os.environ.get("TROVE_INTL_CLASS_FULLDELTA_MIX", "1") == "1"
        captured = load_intl_class_switch_comps().get(cid_int) if (
            full_delta and os.environ.get("TROVE_INTL_CLASS_FULLDELTA", "0") == "1"
        ) else None

        c202_delta, slot_map = build_comp202_and_slot_map(
            cid_int,
            spawn=False,
            equipped_collections=equipped_collections,
            mount_prefab=mount_prefab,
            wings_prefab=wings_prefab,
        )
        c66_delta = build_comp66_hotbar(
            cid_int, slot_map, spawn=False, build_mode=build_mode, active_block_id=active_block_id
        )

        if not mix and captured:
            repl_raw: list[tuple[int, bytes]] = []
            for c, d in captured:
                if c in skip:
                    continue
                if c == 10:
                    if class_levels is not None and 10 in base_comps:
                        repl_raw.append((10, patch_lp_cid10_unlocked(
                            base_comps[10], cid_int, unlocked_products,
                            class_levels=class_levels, class_xp=class_xp,
                        )))
                    else:
                        repl_raw.append((10, build_comp10_active_class(cid_int)))
                elif c == 202:
                    repl_raw.append((202, c202_delta))
                elif c == 66:
                    repl_raw.append((66, c66_delta))
                else:
                    repl_raw.append((c, d))
            if player_stats is not None and 7 in base_comps and 7 not in skip:
                repl_raw.append((7, patch_lp_cid7_stats(base_comps[7], player_stats, max_flasks=max_flask_charges)))
            if repl_raw:
                return repl_raw

        out_intl: list[tuple[int, bytes]] = []
        if include_abilities and 202 not in skip:
            out_intl.append((202, c202_delta))
        if 66 not in skip:
            out_intl.append((66, c66_delta))
        if 41 not in skip:
            out_intl.append((41, build_comp41_class(cid_int, delta=True)))
        if 110 not in skip:
            out_intl.append((
                110,
                build_comp110_intl_461(
                    cid_int,
                    helm_blueprint=equipped_helmet or "",
                    face_blueprint=equipped_face or "",
                    hide_hat=hide_hat,
                ),
            ))
        if 10 not in skip:
            if class_levels is not None and 10 in base_comps:
                out_intl.append((10, patch_lp_cid10_unlocked(
                    base_comps[10], cid_int, unlocked_products,
                    class_levels=class_levels, class_xp=class_xp,
                )))
            else:
                out_intl.append((10, build_comp10_active_class(cid_int)))
        if player_stats is not None and 7 in base_comps and 7 not in skip:
            out_intl.append((7, patch_lp_cid7_stats(base_comps[7], player_stats, max_flasks=max_flask_charges)))
        if 229 not in skip and captured:
            for c, d in captured:
                if c == 229 and len(d) > 16:
                    out_intl.append((229, d))
                    break
        if 188 not in skip:
            out_intl.append((188, empty_comp188()))
        if 40 not in skip:
            c40_bytes, _nk, _nx = build_comp40_class_delta(
                cid_int,
                weapon_bp=equipped_weapon,
                helm_bp=equipped_helmet or "",
                face_bp=equipped_face or "",
                hide_weapons=hide_weapons,
                hide_hat=hide_hat,
                equipped_costume=equipped_costume,
            )
            if c40_bytes:
                out_intl.append((40, c40_bytes))
        return out_intl

    if full_c10 and 10 in base_comps:
        c10 = patch_lp_cid10_unlocked(
            base_comps[10], cid_int, unlocked_products,
            class_levels=class_levels, class_xp=class_xp,
        )
    else:
        c10 = build_comp10_active_class(cid_int)

    c41 = build_comp41_class(cid_int, delta=False)
    out: list[tuple[int, bytes]] = [(41, c41)]

    if c40_state is not None:
        c40_bytes, new_keys, next_k = build_comp40_class_delta(
            cid_int,
            prev_keys=c40_state.get("keys", list(range(_COMP40_SLOT_COUNT))),
            next_key=c40_state.get("next_key", _COMP40_SLOT_COUNT),
            weapon_bp=equipped_weapon,
            helm_bp=equipped_helmet or "",
            face_bp=equipped_face or "",
            hide_weapons=hide_weapons,
            hide_hat=hide_hat,
            equipped_costume=equipped_costume,
        )
        c40_state["keys"] = new_keys
        c40_state["next_key"] = next_k
    else:
        c40_bytes, _, _ = build_comp40_class_delta(
            cid_int,
            prev_keys=prev_c40_keys,
            next_key=next_c40_key,
            weapon_bp=equipped_weapon,
            helm_bp=equipped_helmet or "",
            face_bp=equipped_face or "",
            hide_weapons=hide_weapons,
            hide_hat=hide_hat,
            equipped_costume=equipped_costume,
        )
    if c40_bytes:
        out.append((40, c40_bytes))

    out.append((10, c10))
    if hide_hat:
        helm_bp_110 = ""
    elif equipped_helmet and is_cn1044_valid_prefab(equipped_helmet):
        helm_bp_110 = equipped_helmet
    else:
        helm_bp_110 = resolve_cn1044_costume_helm(cid_int, equipped_costume)
    face_bp_110 = equipped_face if (equipped_face and is_cn1044_valid_prefab(equipped_face)) else ""
    out.append((
        110,
        build_comp110_class(
            cid_int,
            helm_blueprint=helm_bp_110,
            face_blueprint=face_bp_110,
            hide_hat=hide_hat,
            equipped_costume=equipped_costume,
        ),
    ))
    out.append((188, build_comp188_class(cid_int, equipped_costume=equipped_costume)))
    if prof.get("skin") or equipped_costume:
        out.append((214, build_comp214_class(cid_int, costume=equipped_costume, equipped_collections=equipped_collections)))
    out.append((219, build_comp219_class(equipped_collections=equipped_collections, class_id=cid_int)))
    if include_abilities and prof.get("abilities"):
        c202_cn, smap_cn = build_comp202_and_slot_map(
            cid_int,
            spawn=False,
            equipped_collections=equipped_collections,
            mount_prefab=mount_prefab,
            wings_prefab=wings_prefab,
        )
        c66_cn = build_comp66_hotbar(
            cid_int,
            smap_cn,
            spawn=False,
            build_mode=build_mode,
            active_block_id=active_block_id,
        )
        out.append((202, c202_cn))
        out.append((66, c66_cn))
    if player_stats is not None and 7 in base_comps:
        out.append((7, patch_lp_cid7_stats(base_comps[7], player_stats, max_flasks=max_flask_charges)))
    return out


def build_cn1044_appearance_sync_comps(
    class_id: int,
    *,
    weapon_bp: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    hide_weapons: bool = False,
    hide_hat: bool = False,
    hide_face: bool = False,
    equipped_costume: str | None = None,
    equipped_collections: dict | None = None,
    c40_state: dict | None = None,
    include_214: bool = True,
    include_219: bool = False,
) -> list[tuple[int, bytes]]:
    """Build lockstep CN 1.0.1044 appearance component group `[41, 40, 110, 188 (, 214, 219)]`."""
    cid_int = max(0, min(_CN1044_MAX_CLASSES - 1, int(class_id)))
    raw_h = str(helm_bp or "").strip()
    eff_hide_hat = bool(hide_hat) or ("hide_hat" in raw_h.lower())
    eff_helm = "" if eff_hide_hat else (
        raw_h if (raw_h and is_cn1044_valid_prefab(raw_h))
        else resolve_cn1044_costume_helm(cid_int, equipped_costume)
    )
    raw_f = str(face_bp or "").strip()
    eff_hide_face = bool(hide_face) or ("hide_face" in raw_f.lower())
    eff_face = "" if eff_hide_face else (
        raw_f if (raw_f and is_cn1044_valid_prefab(raw_f)) else ""
    )

    if c40_state is not None:
        c40_bytes, new_k, next_k = build_comp40_class_delta(
            cid_int,
            prev_keys=c40_state.get("keys", list(range(_COMP40_SLOT_COUNT))),
            next_key=c40_state.get("next_key", _COMP40_SLOT_COUNT),
            weapon_bp=weapon_bp,
            helm_bp=eff_helm,
            face_bp=eff_face,
            hide_weapons=hide_weapons,
            hide_hat=eff_hide_hat,
            equipped_costume=equipped_costume,
        )
        c40_state["keys"] = new_k
        c40_state["next_key"] = next_k
    else:
        c40_bytes, _, _ = build_comp40_class_delta(
            cid_int,
            weapon_bp=weapon_bp,
            helm_bp=eff_helm,
            face_bp=eff_face,
            hide_weapons=hide_weapons,
            hide_hat=eff_hide_hat,
            equipped_costume=equipped_costume,
        )

    out: list[tuple[int, bytes]] = [(41, build_comp41_class(cid_int, delta=False))]
    if c40_bytes:
        out.append((40, c40_bytes))
    out.append((
        110,
        build_comp110_class(
            cid_int,
            helm_blueprint=eff_helm,
            face_blueprint=eff_face,
            hide_hat=eff_hide_hat,
            equipped_costume=equipped_costume,
        ),
    ))
    out.append((188, build_comp188_class(cid_int, equipped_costume=equipped_costume)))
    if include_214:
        out.append((214, build_comp214_class(cid_int, costume=equipped_costume, equipped_collections=equipped_collections)))
    if include_219:
        out.append((219, build_comp219_class(equipped_collections=equipped_collections, class_id=cid_int)))
    return out


def _bag_slot_valid_cn1044(blob: bytes) -> bool:
    """Return True if a serialized CID=144/203 slot blob references only assets present in CN 1.0.1044."""
    if len(blob) <= 1:
        return True
    for m in re.finditer(rb"(?:item|collections|abilities|20\d\d)/[A-Za-z0-9_./\[\]-]+|equipment_[A-Za-z0-9_.\[\]-]+\[?", blob):
        tok = m.group(0).decode("ascii", "ignore").strip()
        if not tok:
            continue
        if tok.endswith("["):
            return False
        if not is_cn1044_valid_prefab(tok):
            return False
    return True


def _sanitize_cn1044_bag_comp(cid: int, raw: bytes) -> bytes:
    """Strip 461-only/truncated items from base LP CID=144 or CID=203 while preserving slot indices."""
    if len(raw) < 6 or raw[:2] != b"\x3e\xae":
        return raw
    cnt, pos = pc.uleb_dec(raw, 2)
    has_spawn_zero = (pos < len(raw) and raw[pos] == 0x00)
    if has_spawn_zero:
        pos += 1
    out = bytearray(b"\x3e\xae" + pc.uleb_enc(cnt) + (b"\x00" if has_spawn_zero else b""))
    parsed_ok = True
    for s in range(cnt):
        if pos >= len(raw):
            parsed_ok = False
            break
        tag, p_next = pc.uleb_dec(raw, pos)
        if tag != ((s << 4) | 4) or p_next >= len(raw) or raw[p_next] != 0x5E:
            parsed_ok = False
            break
        p_cur = p_next + 1
        ulen, p_cur = pc.uleb_dec(raw, p_cur)
        blob = raw[p_cur:p_cur + ulen]
        p_cur += ulen
        if p_cur >= len(raw) or raw[p_cur] != 0x10:
            parsed_ok = False
            break
        p_cur += 1
        qty_zz, p_cur = pc.uleb_dec(raw, p_cur)
        if p_cur >= len(raw) or raw[p_cur] != 0x1E:
            parsed_ok = False
            break
        p_cur += 1
        pos = p_cur
        tag_b = pc.uleb_enc((s << 4) | 4)
        if ulen > 1 and not _bag_slot_valid_cn1044(blob):
            out += tag_b + b"\x5e\x01\x00\x10\x00\x1e"
        else:
            out += tag_b + b"\x5e" + pc.uleb_enc(ulen) + blob + b"\x10" + pc.uleb_enc(qty_zz) + b"\x1e"
    if not parsed_ok:
        return raw
    out += raw[pos:]
    return bytes(out)


def expand_bag_comp_slots(raw: bytes, target_cnt: int) -> bytes:
    """Expand a Bag/Inventory component (CID=201 or CID=203) from cnt slots to at least target_cnt slots."""
    if not raw or len(raw) < 6 or raw[0] != 0x3E or raw[1] != 0xAE or target_cnt <= 0:
        return raw
    cnt, pos = pc.uleb_dec(raw, 2)
    if pos >= len(raw) or raw[pos] != 0x00 or cnt >= target_cnt:
        return raw
    pos += 1
    scan = pos
    for s in range(cnt):
        tag, p1 = pc.uleb_dec(raw, scan)
        if tag != ((s << 4) | 4) or p1 >= len(raw) or raw[p1] != 0x5E:
            return raw
        p1 += 1
        ulen, p1 = pc.uleb_dec(raw, p1)
        p1 += ulen
        if p1 >= len(raw) or raw[p1] != 0x10:
            return raw
        p1 += 1
        _, p1 = pc.uleb_dec(raw, p1)
        if p1 >= len(raw) or raw[p1] != 0x1E:
            return raw
        scan = p1 + 1
    extra = bytearray()
    for s in range(cnt, int(target_cnt)):
        extra.extend(pc.uleb_enc((s << 4) | 4))
        extra.extend(b"\x5e\x01\x00\x10\x00\x1e")
    return b"\x3e\xae" + pc.uleb_enc(int(target_cnt)) + b"\x00" + raw[pos:scan] + bytes(extra) + raw[scan:]


def unlock_marketplace_comp328(raw: bytes, unlocked_count: int = 36) -> bytes:
    """Unlock the first unlocked_count marketplace sell slots in CID=328 (0x60 0x00 0x70 0x02 0xAE 0x08 -> 0x00)."""
    if not raw or unlocked_count <= 0:
        return raw
    out = bytearray(raw)
    pat = re.compile(rb"\x60\x00\x70[\x00\x02]\xae\x08")
    for idx, m in enumerate(pat.finditer(raw)):
        out[m.start() + 3] = 0x00 if idx < unlocked_count else 0x02
    return bytes(out)


def unlock_personal_chest_comp(raw: bytes) -> bytes:
    """Unlock a Personal Chest tab component (CID=122/123/124) by flipping trailing unlocked flag 0x00 -> 0x02."""
    if not raw or len(raw) < 4:
        return raw
    if raw.endswith(b"\x08\x10\x00\x1e"):
        return raw[:-4] + b"\x08\x10\x02\x1e"
    return raw


def unlock_cornerstone_slots_comp75(raw: bytes, unlocked_slots: int = 4) -> bytes:
    """Unlock the first unlocked_slots Cornerstone save slots in LP CID=75."""
    if not raw:
        return raw
    anchor = b"\xbe\x03\x40\x00"
    idx = raw.find(anchor)
    if idx < 0:
        return raw
    p = idx + len(anchor)
    if p + 8 > len(raw):
        return raw
    if raw[p] != 0x04 or raw[p + 2] != 0x14 or raw[p + 4] != 0x24 or raw[p + 6] != 0x34:
        return raw
    out = bytearray(raw)
    n_unl = max(1, min(4, int(unlocked_slots)))
    for s in range(4):
        out[p + 2 * s + 1] = 0x02 if s < n_unl else 0x00
    return bytes(out)


def _get_bag_base_slots(cid: int, target_cnt: int = 0) -> tuple[int, dict[str, tuple[int, int]], list[int]]:
    """Parse base LP CID=203 (Items) or CID=144 (Crafting) into (slot_cnt, prefab->(slot, qty), free_slots)."""
    intl = comp40_is_intl()
    ckey = (intl, int(cid))
    if ckey in _BAG_BASE_SLOTS_CACHE:
        cnt0, pm0, fs0 = _BAG_BASE_SLOTS_CACHE[ckey]
        if target_cnt > cnt0:
            return int(target_cnt), pm0, list(fs0) + list(range(cnt0, int(target_cnt)))
        return cnt0, pm0, fs0
    raw = load_base_lp_components().get(cid, b"")
    if not intl and raw:
        raw = _sanitize_cn1044_bag_comp(cid, raw)
    if len(raw) < 6 or raw[:2] != b"\x3e\xae":
        return 0, {}, []
    cnt, pos = pc.uleb_dec(raw, 2)
    if pos >= len(raw) or raw[pos] != 0x00:
        return cnt, {}, []
    pos += 1
    prefab_map: dict[str, tuple[int, int]] = {}
    free_slots: list[int] = []
    for s in range(cnt):
        tag, pos = pc.uleb_dec(raw, pos)
        if tag != ((s << 4) | 4) or raw[pos] != 0x5E:
            break
        pos += 1
        ulen, pos = pc.uleb_dec(raw, pos)
        blob = raw[pos:pos + ulen]
        pos += ulen
        if raw[pos] != 0x10:
            break
        pos += 1
        qty_zz, pos = pc.uleb_dec(raw, pos)
        if raw[pos] != 0x1E:
            break
        pos += 1
        qty = (qty_zz >> 1) ^ -(qty_zz & 1)
        if ulen <= 1 and qty == 0:
            free_slots.append(s)
        else:
            m = re.search(rb"\x08[\x01-\x7f]([a-z][a-z0-9_/\[\].-]+)", blob[:140])
            if m:
                prefab = m.group(1).decode("ascii", "ignore")
                if prefab and prefab not in prefab_map:
                    prefab_map[prefab] = (s, qty)
    res = (cnt, prefab_map, free_slots)
    _BAG_BASE_SLOTS_CACHE[ckey] = res
    if target_cnt > cnt:
        return int(target_cnt), prefab_map, list(free_slots) + list(range(cnt, int(target_cnt)))
    return res


_ITEM_LOC_NAME_CACHE: dict[tuple[bool, str], str] = {}
_EQUIP_LOOT_POOL_CACHE: dict[bool, dict[str, list[tuple[str, str, str]]]] = {}

CLASS_WEAPON_LOOT_CAT: dict[int, str] = {
    0: "weapon_melee",   # Knight
    1: "weapon_pistol",  # Gunslinger
    2: "weapon_staff",   # Fae Trickster
    3: "weapon_staff",   # Dracolyte
    4: "weapon_melee",   # Neon Ninja
    5: "weapon_melee",   # Candy Barbarian
    6: "weapon_staff",   # Ice Sage
    7: "weapon_bow",     # Shadow Hunter
    8: "weapon_pistol",  # Pirate Captain
    9: "weapon_bow",     # Boomeranger
    10: "weapon_staff",  # Tomb Raiser
    11: "weapon_spear",  # Lunar Lancer
    12: "weapon_spear",  # Revenant
    13: "weapon_staff",  # Chloromancer
    14: "weapon_pistol", # Dino Tamer
    15: "weapon_fist",   # Vanguardian
    16: "weapon_bow",    # Bard
    17: "weapon_bow",    # Solarion
}

_LOOT_DROP_OUTER_C5 = bytes.fromhex(
    "3002ae040000140000803f24000000003c34000000000000000000000000440000803f540000803fbe062e0008"
    "1e50026400000000740000003f840100000000940100000000a00100b00120c00110ec01340000000000000000000000001e"
)
_LOOT_DROP_OUTER_C9 = bytes.fromhex("0800be012e0008280038004800580060001e")
_LOOT_DROP_OUTER_C21 = bytes.fromhex("0c34f628dc3e0000803ff628dc3e1e")
_EQUIP_SUB_C65: dict[str, bytes] = {
    "weapon": bytes.fromhex(
        "0000be01ae02000400001002240000a04138004600000000000000005002640000000070008401000000001e"
        "14001e1002240000404038004600000000000000005002640000000070008401000000001e08300040011e"
    ),
    "hat": bytes.fromhex(
        "0008be01ae02000400041002240000384238004600000000000000005002640000000070008401000000001e"
        "14002c1002240000a04038004600000000000000005002640000000070008401000000001e08300040011e"
    ),
    "face": bytes.fromhex(
        "000abe01ae02000400041002240000384238004600000000000000005002640000000070008401000000001e"
        "1400081002240000004138004600000000000000005002640000000070008401000000001e08300040011e"
    ),
}
_EQUIP_SUB_C128: dict[str, bytes] = {
    "weapon": bytes.fromhex(
        "0000100020003002be042e000850f2928c77600a7000be08ae02000400001400000000240000803f3002400270008401"
        "0000a041940100000c421e14001e1400000000240000803f3002400070028401000000409401000000401e08980100a80100b00100c001001e"
    ),
    "hat": bytes.fromhex(
        "0000100020003002be042e000850cbdd95cb08600a7000be08ae02000400041400000000240000803f3002400270008401"
        "00003842940100008a421e14002c1400000000240000803f30024000700084010000a04094010000a0401e08980100a80100b00100c001001e"
    ),
    "face": bytes.fromhex(
        "0000100020003002be042e000850a0f1e1d709600a7000be08ae02000400041400000000240000803f3002400270008401"
        "00003842940100008a421e1400081400000000240000803f3002400070008401000000419401000060411e08980100a80100b00100c001001e"
    ),
}
_EQUIP_SLOT_TYPE_BYTE = {"weapon": b"\x0a", "hat": b"\x18", "face": b"\x1a"}
_LP_SPAWN_202_66_CACHE: dict[tuple, tuple[bytes, bytes]] = {}
_UNLOCKED_C222_BASE_CACHE: dict[tuple[bool, bytes], bytes] = {}


_CN1044_ZH_LOC_CACHE: dict[str, str] | None = None
_CN1044_ZH_LOC_LOCK = __import__("threading").Lock()
_CN_FALLBACK_ZH_NAMES: dict[str, str] = {
    "flux": "原晶",
    "glim": "微光",
    "cubit": "原晶币",
    "credit": "彩币",
    "chaoscore": "混沌核心",
    "dragoncoin": "龙币",
    "goldensoul": "金魂",
    "crystalline_core": "晶石核心",
    "ore_common": "塑形石矿",
    "ore_uncommon": "蓝晶矿",
    "ore_rare": "限晶矿",
    "ore_fire": "原初之炎",
    "ore_ice": "冰川碎片",
    "ore_sky": "辉光碎片",
    "ore_cinnabar": "朱砂矿",
    "radiantshard": "光辉碎片",
    "bomb": "炸弹",
    "lure": "鱼饵",
    "boot": "旧靴子",
    "warpseed": "格利姆",
    "robotparts": "机械零件",
    "builderite": "建造石",
    "faeriedust": "仙灵尘",
    "enchwood": "附魔木",
    "cupcake": "纸杯蛋糕",
    "bones": "骨头",
    "dragonflame": "龙炎",
    "shadowshard": "暗影碎片",
    "shadowsoul": "暗影魂",
    "titansoul": "泰坦魂",
    "ancientgears": "远古齿轮",
    "plasmium": "等离子体",
    "sunsap": "日耀汁液",
    "bamboo": "竹子",
    "prism": "完美棱镜",
}


def _get_cn1044_zh_loc_map() -> dict[str, str]:
    """Lazy-load & disk-cache all `$key -> 中文` localization pairs from Client1044/languages/zh-cn."""
    global _CN1044_ZH_LOC_CACHE
    if _CN1044_ZH_LOC_CACHE is not None:
        return _CN1044_ZH_LOC_CACHE
    with _CN1044_ZH_LOC_LOCK:
        if _CN1044_ZH_LOC_CACHE is not None:
            return _CN1044_ZH_LOC_CACHE
        lang_dir = os.path.join(_CN_CLIENT_DIR, "languages", "zh-CN")
        if not os.path.isdir(lang_dir):
            lang_dir = os.path.join(_CN_CLIENT_DIR, "languages", "zh-cn")
        tfi_p = os.path.join(lang_dir, "index.tfi")
        cache_p = os.path.join(BASE_DIR, "data", "cn1044_zh_loc_cache.pkl")
        sig = None
        if os.path.isfile(tfi_p):
            st = os.stat(tfi_p)
            sig = (int(st.st_size), int(st.st_mtime_ns))
        if os.path.isfile(cache_p):
            try:
                import pickle
                cached = pickle.load(open(cache_p, "rb"))
                if isinstance(cached, tuple) and len(cached) == 2 and cached[0] == sig and isinstance(cached[1], dict):
                    _CN1044_ZH_LOC_CACHE = cached[1]
                    return _CN1044_ZH_LOC_CACHE
            except Exception:
                pass
        loc_map: dict[str, str] = {}
        if os.path.isfile(tfi_p):
            try:
                tfi = open(tfi_p, "rb").read()
                tfa_cache: dict[str, dict[str, bytes]] = {}
                p = 0
                while p < len(tfi):
                    nl, p = pc.uleb_dec(tfi, p)
                    nm = tfi[p:p + nl].decode("ascii", "ignore")
                    p += nl
                    for _ in range(4):
                        _, p = pc.uleb_dec(tfi, p)
                    if not nm.endswith(".binfab"):
                        continue
                    rb = _load_tfa_binfab(lang_dir, tfa_cache, nm[:-7])
                    if not rb:
                        continue
                    i = 0
                    n = len(rb)
                    while i < n - 4:
                        if rb[i] == 0x08:
                            try:
                                kl, p1 = pc.uleb_dec(rb, i + 1)
                                if 2 <= kl <= 160 and p1 + kl < n and rb[p1] == ord("$"):
                                    k = rb[p1:p1 + kl].decode("ascii")
                                    p2 = p1 + kl
                                    if p2 < n and rb[p2] == 0x18:
                                        vl, p3 = pc.uleb_dec(rb, p2 + 1)
                                        if 0 <= vl <= 2000 and p3 + vl <= n:
                                            loc_map[k] = rb[p3:p3 + vl].decode("utf-8", errors="ignore")
                                            i = p3 + vl
                                            continue
                            except Exception:
                                pass
                        i += 1
            except Exception:
                pass
        try:
            import pickle
            os.makedirs(os.path.dirname(cache_p), exist_ok=True)
            tmp_p = cache_p + ".tmp"
            pickle.dump((sig, loc_map), open(tmp_p, "wb"), protocol=pickle.HIGHEST_PROTOCOL)
            os.replace(tmp_p, cache_p)
        except Exception:
            pass
        _CN1044_ZH_LOC_CACHE = loc_map
        return _CN1044_ZH_LOC_CACHE


def localize_toast_label_cn(raw_label: str) -> str:
    """Guarantee bottom-right toast label in CN mode resolves to a valid CN `$key` or readable Chinese string."""
    s = str(raw_label or "").strip()
    if not s or comp40_is_intl():
        return s
    if s.startswith("$"):
        zh_map = _get_cn1044_zh_loc_map()
        if s in zh_map:
            return s
        low = s.lower()
        for k_tok, zh_val in _CN_FALLBACK_ZH_NAMES.items():
            if k_tok in low:
                return zh_val
        if "recipe" in low:
            return "配方卷轴"
        if "fish" in low:
            return "珍稀鱼类"
        if "mount" in low:
            return "坐骑"
        if "wings" in low:
            return "滑翔翼"
        if "pet" in low:
            return "宠物"
        if "costume" in low or "skin" in low:
            return "职业服装"
        if "loot_" in low or "equipment" in low:
            return "装备样式"
        return "战利品"
    if any("\u4e00" <= ch <= "\u9fff" for ch in s):
        return s
    return get_item_loc_name(s)


def _currency_loc_name(kind: str) -> str:
    """Return active client localization key or Chinese name for Flux / Glim."""
    k = str(kind or "").lower()
    if comp40_is_intl():
        if k == "glim":
            return "$prefabs_item_currency_progression_glim_item_name"
        return "$prefabs_item_currency_progression_flux_item_name"
    if k == "glim":
        return "微光"
    return "$prefabs_item_crafting_flux_item_name"


def _is_active_item_valid(prefab: str) -> bool:
    """Return True if item prefab exists in the active client's archives."""
    p = str(prefab or "").strip()
    if not p:
        return False
    if comp40_is_intl():
        return (not os.path.isdir(_CLIENT461_DIR)) or (_load_client461_binfab(p) is not None)
    return is_cn1044_valid_prefab(p) and (
        (not os.path.isdir(_CN_CLIENT_DIR)) or (_load_cn1044_binfab(p) is not None)
    )


def get_item_loc_name(prefab: str) -> str:
    """Resolve exact active client `$prefabs_*_name` localization key (or Chinese fallback in CN 1.0.1044)."""
    p = str(prefab or "").strip()
    if not p:
        return _currency_loc_name("flux")
    is_intl = comp40_is_intl()
    ckey = (is_intl, p)
    if ckey in _ITEM_LOC_NAME_CACHE:
        return _ITEM_LOC_NAME_CACHE[ckey]
    if p in ("item/crafting/flux", "item/currency/progression/flux"):
        res = _currency_loc_name("flux")
        _ITEM_LOC_NAME_CACHE[ckey] = res
        return res
    if p in ("item/crafting/glim", "item/currency/progression/glim"):
        res = _currency_loc_name("glim")
        _ITEM_LOC_NAME_CACHE[ckey] = res
        return res
    cand_keys: list[str] = []
    bf = _load_active_binfab(p)
    if bf:
        m = re.search(rb"\$prefabs_[A-Za-z0-9_\[\]-]+_name", bf)
        if m:
            cand_keys.append(m.group(0).decode("ascii", "ignore"))
    norm = p.replace("/", "_")
    cand_keys.append(f"$prefabs_{norm}_item_name")
    cand_keys.append(f"$prefabs_{norm}_name")
    if is_intl:
        res = cand_keys[0]
    else:
        zh_map = _get_cn1044_zh_loc_map()
        res = ""
        for ck in cand_keys:
            if ck in zh_map:
                res = ck
                break
        if not res:
            low_p = p.lower()
            stem = low_p.rsplit("/", 1)[-1]
            if stem in _CN_FALLBACK_ZH_NAMES:
                res = _CN_FALLBACK_ZH_NAMES[stem]
            elif low_p.startswith("item/recipe/"):
                res = "配方卷轴"
            elif low_p.startswith("item/fish/"):
                res = "珍稀鱼类"
            elif low_p.startswith("collections/mount/") or low_p.startswith("item/mount/"):
                res = "坐骑"
            elif low_p.startswith("collections/wings/") or low_p.startswith("item/wings/"):
                res = "滑翔翼"
            elif low_p.startswith("collections/pet/") or low_p.startswith("item/pet/"):
                res = "宠物"
            elif low_p.startswith("collections/costume/") or "costume" in low_p:
                res = "职业服装"
            elif low_p.startswith("collections/boat/"):
                res = "船只"
            elif low_p.startswith("collections/magrider/"):
                res = "磁悬浮车"
            elif low_p.startswith("collections/flask/"):
                res = "魔药瓶"
            elif low_p.startswith("item/lootbox/"):
                res = "战利品宝箱"
            elif "equipment_" in low_p:
                res = "装备样式"
            else:
                for k_tok, zh_val in _CN_FALLBACK_ZH_NAMES.items():
                    if k_tok in low_p:
                        res = zh_val
                        break
                if not res:
                    res = "战利品"
    _ITEM_LOC_NAME_CACHE[ckey] = res
    return res


def _load_461_equipment_loot_pool() -> dict[str, list[tuple[str, str, str]]]:
    """Return verified Client461/CN1044 equipment loot items `(blueprint, loc_name, loc_desc)` per category."""
    is_intl = comp40_is_intl()
    cached = _EQUIP_LOOT_POOL_CACHE.get(is_intl)
    if cached is not None:
        return cached
    if is_intl:
        fallbacks: dict[str, list[tuple[str, str, str]]] = {
            "weapon_melee": [("equipment_weapon_1h_sword_club_neon.blueprint", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_club_neon_name", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_club_neon_desc")],
            "weapon_bow": [("equipment_weapon_bow_club_neon.blueprint", "$prefabs_loot_Weapon_Bow_equipment_weapon_bow_club_neon_name", "$prefabs_loot_Weapon_Bow_equipment_weapon_bow_club_neon_desc")],
            "weapon_pistol": [("equipment_weapon_pistol_club_neon.blueprint", "$prefabs_loot_Weapon_Pistol_equipment_weapon_pistol_club_neon_name", "$prefabs_loot_Weapon_Pistol_equipment_weapon_pistol_club_neon_desc")],
            "weapon_staff": [("equipment_weapon_staff_chloromancer_yellow.blueprint", "$prefabs_loot_Weapon_Staff_equipment_weapon_staff_chloromancer_yellow_name", "$prefabs_loot_Weapon_Staff_equipment_weapon_staff_chloromancer_yellow_desc")],
            "weapon_spear": [("equipment_weapon_1h_spear_lunarlancer_blackred.blueprint", "$prefabs_loot_Weapon_Spear_equipment_weapon_1h_spear_lunarlancer_blackred_name", "$prefabs_loot_Weapon_Spear_equipment_weapon_1h_spear_lunarlancer_blackred_desc")],
            "weapon_fist": [("equipment_weapon_fist_030.blueprint", "$prefabs_loot_Weapon_Fist_equipment_weapon_fist_030_name", "$prefabs_loot_Weapon_Fist_equipment_weapon_fist_030_desc")],
            "hat": [("equipment_hat_chicken_001.blueprint", "$prefabs_loot_Hat_8_14_name", "$prefabs_loot_Hat_8_14_desc")],
            "face": [("equipment_face_mask_fishing_winter_001.blueprint", "$prefabs_loot_Face_22_0_name", "$prefabs_loot_Face_22_0_desc")],
        }
        _, valid_bps = load_intl461_valid_assets()
    else:
        fallbacks = {
            "weapon_melee": [("equipment_weapon_1h_sword_001.blueprint", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_001_name", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_001_desc")],
            "weapon_bow": [("equipment_weapon_bow_001[destral].blueprint", "$prefabs_loot_Weapon_Bow_equipment_weapon_bow_001[destral]_name", "$prefabs_loot_Weapon_Bow_equipment_weapon_bow_001[destral]_desc")],
            "weapon_pistol": [("equipment_weapon_pistol_001.blueprint", "$prefabs_loot_Weapon_Pistol_equipment_weapon_pistol_001_name", "$prefabs_loot_Weapon_Pistol_equipment_weapon_pistol_001_desc")],
            "weapon_staff": [("equipment_weapon_staff_001.blueprint", "$prefabs_loot_Weapon_Staff_equipment_weapon_staff_001_name", "$prefabs_loot_Weapon_Staff_equipment_weapon_staff_001_desc")],
            "weapon_spear": [("equipment_weapon_1h_spear_001[burningphoenix].blueprint", "$prefabs_loot_Weapon_Spear_equipment_weapon_1h_spear_001[burningphoenix]_name", "$prefabs_loot_Weapon_Spear_equipment_weapon_1h_spear_001[burningphoenix]_desc")],
            "weapon_fist": [("equipment_weapon_1h_sword_001.blueprint", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_001_name", "$prefabs_loot_Weapon_Melee_equipment_weapon_1h_sword_001_desc")],
            "hat": [("equipment_hat_001.blueprint", "$prefabs_loot_Hat_001_name", "$prefabs_loot_Hat_001_desc")],
            "face": [("equipment_face_bandana_001.blueprint", "$prefabs_loot_Face_bandana_001_name", "$prefabs_loot_Face_bandana_001_desc")],
        }
        _, valid_bps, _ = load_cn1044_valid_assets()
    pool: dict[str, list[tuple[str, str, str]]] = {}
    pat = re.compile(
        rb"(equipment_[A-Za-z0-9_\[\]-]+\.blueprint).{1,12}(\$prefabs_loot_[A-Za-z0-9_\[\]-]+_name).{1,12}(\$prefabs_loot_[A-Za-z0-9_\[\]-]+_desc)"
    )
    for cat, fb in fallbacks.items():
        items: list[tuple[str, str, str]] = []
        bf = _load_active_binfab(f"loot/{cat}")
        if bf:
            for m in pat.finditer(bf):
                bp = m.group(1).decode("ascii", "ignore")
                nm = m.group(2).decode("ascii", "ignore")
                ds = m.group(3).decode("ascii", "ignore")
                if valid_bps and bp.lower() not in valid_bps:
                    continue
                items.append((bp, nm, ds))
                if len(items) >= 32:
                    break
        pool[cat] = items if items else list(fb)
    _EQUIP_LOOT_POOL_CACHE[is_intl] = pool
    return pool


def build_equipment_item_blob(
    slot_kind: str,
    blueprint: str,
    loc_name: str,
    loc_desc: str,
    gear_tag: str = "",
    uid_int: int = 0,
) -> bytes:
    """Build authentic `01 01 36 <uid> <len> <comps>` equipment item blob matching `hub_primary.raw [7941/8773/8854]`."""
    sk = "weapon" if slot_kind not in ("hat", "face") else slot_kind
    bpb = str(blueprint).encode("ascii", "ignore")
    nmb = str(loc_name).encode("ascii", "ignore")
    dsb = str(loc_desc or loc_name).encode("ascii", "ignore")
    if not gear_tag:
        gear_tag = "Gear Hat" if sk == "hat" else ("Gear Face" if sk == "face" else "Gear Weapon Bow")
    gtb = str(gear_tag).encode("ascii", "ignore")

    c0 = b"\x08\x00\x20\x04\x1e"
    c37 = (
        b"\x08" + pc.uleb_enc(len(bpb)) + bpb
        + bytes.fromhex("14abaaaa3d20023c3400000000000000000000000040001e")
    )
    slot_b = _EQUIP_SLOT_TYPE_BYTE.get(sk, b"\x0a")
    c49 = (
        b"\x18" + pc.uleb_enc(len(nmb)) + nmb
        + b"\x28\x09Equipment"
        + b"\x58" + pc.uleb_enc(len(dsb)) + dsb
        + bytes.fromhex("6800800100900102a001")
        + slot_b
        + bytes.fromhex("c00100d00100e00102f00100800200900202a00202b00202c00201d00200e00201f002008003029003001e")
    )
    c65 = _EQUIP_SUB_C65[sk]
    c128_src = _EQUIP_SUB_C128[sk]
    _, u_end = pc.uleb_dec(c128_src, 14)
    seed_val = ((int(uid_int) ^ zlib.crc32(bpb)) & 0x7FFFFFFF) << 1
    c128 = c128_src[:14] + pc.uleb_enc(seed_val) + c128_src[u_end:]
    c106 = b"\x3e\x08\x00\x08\xbe\x01\x18\x00\x04" + pc.uleb_enc(len(gtb)) + gtb + b"\x08\x1e"
    c221 = b"\x1e"

    comp_list = pc.encode_comp_list([
        pc.Component(0, c0),
        pc.Component(37, c37),
        pc.Component(49, c49),
        pc.Component(65, c65),
        pc.Component(128, c128),
        pc.Component(106, c106),
        pc.Component(221, c221),
    ])
    return b"\x01\x01\x36" + pc.uleb_enc(max(0, int(uid_int))) + pc.uleb_enc(len(comp_list)) + comp_list


def build_ground_equipment_drop_spawn_msg(
    drop_eid: int,
    owner_eid: int,
    item_blob: bytes,
    x: float,
    y: float,
    z: float,
    vx: float = 0.0,
    vy: float = 7.2,
    vz: float = 0.0,
) -> bytes:
    """Build authentic 0x0c31a170 3D equipment ground loot drop (`prefab_id=46`, `CID=63`)."""
    c0 = (
        bytes.fromhex("080020041e06000000000000000014cdcc8c3f26")
        + struct.pack("<Q", int(owner_eid) & 0xFFFFFFFFFFFFFFFF)
        + bytes.fromhex("40025800de06")
        + pc.uleb_enc(len(item_blob))
        + item_blob
        + bytes.fromhex("700086010000000000000000980100a80100b00100c4010000803fd801001e")
    )
    c23 = bytearray(build_cid23_transform(x, y, z, vx, vy, vz, yaw=0.0))
    c23[29:33] = bytes.fromhex("3433ffc1")  # gravity -31.9 (matching capture 0x3b149)
    c23[34:38] = bytes.fromhex("713d8a3e")  # bounce 0.27
    eb = pc.EntityBlob(
        prefab_id=46,
        eid=int(drop_eid),
        components=[
            pc.Component(0, c0),
            pc.Component(23, bytes(c23)),
            pc.Component(63, b"\x1e"),
            pc.Component(48, b"\x1e"),
            pc.Component(9, _LOOT_DROP_OUTER_C9),
            pc.Component(21, _LOOT_DROP_OUTER_C21),
            pc.Component(5, _LOOT_DROP_OUTER_C5),
        ],
        has_header=True,
    )
    cx = (int(math.floor(x)) >> 4) << 4
    cy = (int(math.floor(y)) >> 4) << 4
    cz = (int(math.floor(z)) >> 4) << 4
    return pc.encode_entity_spawn(int(drop_eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)


DRAGON_CANNON_VFX_SPEC: dict[str, object] = {
    "ability": "abilities/dragon/friend_cannon",
    "prefab": "abilities/dragon/friend_cannon_projectile",
    "impact_prefab": "abilities/dragon/friend_cannon_explosion",
    "mode": "projectile",
    "attack_type": "ranged",
    "range": 42.0,
    "speed": 34.0,
    "aoe_radius": 6.5,
    "crater_radius": 3.5,
    "life": 1.35,
    "max_targets": 8,
}

_DRAGON_CANNON_SPEC_CACHE: dict[tuple[bool, str, str], dict[str, object]] = {}


def is_dragon_mount(mount_prefab: str) -> bool:
    """Return True if the equipped mount prefab is a fireball-spitting dragon mount."""
    low = str(mount_prefab or "").strip().lower()
    if not low or low == "collections/mount":
        return False
    if "dragon" in low:
        return True
    raw = _load_active_binfab(mount_prefab)
    return bool(raw and b"abilities/dragon/" in raw)


def get_dragon_cannon_spec(mount_prefab: str = "", ability_hint: str = "") -> dict[str, object]:
    """Resolve the equipped dragon mount's projectile + explosion VFX from active client `.binfab`."""
    mp = str(mount_prefab or "").strip()
    ah = str(ability_hint or "").strip()
    ckey = (comp40_is_intl(), mp.lower(), ah.lower())
    cached = _DRAGON_CANNON_SPEC_CACHE.get(ckey)
    if cached is not None:
        return dict(cached)

    spec = dict(DRAGON_CANNON_VFX_SPEC)
    cannon_ab = ""
    candidates: list[str] = []
    if ah and "abilities/dragon/" in ah.lower():
        candidates.append(ah.rstrip("0"))
        candidates.append(ah)
    if mp:
        slot_map_mp = _extract_mount_ability_slots(mp)
        if 29 in slot_map_mp and slot_map_mp[29] not in candidates:
            candidates.append(slot_map_mp[29])
        elif 35 in slot_map_mp and slot_map_mp[35] not in candidates:
            candidates.append(slot_map_mp[35])
        mraw = _load_active_binfab(mp)
        if mraw:
            for m in re.findall(rb"abilities/dragon/[A-Za-z0-9_]+cannon[A-Za-z0-9_]*", mraw):
                ms = m.decode("ascii", "ignore")
                if ms not in candidates:
                    candidates.append(ms)
                if ms.endswith("0") and ms[:-1] not in candidates:
                    candidates.append(ms[:-1])
            # Fallback: include non-periodic dragon abilities from binfab if no *cannon* entry matched
            for m in re.findall(rb"abilities/dragon/[A-Za-z0-9_]+", mraw):
                ms = m.decode("ascii", "ignore")
                low_ms = ms.lower()
                if any(skip in low_ms for skip in ("periodic", "passive", "explosion", "projectile")):
                    continue
                if ms not in candidates:
                    candidates.append(ms)
                if ms.endswith("0") and ms[:-1] not in candidates:
                    candidates.append(ms[:-1])

    for cand in candidates:
        cand_clean = cand.strip().strip("/")
        if _load_active_binfab(cand_clean) is not None:
            cannon_ab = cand_clean
            break
    if not cannon_ab and mp:
        low_mp = mp.lower()
        base_nm = low_mp.rsplit("/", 1)[-1]
        if base_nm.startswith("dragon_"):
            stem = base_nm[len("dragon_"):]
            for cand in (f"abilities/dragon/{stem}_cannon", f"abilities/dragon/{stem}_fireball"):
                if _load_active_binfab(cand) is not None:
                    cannon_ab = cand
                    break

    if cannon_ab:
        spec["ability"] = cannon_ab
        craw = _load_active_binfab(cannon_ab)
        _vfx_ok = (lambda pf, md: _is_safe_spawnable_vfx_prefab(pf, md)) if comp40_is_intl() else (lambda pf, md: is_cn1044_valid_prefab(pf))
        if craw:
            for sub in re.findall(rb"abilities/dragon/[A-Za-z0-9_]+", craw):
                sp = sub.decode("ascii", "ignore")
                if "projectile" in sp and _vfx_ok(sp, "projectile"):
                    spec["prefab"] = sp
                elif "explosion" in sp and _vfx_ok(sp, "explosion"):
                    spec["impact_prefab"] = sp
        # Also infer explosion sibling next to <prefix>_cannon if not embedded directly
        expl_cand = cannon_ab + "_explosion"
        if _vfx_ok(expl_cand, "explosion"):
            spec["impact_prefab"] = expl_cand
        proj_cand = cannon_ab + "_projectile"
        if spec["prefab"] == DRAGON_CANNON_VFX_SPEC["prefab"] and _vfx_ok(proj_cand, "projectile"):
            spec["prefab"] = proj_cand

    _DRAGON_CANNON_SPEC_CACHE[ckey] = dict(spec)
    return dict(spec)

BOMB_ITEM_VFX_SPEC: dict[str, object] = {
    "prefab": "abilities/item/bomb_projectile",
    "explosion_prefab": "abilities/item/bomb_explosion",
    "mode": "projectile",
    "attack_type": "ground_aoe",
    "range": 22.0,
    "speed": 26.0,
    "gravity": -46.0,
    "aoe_radius": 5.5,
    "crater_radius": 3.5,
    "life": 1.4,
    "max_targets": 8,
}


def get_npc_ranged_vfx_prefab(mob_label: str) -> str:
    """Return authentic captured 461 NPC projectile prefab matching mob archetype."""
    low = str(mob_label or "").lower()
    if any(k in low for k in ("neon", "bot", "robot", "steambot", "turret", "ampcannon")):
        return "abilities/npc/neon_basic_attack_shoot_bullet"
    if any(k in low for k in ("bee", "firefly", "dragon", "wasp", "moth")):
        return "abilities/npc/firefly_shoot_bullet"
    return "abilities/npc/darkfae_shoot_bullet"


# Materialized 0x0c31a170 ability VFX catalog across all 18 classes (every non-bomb prefab audited for CID=89 block_damage=0 & child-safe)
CLASS_SKILL_VFX_MAP: dict[int, dict[str, dict[str, object]]] = {
    0: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 5.0, "speed": 0.0, "aoe_radius": 3.5, "life": 0.65, "max_targets": 3},
        "m2":     {"prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "mode": "explosion", "attack_type": "melee", "range": 6.5, "speed": 0.0, "aoe_radius": 6.0, "life": 0.95, "max_targets": 5},
        "skill1": {"prefab": "abilities/crimefighter/transform_ranged_knockback", "mode": "explosion", "attack_type": "self_aoe", "range": 7.5, "speed": 0.0, "aoe_radius": 7.0, "life": 1.0, "max_targets": 6},
        "ult":    {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.0, "speed": 0.0, "aoe_radius": 7.5, "life": 1.4, "max_targets": 6},
    },
    1: {
        "basic":  {"prefab": "abilities/gunslinger/revamp/basic_shoot_bullet", "mode": "projectile", "attack_type": "ranged", "range": 24.0, "speed": 36.0, "aoe_radius": 2.5, "life": 0.85, "max_targets": 1},
        "m2":     {"prefab": "abilities/gunslinger/revamp/charge_shot_nocharge_bullet", "impact_prefab": "abilities/delve/boss/luna/pistol_spray_explosion", "mode": "projectile", "attack_type": "ranged", "range": 25.0, "speed": 32.0, "aoe_radius": 6.0, "life": 1.05, "max_targets": 5},
        "skill1": {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.0, "speed": 0.0, "aoe_radius": 6.5, "life": 0.95, "max_targets": 5},
        "ult":    {"prefab": "abilities/equipment/solaroff/wildfae_chargeupshot_bullet", "impact_prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "projectile", "attack_type": "ranged", "range": 26.0, "speed": 34.0, "aoe_radius": 7.5, "life": 1.25, "max_targets": 6},
    },
    2: {
        "basic":  {"prefab": "abilities/trickster/bullet_basic_attack", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 34.0, "aoe_radius": 2.5, "life": 0.85, "max_targets": 1},
        "m2":     {"prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "explosion", "attack_type": "self_aoe", "range": 6.0, "speed": 0.0, "aoe_radius": 6.0, "life": 1.8, "max_targets": 4},
        "skill1": {"prefab": "abilities/trickster/bullet_basic_attack_debuffed", "impact_prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 24.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "ult":    {"prefab": "abilities/trickster/summon_turrets_effect_turret_bullet", "impact_prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 34.0, "aoe_radius": 7.5, "life": 1.2, "max_targets": 6},
    },
    3: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 7.0, "speed": 0.0, "aoe_radius": 4.5, "life": 0.75, "max_targets": 3},
        "m2":     {"prefab": "abilities/equipment/solaroff/wildfae_shoot_bullet", "impact_prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 28.0, "aoe_radius": 6.0, "life": 1.0, "max_targets": 4},
        "skill1": {"prefab": "abilities/dracolyte/idol_bomb_effect_projectile", "impact_prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "projectile", "attack_type": "ranged", "range": 18.0, "speed": 22.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "ult":    {"prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.0, "speed": 0.0, "aoe_radius": 7.5, "life": 1.5, "max_targets": 6},
    },
    4: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 5.0, "speed": 0.0, "aoe_radius": 3.4, "life": 0.55, "max_targets": 2},
        "m2":     {"prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "shuriken_prefab": "abilities/neonninja/shadow_flip_effect_bullet_3", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 6.5, "speed": 0.0, "aoe_radius": 6.0, "life": 1.4, "max_targets": 4},
        "skill1": {"prefab": "abilities/neonninja/shadow_flip_effect_big_bullet_3", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 38.0, "aoe_radius": 6.0, "life": 1.0, "max_targets": 5},
        "ult":    {"prefab": "abilities/neonninja/mark_for_death_effect_bullet", "impact_prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 42.0, "aoe_radius": 7.5, "life": 1.1, "max_targets": 6},
    },
    5: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 5.2, "speed": 0.0, "aoe_radius": 3.8, "life": 0.75, "max_targets": 3},
        "m2":     {"prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 6.5, "speed": 0.0, "aoe_radius": 6.5, "life": 1.0, "max_targets": 5},
        "skill1": {"prefab": "abilities/crimefighter/transform_ranged_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.5, "speed": 0.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "ult":    {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 20.0, "speed": 0.0, "aoe_radius": 8.0, "life": 1.8, "max_targets": 6},
    },
    6: {
        "basic":  {"prefab": "abilities/icemage/basic_attack_effect_bullet", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 34.0, "aoe_radius": 3.5, "life": 0.85, "max_targets": 2},
        "m2":     {"prefab": "abilities/delve/boss/manta/iciclespawn_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 21.0, "speed": 0.0, "aoe_radius": 6.5, "life": 1.05, "max_targets": 5},
        "skill1": {"prefab": "abilities/battleroyale/icesnareball_effect_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 21.0, "speed": 0.0, "aoe_radius": 7.5, "life": 1.4, "max_targets": 6},
        "ult":    {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.0, "speed": 0.0, "aoe_radius": 7.5, "life": 1.5, "max_targets": 5},
    },
    7: {
        "basic":  {"prefab": "abilities/shadowhunter/revamp/basic_attack_fast_bullet", "mode": "projectile", "attack_type": "ranged", "range": 25.0, "speed": 42.0, "aoe_radius": 2.5, "life": 0.8, "max_targets": 1},
        "m2":     {"prefab": "abilities/shadowhunter/revamp/sacred_bullet", "mode": "projectile", "attack_type": "ranged", "range": 26.0, "speed": 44.0, "aoe_radius": 6.0, "life": 1.0, "max_targets": 4},
        "skill1": {"prefab": "abilities/shadowhunter/revamp/sun_snare_effect_projectile", "impact_prefab": "abilities/shadowhunter/shadowmark_basic_fast_explosion_explosion", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 26.0, "aoe_radius": 7.0, "life": 1.2, "max_targets": 5},
        "ult":    {"prefab": "abilities/shadowhunter/revamp/sacred_bullet", "mode": "projectile", "attack_type": "ranged", "range": 26.0, "speed": 48.0, "aoe_radius": 8.0, "life": 1.2, "max_targets": 6},
    },
    8: {
        "basic":  {"prefab": "abilities/piratelord/cannon_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 32.0, "aoe_radius": 3.5, "life": 0.85, "max_targets": 2},
        "m2":     {"prefab": "abilities/piratelord/cannon_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 30.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "skill1": {"prefab": "abilities/piratelord/pirate_dummy_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 24.0, "aoe_radius": 6.5, "life": 1.2, "max_targets": 4},
        "ult":    {"prefab": "abilities/piratelord/man_o_war_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 24.0, "aoe_radius": 8.5, "life": 1.5, "max_targets": 6},
    },
    9: {
        "basic":  {"prefab": "abilities/adventurer/revamp/basic_attack_bow_bullet", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 36.0, "aoe_radius": 2.5, "life": 0.8, "max_targets": 1},
        "m2":     {"prefab": "abilities/adventurer/revamp/basic_attack_bow_bullet_bomb", "impact_prefab": "abilities/adventurer/revamp/bomb_effect_explosion_bow", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 30.0, "aoe_radius": 6.0, "life": 1.1, "max_targets": 5},
        "skill1": {"prefab": "abilities/adventurer/revamp/bomb_effect_projectile_bow", "impact_prefab": "abilities/adventurer/revamp/bomb_effect_explosion_bow", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 22.0, "gravity": -46.0, "aoe_radius": 7.0, "life": 1.15, "max_targets": 6},
        "ult":    {"prefab": "abilities/adventurer/revamp/random_throw_big_pot_effect_icicle", "impact_prefab": "abilities/delve/boss/manta/iciclespawn_explosion", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 24.0, "aoe_radius": 7.5, "life": 1.4, "max_targets": 6},
    },
    10: {
        "basic":  {"prefab": "abilities/equipment/use_flask_minionspawn_floateye_shoot_magic_bullet", "mode": "projectile", "attack_type": "ranged", "range": 15.0, "speed": 30.0, "aoe_radius": 4.0, "life": 0.8, "max_targets": 3},
        "m2":     {"prefab": "abilities/delve/boss/luna/moonlight_pillar_explode_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 18.0, "speed": 0.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "skill1": {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.0, "speed": 0.0, "aoe_radius": 6.5, "life": 1.2, "max_targets": 4},
        "ult":    {"prefab": "abilities/delve/boss/luna/moonlight_pillar_explode_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 18.0, "speed": 0.0, "aoe_radius": 8.0, "life": 1.6, "max_targets": 6},
    },
    11: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 6.0, "speed": 0.0, "aoe_radius": 3.8, "life": 0.7, "max_targets": 3},
        "m2":     {"prefab": "abilities/lunarlancer/revamp/spear_throw_grapple_effect_projectile", "impact_prefab": "abilities/delve/boss/luna/moonlight_pillar_explode_explosion", "mode": "projectile", "attack_type": "ranged", "range": 24.0, "speed": 38.0, "aoe_radius": 6.5, "life": 0.95, "max_targets": 5},
        "skill1": {"prefab": "abilities/item/holiday/moonshard_explosion", "mode": "explosion", "attack_type": "self_aoe", "range": 8.0, "speed": 0.0, "aoe_radius": 7.0, "life": 1.05, "max_targets": 5},
        "ult":    {"prefab": "abilities/delve/boss/luna/moonlight_pillar_explode_explosion", "mode": "explosion", "attack_type": "self_aoe", "range": 8.5, "speed": 0.0, "aoe_radius": 8.0, "life": 1.4, "max_targets": 6},
    },
    12: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 5.0, "speed": 0.0, "aoe_radius": 3.6, "life": 0.75, "max_targets": 3},
        "m2":     {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "melee", "range": 6.5, "speed": 0.0, "aoe_radius": 6.5, "life": 1.0, "max_targets": 5},
        "skill1": {"prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.5, "speed": 0.0, "aoe_radius": 7.0, "life": 1.15, "max_targets": 5},
        "ult":    {"prefab": "abilities/equipment/solaroff/wildfae_chargeupshot_bullet", "impact_prefab": "abilities/delve/boss/luna/moonlight_pillar_explode_explosion", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 24.0, "aoe_radius": 8.5, "life": 1.6, "max_targets": 6},
    },
    13: {
        "basic":  {"prefab": "abilities/chloromancer/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 34.0, "aoe_radius": 3.5, "life": 0.85, "max_targets": 2},
        "m2":     {"prefab": "abilities/chloromancer/seedling_effect_flower_fullhealth_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 21.0, "speed": 0.0, "aoe_radius": 7.0, "life": 1.2, "max_targets": 5},
        "skill1": {"prefab": "abilities/chloromancer/seedling_lasher_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 26.0, "aoe_radius": 6.5, "life": 1.1, "max_targets": 5},
        "ult":    {"prefab": "abilities/chloromancer/chloromancer_gatling_effect_projectile", "mode": "projectile", "attack_type": "ranged", "range": 22.0, "speed": 28.0, "aoe_radius": 8.0, "life": 1.5, "max_targets": 6},
    },
    14: {
        "basic":  {"prefab": "abilities/dinotamer/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 36.0, "aoe_radius": 3.0, "life": 0.8, "max_targets": 1},
        "m2":     {"prefab": "abilities/dinotamer/clever_snare_effect_projectile_large", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 28.0, "aoe_radius": 6.5, "life": 1.1, "max_targets": 5},
        "skill1": {"prefab": "abilities/dinotamer/meat_summon_projectile", "mode": "projectile", "attack_type": "ranged", "range": 20.0, "speed": 26.0, "aoe_radius": 7.0, "life": 1.15, "max_targets": 5},
        "ult":    {"prefab": "abilities/crimefighter/transform_ranged_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.0, "speed": 0.0, "aoe_radius": 7.5, "life": 1.5, "max_targets": 6},
    },
    15: {
        "basic":  {"prefab": "abilities/crimefighter/basic_attack_ranged_bullet_burst", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 40.0, "aoe_radius": 3.5, "life": 0.8, "max_targets": 2},
        "m2":     {"prefab": "abilities/crimefighter/transform_ranged_knockback", "mode": "explosion", "attack_type": "ranged", "range": 21.0, "speed": 0.0, "aoe_radius": 6.5, "life": 1.0, "max_targets": 5},
        "skill1": {"prefab": "abilities/crimefighter/transform_ranged_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.5, "speed": 0.0, "aoe_radius": 7.0, "life": 1.2, "max_targets": 5},
        "ult":    {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.5, "speed": 0.0, "aoe_radius": 8.0, "life": 1.4, "max_targets": 6},
    },
    16: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee", "range": 5.0, "speed": 0.0, "aoe_radius": 3.5, "life": 0.6, "max_targets": 3},
        "m2":     {"prefab": "abilities/equipment/use_flask_aoeknockback_knockback", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 7.0, "speed": 0.0, "aoe_radius": 6.5, "life": 1.0, "max_targets": 5},
        "skill1": {"prefab": "abilities/bard/singing_crystal_projectile", "mode": "projectile", "attack_type": "ranged", "range": 21.0, "speed": 32.0, "aoe_radius": 7.0, "life": 1.1, "max_targets": 5},
        "ult":    {"prefab": "abilities/gems/empyrean_barrier_explosion", "mode": "explosion", "attack_type": "self_aoe", "spawn_at": "self", "range": 8.5, "speed": 0.0, "aoe_radius": 8.0, "life": 1.4, "max_targets": 6},
    },
    17: {
        "basic":  {"prefab": "abilities/solarion/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged", "range": 24.0, "speed": 42.0, "aoe_radius": 3.5, "life": 0.8, "max_targets": 2},
        "m2":     {"prefab": "abilities/solarion/basic_attack_bullet", "impact_prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "projectile", "attack_type": "ranged", "range": 25.0, "speed": 38.0, "aoe_radius": 6.5, "life": 1.05, "max_targets": 5},
        "skill1": {"prefab": "abilities/solarion/familiar_egg_effect_fullhealth_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 22.0, "speed": 0.0, "aoe_radius": 7.0, "life": 1.4, "max_targets": 5},
        "ult":    {"prefab": "abilities/solarion/prismatic_burst_explosion", "mode": "explosion", "attack_type": "ground_aoe", "range": 23.0, "speed": 0.0, "aoe_radius": 8.5, "life": 1.5, "max_targets": 6},
    },
}

BOSS_AFFIX_CATALOG: dict[str, dict[str, object]] = {
    "nova":           {"prefab": "abilities/npc/affixes/nova_bullet", "mode": "radial_proj", "count": 6, "speed": 14.0, "life": 1.1, "dmg": 125, "cd": 6.0, "range": 9.5},
    "flamethrower":   {"prefab": "abilities/npc/affixes/spawn_meteor_effect_explosion", "mode": "aoe", "life": 1.2, "dmg": 135, "cd": 5.5, "range": 7.5},
    "turret":         {"prefab": "abilities/npc/affixes/turret_effect_projectile", "mode": "aimed_proj", "speed": 20.0, "life": 1.2, "dmg": 115, "cd": 7.0, "range": 12.0},
    "beam":           {"prefab": "abilities/npc/affixes/turret_bullet", "mode": "aimed_proj", "speed": 22.0, "life": 1.0, "dmg": 145, "cd": 6.0, "range": 14.0},
    "shadowchickens": {"prefab": "abilities/npc/affixes/spawn_icecomet_effect_explosion", "mode": "aoe", "life": 1.4, "dmg": 110, "cd": 8.0, "range": 8.0},
    "clone":          {"prefab": "abilities/npc/affixes/spawn_icecomet_effect_explosion", "mode": "aoe", "life": 1.5, "dmg": 120, "cd": 8.0, "range": 8.0},
    "titan_spike":    {"prefab": "abilities/npc/shadowtitan/hydra_stomp_damage", "mode": "aoe", "life": 1.2, "dmg": 170, "cd": 4.8, "range": 8.5},
    "titan_hydra":    {"prefab": "abilities/npc/shadowtitan/hydra_acidspit_projectile", "pool_prefab": "abilities/npc/shadowtitan/dreadnought_salvo_effect_explosion", "mode": "aimed_pool", "speed": 20.0, "life": 1.6, "dmg": 185, "cd": 5.0, "range": 15.0},
    "titan_dread":    {"prefab": "abilities/npc/shadowtitan/dreadnought_basic_attack_shoot_bullet", "mode": "aimed_proj", "speed": 24.0, "life": 1.1, "dmg": 195, "cd": 4.5, "range": 16.0},
}
_STD_BOSS_AFFIXES: tuple[str, ...] = ("nova", "flamethrower", "turret", "beam", "shadowchickens", "clone")

_SAFE_VFX_PREFAB_CACHE: dict[tuple[str, str], bool] = {}
_VFX_BLOCK_DMG_CACHE: dict[str, int] = {}
_FORBIDDEN_VFX_CIDS: frozenset[int] = frozenset({1, 11, 43, 49, 130, 177})


def _get_vfx_block_damage(prefab: str, _depth: int = 0) -> int:
    """Inspect Client461 `.binfab` CID=89 field f603 (block damage) + direct child ability references."""
    rel = str(prefab or "").strip().strip("/").replace("\\", "/").lower()
    if not rel:
        return 0
    if _depth == 0:
        hit = _VFX_BLOCK_DMG_CACHE.get(rel)
        if hit is not None:
            return hit
    if not os.path.isdir(_CLIENT461_DIR):
        return 0
    max_dmg = 0
    c89 = extract_binfab_entity_comps(rel).get(89, b"")
    if c89:
        idx = c89.find(b"\xf6\x03")
        if idx >= 0 and idx + 10 <= len(c89):
            bd = struct.unpack_from("<Q", c89, idx + 2)[0]
            if bd > max_dmg:
                max_dmg = int(bd)
    if _depth < 1 and max_dmg == 0:
        raw = _load_client461_binfab(rel) or b""
        for m in re.findall(rb"abilities/[a-z0-9_/.-]+", raw):
            child = m.decode("ascii", "ignore").lower()
            if child == rel:
                continue
            c89_c = extract_binfab_entity_comps(child).get(89, b"")
            if c89_c:
                idx_c = c89_c.find(b"\xf6\x03")
                if idx_c >= 0 and idx_c + 10 <= len(c89_c):
                    bd_c = struct.unpack_from("<Q", c89_c, idx_c + 2)[0]
                    if bd_c > max_dmg:
                        max_dmg = int(bd_c)
                        break
    if _depth == 0:
        _VFX_BLOCK_DMG_CACHE[rel] = max_dmg
    return max_dmg


def _is_block_destructive_vfx_prefab(prefab: str) -> bool:
    """Return True if spawning this VFX prefab can cause Client461 CID=89 terrain destruction."""
    return _get_vfx_block_damage(prefab) > 0


def _is_safe_spawnable_vfx_prefab(prefab: str, mode: str = "any") -> bool:
    """Verify `.binfab` matches official 0x0C31A170 invariants for the requested spawn mode."""
    rel = str(prefab or "").strip().strip("/").replace("\\", "/").lower()
    m = str(mode or "any").strip().lower()
    if not rel:
        return False
    intl = comp40_is_intl()
    ckey = (intl, rel, m)
    hit = _SAFE_VFX_PREFAB_CACHE.get(ckey)
    if hit is not None:
        return hit
    active_dir = _CLIENT461_DIR if intl else _CN_CLIENT_DIR
    if not os.path.isdir(active_dir):
        _SAFE_VFX_PREFAB_CACHE[ckey] = True
        return True
    if not intl and not is_cn1044_valid_prefab(rel):
        _SAFE_VFX_PREFAB_CACHE[ckey] = False
        return False
    comps = extract_binfab_entity_comps(rel)
    if not comps or (23 not in comps) or (6 not in comps) or any(fc in comps for fc in _FORBIDDEN_VFX_CIDS):
        ok = False
    elif m == "projectile":
        ok = 87 in comps
    elif m == "explosion":
        ok = (89 in comps) and (37 not in comps)
    elif m == "trap":
        ok = (172 in comps) or (89 in comps)
    else:
        ok = (87 in comps) or (89 in comps) or (172 in comps)
    _SAFE_VFX_PREFAB_CACHE[ckey] = ok
    return ok


_CN1044_SKILL_CLASS_FALLBACK: dict[int, int] = {15: 0, 16: 2, 17: 7}

# CN 1.0.1044 non-bomb verified skill VFX overrides (never emit npcdeath_explosion_explosion for normal attacks!)
_CN1044_SKILL_VFX_OVERRIDES: dict[int, dict[str, dict[str, object]]] = {
    0: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "ult":    {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
    },
    1: {
        "basic":  {"prefab": "abilities/gunslinger/basic_shoot_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/gunslinger/charge_shot_nocharge_bullet", "impact_prefab": "", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "ult":    {"prefab": "abilities/gunslinger/always_charge_shot_fullcharge_bullet", "impact_prefab": "abilities/gunslinger/always_charge_shot_fullcharge_explosion", "mode": "projectile", "attack_type": "ranged"},
    },
    2: {
        "basic":  {"prefab": "abilities/trickster/bullet_basic_attack", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "explosion", "attack_type": "self_aoe"},
        "skill1": {"prefab": "abilities/trickster/bullet_basic_attack_debuffed", "impact_prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/trickster/summon_turrets_effect_turret_bullet", "impact_prefab": "abilities/subclass/fae_trickster/fae_trickster_effect_explosion_tier3", "mode": "projectile", "attack_type": "ranged"},
    },
    3: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "abilities/dracolyte/dragon_effect_shot_2", "impact_prefab": "abilities/dracolyte/dragon_effect_explosion_2", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/dracolyte/idol_bomb_effect_projectile", "impact_prefab": "abilities/dracolyte/dragon_effect_explosion_2", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
    },
    4: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "ult":    {"prefab": "abilities/neonninja/mark_for_death_effect_bullet", "impact_prefab": "", "mode": "projectile", "attack_type": "ranged"},
    },
    5: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "ult":    {"prefab": "abilities/candybarbarian/eiscromcone_effect_explosion", "mode": "explosion", "attack_type": "ground_aoe"},
    },
    6: {
        "basic":  {"prefab": "abilities/icemage/basic_attack_effect_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/icemage/iceshards_bullet_nosnare", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/icemage/iceshards_bullet_nosnare", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/icemage/iceshards_bullet", "mode": "projectile", "attack_type": "ranged"},
    },
    7: {
        "basic":  {"prefab": "abilities/shadowhunter/basic_attack_fast_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/shadowhunter/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/shadowhunter/sun_snare_effect_projectile", "impact_prefab": "", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/shadowhunter/basic_attack_fast_bullet", "mode": "projectile", "attack_type": "ranged"},
    },
    8: {
        "basic":  {"prefab": "abilities/piratelord/cannon_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/piratelord/cannon_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/piratelord/pirate_dummy_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/piratelord/man_o_war_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
    },
    9: {
        "basic":  {"prefab": "abilities/adventurer/basic_attack_bow_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/adventurer/bomb_effect_projectile", "impact_prefab": "abilities/adventurer/bomb_effect_explosion", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/adventurer/random_throw_effect_projectile", "impact_prefab": "", "mode": "projectile", "attack_type": "ranged"},
    },
    10: {
        "basic":  {"prefab": "abilities/icemage/basic_attack_effect_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/tombraiser/throw_minion_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "ult":    {"prefab": "abilities/tombraiser/throw_minion_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
    },
    11: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "abilities/lunarlancer/spear_throw_effect_projectile", "impact_prefab": "", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "ult":    {"prefab": "abilities/lunarlancer/moon_blessing_spear_projectile", "impact_prefab": "abilities/lunarlancer/moon_blessing_spear_explosion", "mode": "projectile", "attack_type": "ranged"},
    },
    12: {
        "basic":  {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "m2":     {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "melee"},
        "skill1": {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
        "ult":    {"prefab": "abilities/spirittank/ultimate_spirit_storm_explosion", "mode": "explosion", "attack_type": "self_aoe"},
    },
    13: {
        "basic":  {"prefab": "abilities/chloromancer/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/chloromancer/seedling_effect_flower_fullhealth_explosion", "mode": "explosion", "attack_type": "ground_aoe"},
        "skill1": {"prefab": "abilities/chloromancer/seedling_lasher_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "abilities/chloromancer/chloromancer_gatling_effect_projectile", "mode": "projectile", "attack_type": "ranged"},
    },
    14: {
        "basic":  {"prefab": "abilities/dinotamer/basic_attack_bullet", "mode": "projectile", "attack_type": "ranged"},
        "m2":     {"prefab": "abilities/dinotamer/clever_snare_effect_projectile_large", "mode": "projectile", "attack_type": "ranged"},
        "skill1": {"prefab": "abilities/dinotamer/meat_summon_projectile", "mode": "projectile", "attack_type": "ranged"},
        "ult":    {"prefab": "", "skip_vfx": True, "mode": "explosion", "attack_type": "self_aoe"},
    },
}


def get_skill_vfx_spec(
    class_id: int,
    skill_kind: str,
    mount_prefab: str = "",
    prefab_hint: str = "",
) -> dict[str, object]:
    """Return projectile/explosion VFX + AoE spec for a class skill kind (`basic`/`m2`/`skill1`/`ult`/`dragon`)."""
    kind = str(skill_kind or "basic").lower()
    if kind == "dragon":
        return get_dragon_cannon_spec(mount_prefab, prefab_hint)
    cid = int(class_id)
    if not comp40_is_intl():
        cid = _CN1044_SKILL_CLASS_FALLBACK.get(cid, cid)
    cmap = CLASS_SKILL_VFX_MAP.get(cid) or CLASS_SKILL_VFX_MAP[1]
    spec = dict(cmap.get(kind) or cmap["basic"])
    if not comp40_is_intl():
        ov = (_CN1044_SKILL_VFX_OVERRIDES.get(cid) or {}).get(kind)
        if ov:
            spec.update(ov)
    return spec


_ABILITY_USES_AIM_CACHE: dict[tuple[bool, str], bool] = {}
_AIM_RPC_COMP_IDS: frozenset[int] = frozenset({57, 93, 95, 162, 163, 183, 318, 380, 1008})


def get_hotbar_ability_prefab(class_id: int, skill_kind: str, prefab_hint: str = "") -> str:
    """Return exact active-client hotbar ability prefab (used by CooldownComplete / UseItemInSlot)."""
    hint = str(prefab_hint or "").strip()
    if hint.startswith("abilities/") and _load_active_binfab(hint) is not None:
        return hint
    kind_to_slot = {"basic": "lmb", "m2": "rmb", "skill1": "k1", "ult": "k2"}
    slot_key = kind_to_slot.get(str(skill_kind or "basic").lower(), "lmb")
    bindings = get_class_hotbar_bindings(int(class_id))
    ab = str(bindings.get(slot_key) or bindings.get("lmb") or "").strip()
    if ab:
        return ab
    return hint


def ability_uses_client_aim_rpc(prefab: str) -> bool:
    """Return True if ability `.binfab` carries projectile/aim/charge/target CIDs rather than pure instant cast."""
    rel = str(prefab or "").strip().strip("/").replace("\\", "/").lower()
    if not rel:
        return False
    intl = comp40_is_intl()
    ckey = (intl, rel)
    hit = _ABILITY_USES_AIM_CACHE.get(ckey)
    if hit is not None:
        return hit
    active_dir = _CLIENT461_DIR if intl else _CN_CLIENT_DIR
    if not os.path.isdir(active_dir):
        res = any(tok in rel for tok in ("charge_shot", "spear_throw", "glitterbomb", "bomb", "basic_shoot", "boomerang", "snare", "crystal", "flare", "cannon"))
        _ABILITY_USES_AIM_CACHE[ckey] = res
        return res
    comps = extract_binfab_entity_comps(rel)
    if not comps:
        _ABILITY_USES_AIM_CACHE[ckey] = False
        return False
    res = any(cid in comps for cid in _AIM_RPC_COMP_IDS)
    _ABILITY_USES_AIM_CACHE[ckey] = res
    return res


def build_ability_vfx_spawn_msg(
    eid: int,
    prefab: str,
    x: float,
    y: float,
    z: float,
    *,
    vx: float = 0.0,
    vy: float = 0.0,
    vz: float = 0.0,
    yaw: float = 0.0,
    owner_eid: int = 0,
    mode: str = "projectile",
    world_time: float = 900.0,
    lifetime: float = 0.9,
    gravity: float = 0.0,
    allow_block_damage: bool = False,
) -> bytes:
    """Build authentic `has_header=False` 0x0c31a170 ability projectile/explosion/trap entity spawn."""
    if not str(prefab or "").strip():
        return b""
    if comp40_is_intl() and os.path.isdir(_CLIENT461_DIR):
        if (not _is_safe_spawnable_vfx_prefab(prefab, mode=mode)) or (
            not allow_block_damage and mode != "trap" and _is_block_destructive_vfx_prefab(prefab)
        ):
            if mode == "projectile":
                prefab = "abilities/gunslinger/revamp/basic_shoot_bullet"
            elif mode == "trap":
                prefab = "abilities/environment/trap_flamethrower"
            else:
                prefab = "abilities/gems/npcdeath_explosion_explosion"
    elif not comp40_is_intl():
        if not is_cn1044_valid_prefab(prefab):
            cand_pf = str(prefab or "").replace("/revamp/", "/")
            if "/revamp/" in str(prefab or "") and is_cn1044_valid_prefab(cand_pf):
                prefab = cand_pf
            elif mode == "projectile":
                prefab = "abilities/gunslinger/basic_shoot_bullet"
            elif mode == "trap":
                prefab = "abilities/environment/trap_flamethrower"
            elif allow_block_damage:
                prefab = "abilities/item/bomb_explosion"
            else:
                return b""
    half = float(yaw) * 0.5
    qx, qy, qz, qw = 0.0, math.sin(half), 0.0, math.cos(half)
    owner_u64 = int(owner_eid) & 0xFFFFFFFFFFFFFFFF
    c6 = b"\x06" + struct.pack("<Q", owner_u64) + b"\x16\x01\x00\x00\x00\x00\x00\x00\x00\x1e"
    eff_seed = None
    if mode == "trap":
        comps = [pc.Component(23, b"\x0c\x34" + struct.pack("<fff", float(x), float(y), float(z)) + b"\x1e")]
        spawn_owner = 0
    elif mode == "projectile":
        grav_b = (b"\x34" + struct.pack("<f", float(gravity))) if abs(float(gravity)) > 1e-4 else b""
        c23 = (
            b"\x0c\x34" + struct.pack("<fff", float(x), float(y), float(z))
            + b"\x1c\x34" + struct.pack("<fff", float(vx), float(vy), float(vz))
            + grav_b
            + b"\x6c\x44" + struct.pack("<ffff", qx, qy, qz, qw)
            + b"\x1e"
        )
        c87 = b"\x14" + struct.pack("<f", float(world_time)) + b"\x1e"
        comps = [
            pc.Component(23, c23),
            pc.Component(87, c87),
            pc.Component(6, c6),
            pc.Component(20, b"\x00\x02\x1e"),
        ]
        spawn_owner = int(owner_eid)
        eff_seed = (int(eid) * 2654435761) & 0x7FFFFFFF
    else:
        c23 = (
            b"\x0c\x34" + struct.pack("<fff", float(x), float(y), float(z))
            + b"\x6c\x44" + struct.pack("<ffff", qx, qy, qz, qw)
            + b"\x1e"
        )
        comps = [
            pc.Component(23, c23),
            pc.Component(6, c6),
        ]
        spawn_owner = 0
    eb = pc.EntityBlob(prefab_id=0, eid=int(eid), components=comps, has_header=False)
    cx = (int(math.floor(x)) >> 4) << 4
    cy = (int(math.floor(y)) >> 4) << 4
    cz = (int(math.floor(z)) >> 4) << 4
    return pc.encode_entity_spawn(
        int(eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz,
        prefab_name=str(prefab), owner_eid=spawn_owner, effect_seed=eff_seed,
    )


def build_loot_claimed_cid0_delta(loot_eid: int, lp_eid: int, age_sec: float = 0.05) -> bytes:
    """Build official [f2710] CID=0 claimed-by-player delta for ground loot entity before despawn."""
    c0 = (
        b"\x1e\x06"
        + struct.pack("<Q", int(lp_eid) & 0xFFFFFFFFFFFFFFFF)
        + b"\x86\x01"
        + struct.pack("<d", float(age_sec))
        + b"\x1e"
    )
    return pc.encode_component_delta(int(loot_eid), [pc.Component(0, c0)])


def build_loot_settle_cid23_delta(loot_eid: int) -> bytes:
    """Build official [f2482]/[f3187] CID=23 velocity-zero settle delta for ground loot drops."""
    return pc.encode_component_delta(int(loot_eid), [pc.Component(23, b"\x1c\x34" + b"\x00" * 12 + b"\x1e")])


def build_mob_cid44_anim_delta(eid: int, moving: bool) -> bytes:
    """Build official [f640..668] CID=44 walk (00041e1e) / idle (00101e1e) animation delta."""
    return pc.encode_component_delta(int(eid), [pc.Component(44, b"\x00\x04\x1e\x1e" if moving else b"\x00\x10\x1e\x1e")])


HUB_LIVE_CORNERSTONE_PLOTS: tuple[tuple[int, int, int, int], ...] = (
    (48, 81, -16, 1),   # (48.1, 82.0, -8.0)
    (80, 84, -16, 1),   # (80.1, 85.0, -8.0)
    (0,  80, -32, 2),   # (8.0,  81.0, -16.1)
    (48, 87, -64, 1),   # (48.1, 88.0, -56.0)
    (-16, 80, 48, 0),   # (-8.0, 81.0, 48.1)
    (-48, 80, 0,  3),   # (-32.1, 81.0, 8.0)
    (-48, 82, 64, 1),   # (-47.9, 83.0, 72.0)
    (64, 87, 160, 1),   # (64.1, 88.0, 168.0)
    (0,  86, 160, 1),   # (0.1,  87.0, 168.0)
)


def _cornerstone_sign_pose(
    chunk_x: int, cs_y: int, chunk_z: int, facing: int = 0
) -> tuple[float, float, float, tuple[float, float, float, float]]:
    """Return world signpost (px, py, pz, quat) for a 16x16 Cornerstone facing edge (0..3)."""
    f = int(facing) & 3
    py = float(cs_y) + 1.0
    if f == 1:
        return float(chunk_x) + 0.1, py, float(chunk_z) + 8.0, (0.0, 0.70710678, 0.0, 0.70710678)
    if f == 2:
        return float(chunk_x) + 8.0, py, float(chunk_z) + 15.9, (0.0, 1.0, 0.0, 0.0)
    if f == 3:
        return float(chunk_x) + 15.9, py, float(chunk_z) + 8.0, (0.0, 0.70710678, 0.0, -0.70710678)
    return float(chunk_x) + 8.0, py, float(chunk_z) + 0.1, (0.0, 0.0, 0.0, 1.0)


def build_cornerstone_spawn_msg(
    cs_eid: int,
    cs_x: int,
    cs_y: int,
    cs_z: int,
    *,
    owner_eid: int = 0,
    owner_name: str = "",
    facing: int = 0,
) -> bytes:
    """Build authentic prefab_id=39 Cornerstone plot signpost spawn matching adventure2_live_primary.raw."""
    chunk_x = int(cs_x) - 8
    chunk_z = int(cs_z) - 8
    chunk_y = (int(cs_y) // 16) * 16
    px, py, pz, (qx, qy, qz, qw) = _cornerstone_sign_pose(chunk_x, int(cs_y), chunk_z, facing)
    onb = str(owner_name or "").encode("utf-8", "ignore")[:32]
    c0 = b"\x08\x0bcornerstone\x16\x00\x00\x00\xe0\xff\xff\xef\x47\x20\x04\x1e"
    c23 = (
        b"\x0c\x34" + struct.pack("<fff", px, py, pz)
        + b"\x1c\x34" + b"\x00" * 12
        + b"\x34\x00\x00\x20\xc1\x44\x00\x00\x80\x3f\x50\x02\x6c\x44"
        + struct.pack("<ffff", qx, qy, qz, qw)
        + b"\x1e"
    )
    c73 = (
        b"\x1e\x2e\x06" + struct.pack("<Q", int(cs_eid) & 0xFFFFFFFFFFFFFFFF)
        + b"\x1c\x30" + pc.uleb_enc(pc.zz_enc(chunk_x)) + b"\x00" + pc.uleb_enc(pc.zz_enc(chunk_z))
        + b"\x20" + pc.uleb_enc(pc.zz_enc(int(cs_y) + 1)) + b"\x30" + pc.uleb_enc(pc.zz_enc(int(facing) & 3)) + b"\x40\x02"
        + b"\x56" + struct.pack("<Q", int(owner_eid) & 0xFFFFFFFFFFFFFFFF)
        + b"\x68" + pc.uleb_enc(len(onb)) + onb
        + b"\xbe\x07\x16\x00\x04" + struct.pack("<Q", int(owner_eid) & 0xFFFFFFFFFFFFFFFF)
        + b"\x08\x86\x01" + b"\x00" * 8 + b"\x90\x01\x00\x1e\x10"
        + (b"\x02" if owner_eid else b"\x00")
        + b"\x1e"
    )
    c52 = bytes.fromhex("000010002002300040001e")
    sign_pf = b"deco_civilized_sign_cornerstone_03" if owner_eid else b"deco_civilized_sign_cornerstone_01"
    c37 = (
        b"\x08" + pc.uleb_enc(len(sign_pf)) + sign_pf
        + bytes.fromhex("147eaaaa3d20023c3400000000000000000000000040001e")
    )
    c48 = b"\x1e"
    eb = pc.EntityBlob(
        prefab_id=39,
        eid=int(cs_eid),
        components=[
            pc.Component(0, c0),
            pc.Component(23, c23),
            pc.Component(73, c73),
            pc.Component(52, c52),
            pc.Component(37, c37),
            pc.Component(48, c48),
        ],
        has_header=True,
    )
    return pc.encode_entity_spawn(int(cs_eid), eb, chunk_x=chunk_x, chunk_y=chunk_y, chunk_z=chunk_z)


def build_cornerstone_claim_deltas(
    cs_eid: int,
    lp_eid: int,
    owner_name: str,
    chunk_x: int,
    cs_y: int,
    chunk_z: int,
    *,
    claimed: bool = True,
    facing: int = 0,
) -> list[bytes]:
    """Build official [f652]/[f788] 0x0C814638 deltas for Cornerstone claiming/unclaiming + LP CID=75."""
    onb = (str(owner_name or "").encode("utf-8", "ignore")[:32]) if claimed else b""
    own_val = int(lp_eid) if claimed else 0
    own_u64 = struct.pack("<Q", own_val & 0xFFFFFFFFFFFFFFFF)
    c73_d = (
        b"\x1e\x2e\x56" + own_u64
        + b"\x68" + pc.uleb_enc(len(onb)) + onb
        + b"\xbe\x07\x16\x00\x04" + own_u64 + b"\x08\x1e\x10"
        + (b"\x02" if claimed else b"\x00")
        + b"\x1e"
    )
    sign_pf = b"deco_civilized_sign_cornerstone_03" if claimed else b"deco_civilized_sign_cornerstone_01"
    c37_d = b"\x08" + pc.uleb_enc(len(sign_pf)) + sign_pf + b"\x1e"
    out = [pc.encode_component_delta(int(cs_eid), [pc.Component(73, c73_d), pc.Component(37, c37_d)])]
    if claimed and lp_eid:
        lp_u64 = struct.pack("<Q", int(lp_eid) & 0xFFFFFFFFFFFFFFFF)
        c75_d = (
            b"\x6e\xae\x01\x01" + pc.uleb_enc(int(cs_eid) << 1) + b"\x06" + struct.pack("<Q", int(cs_eid) & 0xFFFFFFFFFFFFFFFF)
            + b"\x1c\x30" + pc.uleb_enc(pc.zz_enc(int(chunk_x))) + b"\x00" + pc.uleb_enc(pc.zz_enc(int(chunk_z)))
            + b"\x20" + pc.uleb_enc(pc.zz_enc(int(cs_y) + 1)) + b"\x30" + pc.uleb_enc(pc.zz_enc(int(facing) & 3))
            + b"\x56" + lp_u64
            + b"\x68" + pc.uleb_enc(len(onb)) + onb
            + b"\xbe\x07\x16\x00\x04" + lp_u64 + b"\x08\x90\x01\x00\x1e\x04\x00\x1e"
        )
        out.append(pc.encode_component_delta(int(lp_eid), [pc.Component(75, c75_d)]))
    return out


def default_cornerstone_house_voxels() -> list[tuple[int, int, int, int, int, int]]:
    """Return relative (dx in 0..15, dy in 1..10, dz in 0..15, mat, p2, p3) for a starter Cornerstone cottage."""
    vox: list[tuple[int, int, int, int, int, int]] = []
    # 12x12 footprint centered in [2..13, 2..13]; doorway at dz=2 (dx in 7,8) facing the signpost at dz=0
    # Use player-breakable material mat=23 with 0x70...... (0x30...... for glow), avoiding unbreakable dungeon 0x28......
    c_floor = 0x709B8B7A
    c_wall = 0x70D9CEBA
    c_trim = 0x706B4C35
    c_roof = 0x70B2453A
    c_glow = 0x30FFE066
    c_glass = 0x7099E5FF
    for dx in range(2, 14):
        for dz in range(2, 14):
            edge = (dx in (2, 13) or dz in (2, 13))
            vox.append((dx, 1, dz, 23, c_trim if edge else c_floor, 0))
            if not edge:
                continue
            is_corner = (dx in (2, 13) and dz in (2, 13))
            for dy in range(2, 6):
                # Doorway facing signpost side (dz == 2, dx in (7, 8), dy in (2, 3, 4))
                if dz == 2 and dx in (7, 8) and dy in (2, 3, 4):
                    continue
                # Windows on sides & back
                if dy == 3 and not is_corner and (
                    (dz == 13 and dx in (5, 6, 9, 10))
                    or (dx in (2, 13) and dz in (5, 6, 9, 10))
                ):
                    vox.append((dx, dy, dz, 5, c_glass, 0))
                else:
                    vox.append((dx, dy, dz, 23, c_trim if (is_corner or dy == 5) else c_wall, 0))
    # Entrance lantern flanking doorway + interior ceiling glow
    vox.append((6, 4, 1, 23, c_glow, 0))
    vox.append((9, 4, 1, 23, c_glow, 0))
    vox.append((7, 5, 8, 23, c_glow, 0))
    # Stepped pitched roof (dy = 6..8)
    for step, dy in enumerate((6, 7, 8)):
        lo, hi = 1 + step, 14 - step
        for dx in range(lo, hi + 1):
            for dz in range(lo, hi + 1):
                if dy == 6 or dx in (lo, hi) or dz in (lo, hi) or dy == 8:
                    vox.append((dx, dy, dz, 23, c_roof if step < 2 else c_trim, 0))
    return vox


def sanitize_cornerstone_voxels(vox_list) -> list[list[int]]:
    """Upgrade legacy unbreakable cornerstone blocks (mat=3, top byte 0x28/0x29/0x30) to player-breakable mat=23."""
    out: list[list[int]] = []
    for v in (vox_list or ()):
        if len(v) < 6:
            continue
        dx, dy, dz, mat, p2, p3 = int(v[0]), int(v[1]), int(v[2]), int(v[3]), int(v[4]), int(v[5])
        top = (p2 >> 24) & 0xFF
        if mat == 3 and top in (0x28, 0x29, 0x30):
            mat = 23
            new_top = 0x30 if top == 0x30 else 0x70
            p2 = (new_top << 24) | (p2 & 0x00FFFFFF)
        out.append([dx, dy, dz, mat, p2, p3])
    return out


def _encode_zz_triplet(x: int, y: int, z: int) -> bytes:
    return pc.uleb_enc(pc.zz_enc(int(x))) + pc.uleb_enc(pc.zz_enc(int(y))) + pc.uleb_enc(pc.zz_enc(int(z)))


def build_dungeon_poi_spawn_msg(
    poi_eid: int,
    dungeon: dict,
    boss_prefab: str,
    chest_prefab: str = "gameplay/chest_quest_standard_small",
    cleared: bool = False,
    *,
    boss_eid: int = 0,
) -> bytes:
    """Build authentic 0x0c31a170 Dungeon Kill-Boss POI marker (`prefab_id=0x27`, `cids=0,23,96,97,6,106,192,307,212,191`)."""
    ox = int(dungeon["cx"])
    oy = int(dungeon["cy"])
    oz = int(dungeon["cz"])
    tier = int(dungeon.get("tier", 1) or 1)
    r = int(dungeon.get("radius", 9))
    rx = int(dungeon.get("rx", r))
    rz = int(dungeon.get("rz", r))
    boss_pos = dungeon.get("boss_pos")
    if boss_pos and len(boss_pos) >= 3:
        bx = int(round(float(boss_pos[0])))
        by = int(round(float(boss_pos[1])))
        bz = int(round(float(boss_pos[2])))
    else:
        bx, by, bz = ox, oy, oz
    min_y = int(dungeon.get("min_y", oy - 2))
    max_y = int(dungeon.get("max_y", max(oy + 22, by + 16)))
    d_id = str(dungeon.get("dungeon_id", f"d_{ox}_{oz}"))
    boss_pf = str(boss_prefab or "npc/biped_mushroom_boss")
    boss_short = boss_pf.split("/")[-1]
    chest_pf = str(chest_prefab or "gameplay/chest_quest_standard_small")

    uid_bytes = str(uuid.uuid5(uuid.NAMESPACE_DNS, f"trove_dng_{d_id}")).encode("ascii")
    boss_pfb = boss_pf.encode("ascii", "ignore")
    boss_loc = ("$" + boss_short).encode("ascii", "ignore")
    chest_pfb = chest_pf.encode("ascii", "ignore")
    qkey_b = f"quest_kill_{boss_short}_noadds".encode("ascii", "ignore")
    offer_b = b"gameplay/tinyquest/offer_3star" if tier >= 3 else b"gameplay/tinyquest/offer_standard"

    c0 = b"\x08\x00\x20\x04\x1e"
    c23 = build_cid23_transform(float(bx), float(by) + 1.0, float(bz), 0.0, 0.0, 0.0, 0.0)
    c96 = (
        b"\xae\x09\x0c\x30" + _encode_zz_triplet(ox - rx - 2, min_y, oz - rz - 2)
        + b"\x1c\x30" + _encode_zz_triplet(ox + rx + 2, max_y, oz + rz + 2)
        + b"\x20\x04\x3c\x34" + struct.pack("<fff", float(bx), float(by) + 1.0, float(bz))
        + bytes.fromhex("be042000040414080858") + pc.uleb_enc(len(uid_bytes)) + uid_bytes
        + bytes.fromhex("1ea0010cc001") + (b"\x02" if cleared else b"\x00")
        + bytes.fromhex("be0eae0100040c2000c80118")
        + pc.uleb_enc(len(chest_pfb)) + chest_pfb
        + bytes.fromhex("240000803f1e08f80109") + b"poi/red_x"
        + b"\x88\x02\x09" + b"poi/red_x"
        + bytes.fromhex("900200a00200c00200d802")
        + pc.uleb_enc(len(qkey_b)) + qkey_b
        + bytes.fromhex("e00200be17ae0100040c2002c80118")
        + pc.uleb_enc(len(offer_b)) + offer_b
        + b"\x1e\x08\x1e"
    )
    has_active_boss = (not cleared) and (int(boss_eid or 0) > 0)
    c97 = (
        b"\x08" + pc.uleb_enc(len(boss_pfb)) + boss_pfb
        + b"\x18" + pc.uleb_enc(len(boss_loc)) + boss_loc
        + bytes.fromhex("be02080008")
        + (b"\x30\x02" if (cleared or has_active_boss) else b"\x30\x00")
        + (b"\x40\x02" if cleared else b"\x40\x00")
        + b"\x1e\x06"
        + struct.pack("<Q", int(boss_eid or 0) & 0xFFFFFFFFFFFFFFFF)
        + bytes.fromhex("be0106000820001e")
    )
    c6 = bytes.fromhex("0600000000000000001600000000000000002600000000000000003600000000000000001e")
    c106 = bytes.fromhex("3e280004076166666978657314096b696c6c717565737408be010800081e")
    c192 = build_dungeon_poi_cleared_delta(poi_eid, cleared=cleared, raw_comp_only=True)
    c307 = b"\x0c\x30" + _encode_zz_triplet(bx, by + 1, bz) + b"\x1e"
    c212 = (
        b"\x3e\x4c\x00\x04\x30" + _encode_zz_triplet(ox + rx, by + 1, oz + rz)
        + b"\x14\x30" + _encode_zz_triplet(ox - rx, by + 1, oz - rz)
        + b"\x24\x30" + _encode_zz_triplet(ox + rx, by + 1, oz - rz)
        + b"\x34\x30" + _encode_zz_triplet(ox - rx, by + 1, oz + rz)
        + b"\x08\x10" + (b"\x02" if cleared else b"\x00") + b"\x1e"
    )
    c191 = (
        b"\x3e\x2c\x00\x04\x30" + _encode_zz_triplet(bx, min_y + 1, bz)
        + b"\x14\x30" + _encode_zz_triplet(bx, max(by + 16, max_y), bz)
        + bytes.fromhex("08be0120000402140408be022400040000000014000000000830")
        + (b"\x02" if cleared else b"\x00")
        + b"\x1e"
    )
    eb = pc.EntityBlob(
        prefab_id=0x27,
        eid=int(poi_eid),
        components=[
            pc.Component(0, c0),
            pc.Component(23, c23),
            pc.Component(96, c96),
            pc.Component(97, c97),
            pc.Component(6, c6),
            pc.Component(106, c106),
            pc.Component(192, c192),
            pc.Component(307, c307),
            pc.Component(212, c212),
            pc.Component(191, c191),
        ],
        has_header=True,
    )
    cx = (bx >> 4) << 4
    cy = ((by + 1) >> 4) << 4
    cz = (bz >> 4) << 4
    return pc.encode_entity_spawn(int(poi_eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)


def build_dungeon_poi_boss_link_delta(poi_eid: int, boss_eid: int) -> bytes:
    """Build official CID=97 delta linking the active boss EID onto an existing Dungeon POI."""
    c97 = b"\x30\x02\x1e\x06" + struct.pack("<Q", int(boss_eid) & 0xFFFFFFFFFFFFFFFF) + b"\x1e"
    return pc.encode_component_delta(int(poi_eid), [pc.Component(97, c97)])


def build_dungeon_poi_cleared_delta(poi_eid: int, cleared: bool = True, *, raw_comp_only: bool = False) -> bytes:
    """Build CID=192 (`poi/red_x`) component bytes or full `0x0c814638` delta marking dungeon cleared/active."""
    c192 = b"\x08\x09poi/red_x\x10\x02\x1e" if cleared else b"\x08\x00\x10\x00\x1e"
    if raw_comp_only:
        return c192
    if cleared:
        return pc.encode_component_delta(
            int(poi_eid),
            [
                pc.Component(96, bytes.fromhex("c001021e")),
                pc.Component(97, bytes.fromhex("40021e1e")),
                pc.Component(192, c192),
                pc.Component(212, bytes.fromhex("10021e")),
                pc.Component(191, bytes.fromhex("30021e")),
            ],
        )
    return pc.encode_component_delta(
        int(poi_eid),
        [
            pc.Component(96, bytes.fromhex("c001001e")),
            pc.Component(97, bytes.fromhex("40001e1e")),
            pc.Component(192, c192),
            pc.Component(212, bytes.fromhex("10001e")),
            pc.Component(191, bytes.fromhex("30001e")),
        ],
    )


def build_bag_item_deltas(
    inventory_items: dict[str, int],
    inventory_equipment: list[dict] | None = None,
    bag_slots_203: int = 0,
) -> list[tuple[int, bytes]]:
    """Build CID=144 (Crafting) and CID=203 (Items + Equipment) delta components sorted by slot."""
    by_cid: dict[int, list[tuple[str, int]]] = {144: [], 203: []}
    for prefab, qty in sorted((inventory_items or {}).items()):
        q = int(qty)
        p = str(prefab).strip()
        if not p or q <= 0:
            continue
        target_cid = 144 if p.startswith("item/crafting/") else 203
        by_cid[target_cid].append((p, q))

    out: list[tuple[int, bytes]] = []
    for cid in (144, 203):
        items = by_cid[cid]
        eq_list = list(inventory_equipment or ()) if cid == 203 else []
        if not items and not eq_list:
            continue
        _tcnt = int(bag_slots_203) if (cid == 203 and bag_slots_203 > 0) else (150 if (cid == 203 and os.environ.get("TROVE_UNLOCK_ALL", "1") == "1") else 0)
        cnt, base_map, free_slots = _get_bag_base_slots(cid, target_cnt=_tcnt)
        if cnt <= 0:
            continue
        free_idx = 0
        slot_entries: dict[int, bytes] = {}
        for prefab, add_qty in items:
            if prefab in base_map:
                slot, base_qty = base_map[prefab]
                total_qty = base_qty + add_qty
                slot_entries[slot] = pc.uleb_enc((slot << 4) | 4) + b"\x10" + pc.uleb_enc(pc.zz_enc(total_qty)) + b"\x1e"
            elif free_idx < len(free_slots):
                slot = free_slots[free_idx]
                free_idx += 1
                uid_int = 0x300000 + (zlib.crc32(f"bag:{cid}:{slot}:{prefab}".encode("utf-8")) & 0xFFFFF)
                bf = _load_active_binfab(prefab)
                if bf is not None:
                    blob = binfab_to_slot_blob(bf, prefab, uid_int)
                else:
                    pb = prefab.encode("ascii", "ignore")
                    c0 = b"\x08" + pc.uleb_enc(len(pb)) + pb + b"\x20\x04\x1e"
                    inner = b"\x00" + pc.uleb_enc(len(c0)) + c0
                    blob = b"\x01\x01\x36" + pc.uleb_enc(uid_int) + pc.uleb_enc(len(inner)) + inner
                slot_entries[slot] = (
                    pc.uleb_enc((slot << 4) | 4)
                    + b"\x5e" + pc.uleb_enc(len(blob)) + blob
                    + b"\x10" + pc.uleb_enc(pc.zz_enc(add_qty)) + b"\x1e"
                )
        for eq in eq_list:
            if free_idx >= len(free_slots):
                break
            slot = free_slots[free_idx]
            free_idx += 1
            eq_uid = int(eq.get("uid") or (0x500000 + free_idx))
            eq_blob = build_equipment_item_blob(
                str(eq.get("slot_kind", "weapon")),
                str(eq.get("blueprint", "equipment_hat_chicken_001.blueprint")),
                str(eq.get("loc_name", "$prefabs_loot_Hat_8_14_name")),
                str(eq.get("loc_desc", "$prefabs_loot_Hat_8_14_desc")),
                str(eq.get("gear_tag", "Gear Hat")),
                uid_int=eq_uid,
            )
            slot_entries[slot] = (
                pc.uleb_enc((slot << 4) | 4)
                + b"\x5e" + pc.uleb_enc(len(eq_blob)) + eq_blob
                + b"\x10" + pc.uleb_enc(pc.zz_enc(1)) + b"\x1e"
            )
        if slot_entries:
            body = bytearray(b"\x3e\xae" + pc.uleb_enc(cnt))
            for slot in sorted(slot_entries):
                body += slot_entries[slot]
            body += b"\x08\x1e"
            out.append((cid, bytes(body)))
    return out


_COLLECTION_CAT_TAGS: dict[str, bytes] = {
    "mount": b"\xae\x02",
    "pet": b"\xae\x03",
    "costume": b"\xae\x04",
    "magrider": b"\xae\x05",
    "flask": b"\xae\x07",
    "wings": b"\xae\x08",
    "tome": b"\xae\x09",
    "boat": b"\xae\x0a",
    "sail": b"\xae\x0b",
    "fishing": b"\xae\x0c",
    "emblem": b"\xae\x0e",
    "badge": b"\xae\x0f",
    "aura": b"\xae\x10",
    "style": b"\x2e",
    "framework": b"\xce\x14",
}

_COSTUME_PREFIXES = (
    "knight_", "gunslinger_", "adventurer_", "fae_", "faetrickster_", "dracolyte_",
    "neon_ninja_", "neonninja_", "ninja_", "candybarbarian_", "candy_", "ice_mage_", "icemage_", "icesage_",
    "shadow_hunter_", "shadowhunter_", "pirate_", "tomb_raiser_", "tombraiser_",
    "lunar_lancer_", "lunarlancer_", "revenant_", "chloromancer_",
    "dino_tamer_", "dinotamer_", "bard_", "solarion_", "spirittank_", "spirit_tank_",
    "boomeranger_", "vanguardian_", "crimefighter_",
)


def collection_category_for_prefab(prefab: str) -> str:
    """Resolve CID=222 category name from a collection prefab path (e.g. 'collections/mount/griffon_mech' -> 'mount')."""
    p = str(prefab).strip().lower()
    if p.startswith("collections/flask/effect_"):
        return "emblem"
    if p.startswith("collections/"):
        parts = p.split("/")
        if len(parts) >= 2 and parts[1] in _COLLECTION_CAT_TAGS:
            return parts[1]
    if p.endswith(".blueprint") or "equipment_" in p:
        return "style"
    if p.startswith("costumes/") or p.startswith("skins/") or p.startswith("skin_"):
        return "costume"
    if p.startswith("recipe_") or "framework" in p or "cornerstone_" in p:
        return "framework"
    if any(p.startswith(prefix) for prefix in _COSTUME_PREFIXES) or p.startswith("c_p_") or "_lvl" in p:
        return "costume"
    if "mount" in p or p.startswith("mount_") or "griffon" in p or "dragon" in p or "cycle" in p:
        return "mount"
    if "wing" in p or "wings" in p:
        return "wings"
    if "boat" in p or "galleon" in p:
        return "boat"
    if "sail" in p:
        return "sail"
    if "magrider" in p:
        return "magrider"
    return ""


def _get_lp_collection_base() -> tuple[dict[str, int], set[str]]:
    global _COLLECTION_BASE_CACHE
    if _COLLECTION_BASE_CACHE is not None:
        return _COLLECTION_BASE_CACHE
    c222 = load_base_lp_components().get(222, b"")
    counts: dict[str, int] = {}
    existing: set[str] = set()
    if c222:
        for cat, htag in _COLLECTION_CAT_TAGS.items():
            pos = c222.find(htag + b"\x3e")
            if pos >= 0:
                val, _ = pc.uleb_dec(c222, pos + len(htag) + 1)
                counts[cat] = val >> 4
        for m in re.finditer(rb"collections/[a-z0-9_/]+", c222):
            existing.add(m.group(0).decode("ascii", "ignore"))
        for m in re.finditer(rb"[A-Za-z0-9_/\[\].-]+\.blueprint", c222):
            existing.add(m.group(0).decode("ascii", "ignore"))
        for m in re.finditer(rb"recipe_[A-Za-z0-9_]+", c222):
            existing.add(m.group(0).decode("ascii", "ignore"))
    _COLLECTION_BASE_CACHE = (counts, existing)
    return _COLLECTION_BASE_CACHE


def _has_native_collection_category(cat: str) -> bool:
    htag = _COLLECTION_CAT_TAGS.get(str(cat).strip().lower())
    if not htag:
        return False
    c222 = load_base_lp_components().get(222, b"")
    return bool(c222 and (htag + b"\x3e" in c222))


def build_collection_unlock_delta(
    unlocked_collections: list[str],
    *,
    existing_collections: list[str] | None = None,
) -> bytes | None:
    """Build CID=222 collection unlock delta for newly purchased/unlocked styles, mounts, tomes, flasks, wings, etc."""
    if not unlocked_collections:
        return None
    base_counts, existing = _get_lp_collection_base()
    prior_set = set(existing_collections or ())
    per_cat_new: dict[str, list[str]] = {}
    all_new: list[str] = []
    seen: set[str] = set()
    for raw_p in unlocked_collections:
        p = str(raw_p).strip()
        if not p or p in seen or p in existing or p in prior_set:
            continue
        cat = collection_category_for_prefab(p)
        if not cat or cat not in _COLLECTION_CAT_TAGS:
            continue
        if not _has_native_collection_category(cat):
            continue
        seen.add(p)
        per_cat_new.setdefault(cat, []).append(p)
        all_new.append(p)
    if not all_new:
        return None

    out = bytearray()
    _CID222_CAT_ORDER = (
        "style", "mount", "pet", "costume", "magrider", "flask",
        "wings", "tome", "boat", "sail", "fishing", "emblem", "badge", "aura", "framework",
    )
    ordered_cats = [c for c in _CID222_CAT_ORDER if c in per_cat_new] + [
        c for c in per_cat_new if c not in _CID222_CAT_ORDER
    ]
    for cat in ordered_cats:
        plist = per_cat_new[cat]
        htag = _COLLECTION_CAT_TAGS[cat]
        base_items = list(_native_collection_owned(cat))
        base_set = set(base_items)
        prior_extra: list[str] = []
        prior_seen: set[str] = set()
        for raw_prev in (existing_collections or ()):
            pp = str(raw_prev).strip()
            if pp and pp not in prior_seen and pp not in base_set and collection_category_for_prefab(pp) == cat:
                prior_seen.add(pp)
                prior_extra.append(pp)
        new_items = [p for p in plist if p not in base_set and p not in prior_seen]
        if not new_items:
            continue
        old_cnt = len(base_items) + len(prior_extra)
        new_cnt = old_cnt + len(new_items)
        out += htag + b"\x3e" + pc.uleb_enc((new_cnt << 4) | 8) + pc.uleb_enc((old_cnt << 4) | 0)
        for idx, p in enumerate(new_items, start=old_cnt):
            pb = p.encode("ascii", "ignore")
            out += pc.uleb_enc((idx << 4) | 4) + pc.uleb_enc(len(pb)) + pb
        out += b"\x08\x1e"

    if out:
        out += b"\x1e"
        return bytes(out)
    return None


def _native_collection_index() -> list[tuple[int, bytes]]:
    """Parse CID=222's `ce 13` collection index table into [(slot_tag, body), ...]."""
    c222 = load_base_lp_components().get(222, b"")
    off = c222.find(b"\xce\x13\xae")
    if off < 0:
        return []
    pos = off + 3
    try:
        cnt, pos = pc.uleb_dec(c222, pos)
        if c222[pos] != 0x00:
            return []
        pos += 1
        out: list[tuple[int, bytes]] = []
        for _ in range(cnt):
            tag, pos = pc.uleb_dec(c222, pos)
            end = c222.find(b"\x1e", pos)
            if end < 0:
                return out
            out.append((tag, c222[pos:end + 1]))
            pos = end + 1
        return out
    except Exception:
        return []


def _native_collection_owned(cat: str) -> list[str]:
    """Parse the ordered owned-collection list of one CID=222 category from the retail blob."""
    c222 = load_base_lp_components().get(222, b"")
    htag = _COLLECTION_CAT_TAGS.get(str(cat).strip().lower())
    if not c222 or not htag:
        return []
    off = c222.find(htag + b">")
    if off < 0:
        return []
    pos = off + len(htag) + 1
    try:
        cnt_tag, pos = pc.uleb_dec(c222, pos)
        pos += 1  # 00 marker
        items: list[str] = []
        for i in range(cnt_tag >> 4):
            tag, pos = pc.uleb_dec(c222, pos)
            ln, pos = pc.uleb_dec(c222, pos)
            if tag != ((i << 4) | 4):
                return items
            items.append(c222[pos:pos + ln].decode("ascii", "ignore"))
            pos += ln
        return items
    except Exception:
        return []


def _native_collection_equipped(cat: str) -> list[str]:
    """Parse the 18 per-class equipped slots of one CID=222 category from the retail blob."""
    c222 = load_base_lp_components().get(222, b"")
    htag = _COLLECTION_CAT_TAGS.get(str(cat).strip().lower())
    if not c222 or not htag:
        return []
    cat_off = c222.find(htag + b">")
    if cat_off < 0:
        return []
    eq = c222.find(b"\xbe\x01\xa8\x02\x00", cat_off)
    if eq < 0:
        return []
    pos = eq + 5
    slots: list[str] = []
    try:
        for _ in range(18):
            _tag, pos = pc.uleb_dec(c222, pos)
            ln, pos = pc.uleb_dec(c222, pos)
            slots.append(c222[pos:pos + ln].decode("ascii", "ignore"))
            pos += ln
    except Exception:
        return slots
    return slots


def build_collection_equip_delta(class_id: int, category: str, prefab: str) -> bytes | None:
    """Build a CID=222 per-class equip/unequip delta (DELTA mode omits `00` and updates the target class slot)."""
    cat = str(category).strip().lower()
    if cat == "style":
        return None
    htag = _COLLECTION_CAT_TAGS.get(cat)
    if not htag:
        return None
    cls = max(0, min(17, int(class_id)))
    vb = str(prefab or "").strip().encode("ascii", "ignore")
    out = bytearray(htag + b"\xbe\x01\xa8\x02")
    out += pc.uleb_enc((cls << 4) | 4) + pc.uleb_enc(len(vb)) + vb
    out += b"\x08\x1e\x1e"
    return bytes(out)


def build_deals_expirations_body(deal_ids: list[str]) -> bytes:
    """Encode HandleDealsExpirations RPC arg bytes (`ff ff 7f 7f` max validity; sig=83)."""
    ids = list(deal_ids or [])
    for cat_key in ("dailyDeals", "flashDeals", "progressionDeals"):
        if cat_key not in ids:
            ids.append(cat_key)
    arr1 = bytearray()
    arr2 = bytearray()
    for i, did in enumerate(ids):
        idx_tag = pc.uleb_enc((i << 4) | 4)
        db = did.encode("ascii", "ignore")
        arr1 += idx_tag + pc.uleb_enc(len(db)) + db
        arr2 += idx_tag + b"\xff\xff\x7f\x7f"
    hdr1 = pc.uleb_enc((len(ids) << 4) | 0x08) + b"\x00"
    hdr2 = pc.uleb_enc((len(ids) << 4) | 0x04) + b"\x00"
    inner = b"\x3e" + hdr1 + bytes(arr1) + b"\x08\xbe\x01" + hdr2 + bytes(arr2) + b"\x08\x1e"
    return b"\x08" + pc.uleb_enc(len(inner)) + inner


class StoreCatalogSanitizer:
    """Store catalog manager (Client461/CN1044 asset validation, dynamic `ProductFilter:`, transitive `arr2` fulfillments)."""

    def __init__(self, raw_catalog: dict | None):
        import rpc_codec

        self.is_intl = comp40_is_intl()
        if self.is_intl:
            self.valid_dds, self.valid_bps = load_intl461_valid_assets()
            self.valid_prefabs: set[str] = set()
        else:
            cn_dds, cn_bps, cn_prefabs = load_cn1044_valid_assets()
            self.valid_dds = load_cn_valid_dds() | cn_dds
            self.valid_bps = cn_bps
            self.valid_prefabs = cn_prefabs
        self.books: dict[str, bytes] = {}
        self.products_by_id: dict[str, tuple[str, bytes, list[bytes]]] = {}
        self.fulfillments_by_id: dict[str, list[bytes]] = {}
        self.deal_ids: list[str] = []
        if not raw_catalog:
            return
        for bname, raw_rpc in raw_catalog.items():
            raw = bytes.fromhex(raw_rpc) if isinstance(raw_rpc, str) else (
                bytes(raw_rpc) if isinstance(raw_rpc, (bytes, bytearray)) else bytes.fromhex(raw_rpc.get("hex", ""))
            )
            parsed = self._parse_book_rpc(raw, rpc_codec)
            if parsed is None:
                self.books[bname] = raw
                continue
            name, arr1, arr2 = parsed
            for f in arr2:
                fpid = self._fulfill_pid(f)
                if fpid:
                    self.fulfillments_by_id.setdefault(fpid, []).append(f)
            fb_dds = _CN_FALLBACK_STORE_DDS_MAP.get(bname, b"ui/store/ui_store_chaos_box_01.dds")
            clean_arr1, clean_arr2 = self._sanitize_book_entries(bname, arr1, arr2, fb_dds)
            if bname == "DAILY_DEALS":
                self.deal_ids = [self._entry_pid(x) for x in clean_arr1]
            for it in clean_arr1:
                pid = self._entry_pid(it)
                if pid and pid not in self.products_by_id:
                    ful = [f for f in clean_arr2 if self._fulfill_pid(f) == pid]
                    for f in self.fulfillments_by_id.get(pid, []):
                        if f not in ful:
                            ful.append(f)
                    self.products_by_id[pid] = (bname, it, ful)
            self.books[bname] = self._rebuild_book_rpc(bname, clean_arr1, clean_arr2, rpc_codec)

    @staticmethod
    def _entry_pid(entry: bytes) -> str:
        if len(entry) >= 3 and entry[0] == 0x08:
            ln, pos = pc.uleb_dec(entry, 1)
            return entry[pos:pos + ln].decode("ascii", "ignore")
        return ""

    @staticmethod
    def _fulfill_pid(entry: bytes) -> str:
        if len(entry) >= 3 and entry[0] == 0x08:
            ln, pos = pc.uleb_dec(entry, 1)
            return entry[pos:pos + ln].decode("ascii", "ignore")
        return ""

    @staticmethod
    def _parse_book_rpc(raw_rpc: bytes, rpc_codec):
        r = rpc_codec.parse(raw_rpc)
        if not (r.ok and r.args and isinstance(r.args[0][1], (bytes, bytearray))):
            return None
        inner = bytes(r.args[0][1])
        if len(inner) < 6 or inner[0] != 0x08:
            return None
        blen, p = pc.uleb_dec(inner, 1)
        bname = inner[p:p + blen].decode("ascii", "replace")
        p += blen
        if inner[p:p + 3] != b"\xbe\x01\xae":
            return None
        p += 3
        cnt1, p = pc.uleb_dec(inner, p)
        p += 1
        arr1: list[bytes] = []
        for i in range(cnt1):
            exp = pc.uleb_enc((i << 4) | 4)
            if inner[p:p + len(exp)] != exp:
                return None
            p += len(exp)
            start = p
            if i + 1 < cnt1:
                nxt = pc.uleb_enc(((i + 1) << 4) | 4)
                s = p + 10
                end = -1
                while True:
                    cand = inner.find(b"\x1e" + nxt + b"\x08", s)
                    if cand == -1:
                        return None
                    idlen_off = cand + 1 + len(nxt) + 1
                    idlen = inner[idlen_off]
                    pid = inner[idlen_off + 1:idlen_off + 1 + idlen]
                    nb = inner[idlen_off + 1 + idlen:idlen_off + 1 + idlen + 1]
                    if idlen >= 6 and re.fullmatch(rb"[A-Za-z0-9_]+", pid) and nb in (b"\x18", b"\x28", b"\x10"):
                        end = cand + 1
                        break
                    s = cand + 1
            else:
                if b"\x1e\x08\xbe\x02" in inner[p:]:
                    end = inner.find(b"\x1e\x08\xbe\x02", p) + 1
                else:
                    end = len(inner) - 2
            arr1.append(inner[start:end])
            p = end

        arr2: list[bytes] = []
        if inner[p:p + 4] == b"\x08\xbe\x02\xae":
            p += 4
            cnt2, p = pc.uleb_dec(inner, p)
            p += 1
            for j in range(cnt2):
                exp = pc.uleb_enc((j << 4) | 4)
                if inner[p:p + len(exp)] != exp:
                    break
                p += len(exp)
                start = p
                if j + 1 < cnt2:
                    nxt = pc.uleb_enc(((j + 1) << 4) | 4)
                    s = p + 6
                    while True:
                        cand = inner.find(b"\x1e\x08\x1e" + nxt, s)
                        if cand == -1:
                            cand = inner.find(b"\x1e" + nxt, s)
                            if cand == -1:
                                end = len(inner) - 2
                                break
                            end = cand + 1
                        else:
                            end = cand + 3
                        if end + len(nxt) < len(inner) and inner[end + len(nxt)] in (0x00, 0x08):
                            break
                        s = cand + 1
                else:
                    end = len(inner) - 2
                arr2.append(inner[start:end])
                p = end
        return bname, arr1, arr2

    def _has_valid_dds_only(self, entry: bytes) -> bool:
        ddss = [m.decode("ascii", "ignore").lower() for m in re.findall(rb"(?:ui|textures)/[A-Za-z0-9_./-]+\.(?:dds|png)", entry)]
        return all((d in self.valid_dds or os.path.basename(d) in self.valid_dds) for d in ddss)

    def _has_valid_bps_only(self, entry: bytes, *, check_eq_stems: bool = False) -> bool:
        if not self.valid_bps:
            return True
        for m in re.finditer(rb"([A-Za-z0-9_.\[\]-]+\.blueprint)", entry):
            bp = m.group(1).decode("ascii", "ignore").lower()
            # Strip accidental leading length-prefix digit captured before ASCII path
            if bp not in self.valid_bps:
                trimmed = False
                for k in range(1, min(4, len(bp) - 10)):
                    if bp[k:] in self.valid_bps:
                        trimmed = True
                        break
                if not trimmed:
                    return False
        if check_eq_stems:
            for m in re.finditer(rb"/(equipment_[A-Za-z0-9_.\[\]-]+)", entry):
                stem = m.group(1).decode("ascii", "ignore").lower()
                if not stem.endswith(".blueprint") and (stem + ".blueprint") not in self.valid_bps and stem not in self.valid_bps:
                    return False
        return True

    def _has_valid_461_assets_only(self, entry: bytes) -> bool:
        return self._has_valid_dds_only(entry) and self._has_valid_bps_only(entry)

    def _has_valid_cn1044_non_dds_assets(self, entry: bytes) -> bool:
        if not self._has_valid_bps_only(entry, check_eq_stems=True):
            return False
        if self.valid_prefabs:
            for m in re.finditer(rb"(?:item|collections|placeable|npc|abilities|gameplay)/[A-Za-z0-9_./-]+", entry):
                pf = m.group(0).decode("ascii", "ignore").lower().lstrip("/")
                if pf.startswith("prefabs/"):
                    pf = pf[8:]
                if pf.endswith(".binfab"):
                    pf = pf[:-7]
                if pf not in self.valid_prefabs:
                    return False
        return True

    def _has_valid_cn1044_assets_only(self, entry: bytes) -> bool:
        return self._has_valid_dds_only(entry) and self._has_valid_cn1044_non_dds_assets(entry)

    @staticmethod
    def _convert_usd_only_price_block(entry: bytes) -> bytes:
        """Convert USD-only or empty-price store entries to dual TWC (Credits) + TWP (Cubits) token prices."""
        if not entry or (b"TWC" in entry) or (b"TWP" in entry):
            return entry
        p_start = entry.find(b"\xbe\x09")
        if p_start < 0:
            return entry
        after_tag = entry[p_start + 2:]
        if after_tag.startswith(b"\x2e\x00"):
            arr_end = p_start + 4
            if entry[arr_end:arr_end + 3] != b"\x08\xa0\x01":
                return entry
            usd_cents = 999
        elif after_tag.startswith(b"\xae"):
            try:
                _cnt, pos = pc.uleb_dec(entry, p_start + 3)
            except Exception:
                return entry
            if pos >= len(entry) or entry[pos] != 0x00:
                return entry
            pos += 1
            arr_end = entry.find(b"\x08\xa0\x01", pos)
            if arr_end < 0:
                return entry
            usd_cents = 999
            m_usd = re.search(rb"\x08\x03USD\x10", entry[pos:arr_end])
            if m_usd:
                try:
                    zz_val, _ = pc.uleb_dec(entry, pos + m_usd.end())
                    usd_cents = pc.zz_dec(zz_val)
                except Exception:
                    usd_cents = 999
        else:
            return entry

        if usd_cents <= 0:
            twc_price = 0
            twp_price = 0
        else:
            twc_price = max(100, int(usd_cents))
            twp_price = max(250, int(round(usd_cents * 2.5)))
        new_prices = (
            b"\xbe\x09\xae\x02\x00"
            + b"\x04\x08\x03TWC\x10" + pc.uleb_enc(pc.zz_enc(twc_price)) + b"\x20\x00\x1e"
            + b"\x14\x08\x03TWP\x10" + pc.uleb_enc(pc.zz_enc(twp_price)) + b"\x20\x00\x1e"
        )
        return entry[:p_start] + new_prices + entry[arr_end:]

    def _sanitize_book_entries(
        self, bname: str, arr1: list[bytes], arr2: list[bytes], fallback_dds: bytes
    ) -> tuple[list[bytes], list[bytes]]:
        if self.is_intl:
            chosen = [self._convert_usd_only_price_block(it) for it in arr1 if self._has_valid_461_assets_only(it)]
            kept_arr2 = [f for f in arr2 if self._has_valid_461_assets_only(f)]
            return chosen, kept_arr2

        native_ok: list[bytes] = []
        for it in arr1:
            pid_b = self._entry_pid(it).encode("ascii", "ignore")
            if bname == "PLAYERCLASS" and any(k in pid_b for k in (b"SOLARION", b"BARD", b"CRIMEFIGHTER", b"VANGUARDIAN")):
                continue
            if self._has_valid_cn1044_assets_only(it):
                native_ok.append(it)

        if bname == "DAILY_DEALS":
            # Put TWC/TWP (non -1 USD) CN-valid deals FIRST so Welcome Spotlight never renders `-0.01 USD`
            twc_first = [x for x in native_ok if (b"TWC" in x or b"TWP" in x)]
            others = [self._convert_usd_only_price_block(x) for x in native_ok if not (b"TWC" in x or b"TWP" in x)]
            chosen = twc_first + others
        elif native_ok:
            chosen = [self._convert_usd_only_price_block(x) for x in native_ok]
        else:
            # Books where all items lack CN native DDS (e.g. RECENTLY_ADDED, CRYSTAL): only keep CN-valid prefabs/bps and rewrite .dds
            chosen = [
                self._convert_usd_only_price_block(_rewrite_missing_dds_in_entry(it, self.valid_dds, fallback_dds))
                for it in arr1
                if self._has_valid_cn1044_non_dds_assets(it)
                and not any(k in it for k in _CN_EXCLUDED_PRODUCT_KEYWORDS[:4])
            ]

        kept_pids = {self._entry_pid(it) for it in chosen}
        ref_blob = b"".join(chosen)
        kept_arr2: list[bytes] = []
        kept_f_set: set[int] = set()
        changed = True
        while changed:
            changed = False
            for idx_f, f in enumerate(arr2):
                if idx_f in kept_f_set:
                    continue
                if not self._has_valid_cn1044_assets_only(f):
                    continue
                fpid = self._fulfill_pid(f)
                if fpid and (fpid in kept_pids or fpid.encode("ascii", "ignore") in ref_blob):
                    kept_f_set.add(idx_f)
                    kept_arr2.append(f)
                    ref_blob += b"\x00" + f
                    changed = True
        return chosen, kept_arr2

    @staticmethod
    def _rebuild_book_rpc(book_name: str, arr1: list[bytes], arr2: list[bytes], rpc_codec) -> bytes:
        bn = book_name.encode("ascii")
        inner = bytearray(b"\x08" + pc.uleb_enc(len(bn)) + bn)
        if arr1:
            inner += b"\xbe\x01\xae" + pc.uleb_enc(len(arr1)) + b"\x00"
            for i, it in enumerate(arr1):
                inner += pc.uleb_enc((i << 4) | 4) + it
        else:
            inner += b"\xbe\x01\x2e\x00"
        if arr2:
            inner += b"\x08\xbe\x02\xae" + pc.uleb_enc(len(arr2)) + b"\x00"
            for j, f in enumerate(arr2):
                inner += pc.uleb_enc((j << 4) | 4) + f
            inner += b"\x08\x1e"
        else:
            inner += b"\x08\xbe\x02\x2e\x00\x08\x1e"
        arg = b"\x08" + pc.uleb_enc(len(inner)) + bytes(inner)
        nb = b"HandleProductBookResponse"
        # Exact TWN wire format matching captures: 03 <sender> 0e <arg> 16 <name> 23 53 0f
        return (
            b"\x03" + pc.uleb_enc(0)
            + b"\x0e" + pc.uleb_enc(len(arg)) + arg
            + b"\x16" + pc.uleb_enc(len(nb)) + nb
            + b"\x23" + pc.uleb_enc(83) + b"\x0f"
        )

    def get_book_rpc(self, book_name: str, rpc_codec) -> bytes | None:
        if book_name in self.books:
            return self.books[book_name]
        if book_name.startswith("ProductFilter:"):
            raw_ids = [tok.strip() for tok in book_name[len("ProductFilter:"):].split(",") if tok.strip()]
            matched_arr1: list[bytes] = []
            matched_arr2: list[bytes] = []
            seen: set[str] = set()
            for pid in raw_ids:
                if pid in seen or pid not in self.products_by_id:
                    continue
                seen.add(pid)
                _, item_bytes, ful_list = self.products_by_id[pid]
                matched_arr1.append(item_bytes)
                matched_arr2.extend(ful_list)
            return self._rebuild_book_rpc(book_name, matched_arr1, matched_arr2, rpc_codec)
        return None

    def extract_product_rewards(self, product_id: str, _visited: set[str] | None = None) -> dict:
        """Resolve a catalog product_id into concrete {'items': {prefab: qty}, 'collections': [...], 'entitlements': [...]}."""
        pid = str(product_id or "").strip()
        items: dict[str, int] = {}
        collections: list[str] = []
        entitlements: list[str] = []
        seen_cols: set[str] = set()
        seen_ents: set[str] = set()
        visited = set(_visited or ())
        if not pid or pid in visited:
            return {"items": items, "collections": collections, "entitlements": entitlements}
        visited.add(pid)

        def _add_col(c: str) -> None:
            if c and c not in seen_cols:
                seen_cols.add(c)
                collections.append(c)

        def _add_ent(e: str) -> None:
            for exp in expand_product_entitlements(e):
                if exp and exp not in seen_ents:
                    seen_ents.add(exp)
                    entitlements.append(exp)

        if pid.startswith("PLAYERCLASS_") or pid in _PACK_TO_ENTITLEMENTS:
            _add_ent(pid)

        def _scan_structured(blob: bytes) -> None:
            i = 0
            n_blob = len(blob)
            while i < n_blob - 4:
                if blob[i] == 0x00 and i + 3 < n_blob and blob[i + 2] == 0x18:
                    fid = blob[i + 1]
                    try:
                        ln, str_pos = pc.uleb_dec(blob, i + 3)
                    except Exception:
                        i += 1
                        continue
                    if 1 <= ln <= 160 and str_pos + ln <= n_blob:
                        raw_name = blob[str_pos:str_pos + ln]
                        if all(32 <= b < 127 for b in raw_name):
                            name = raw_name.decode("ascii", "ignore")
                            after = str_pos + ln
                            qty = 1
                            if after + 5 <= n_blob and blob[after] == 0x24:
                                try:
                                    qty = max(1, int(round(struct.unpack("<f", blob[after + 1:after + 5])[0])))
                                except Exception:
                                    qty = 1
                            if fid == 0x0A:
                                if name.startswith("item/") or name.startswith("placeable/"):
                                    items[name] = items.get(name, 0) + qty
                            elif fid == 0x10:
                                _add_col(name)
                            elif fid in (0x02, 0x06, 0x0E, 0x14, 0x18, 0x1A, 0x1C, 0x1E):
                                if name.startswith("PLAYERCLASS_"):
                                    _add_ent(name)
                                elif collection_category_for_prefab(name):
                                    _add_col(name)
                            elif name.startswith("PLAYERCLASS_"):
                                _add_ent(name)
                            elif name.startswith("collections/") and collection_category_for_prefab(name):
                                _add_col(name)
                            elif name.startswith("item/"):
                                items[name] = items.get(name, 0) + qty
                            i = after
                            continue
                i += 1

        rec = self.products_by_id.get(pid)
        all_fuls: list[bytes] = list(self.fulfillments_by_id.get(pid, []))
        if rec:
            _, ib, fuls = rec
            for f in fuls:
                if f not in all_fuls:
                    all_fuls.append(f)
            _scan_structured(ib)

            # Bundle sub-product list (`be 08 <uleb count<<4|?> 00 <entries>`) decoded cleanly via ULEB
            b_idx = ib.find(b"\xbe\x08")
            while b_idx >= 0:
                try:
                    cnt_tag, p_arr = pc.uleb_dec(ib, b_idx + 2)
                    if p_arr < len(ib) and ib[p_arr] == 0x00:
                        p_arr += 1
                        arr_cnt = cnt_tag >> 4 if (cnt_tag & 0x0F) in (0x08, 0x0E) else cnt_tag
                        for _ in range(min(arr_cnt, 64)):
                            _etag, p_arr = pc.uleb_dec(ib, p_arr)
                            sln, p_arr = pc.uleb_dec(ib, p_arr)
                            if p_arr + sln > len(ib):
                                break
                            sub_id = ib[p_arr:p_arr + sln].decode("ascii", "ignore")
                            p_arr += sln
                            if sub_id.startswith("PLAYERCLASS_") or sub_id in _PACK_TO_ENTITLEMENTS:
                                _add_ent(sub_id)
                            elif (sub_id in self.products_by_id or sub_id in self.fulfillments_by_id) and sub_id != pid and sub_id not in visited:
                                sub = self.extract_product_rewards(sub_id, visited)
                                for k, v in sub["items"].items():
                                    items[k] = items.get(k, 0) + v
                                for c in sub["collections"]:
                                    _add_col(c)
                                for e in sub["entitlements"]:
                                    _add_ent(e)
                except Exception:
                    pass
                b_idx = ib.find(b"\xbe\x08", b_idx + 2)

        for ful in all_fuls:
            _scan_structured(ful)
            for tok_b in re.findall(
                rb"(?:PLAYERCLASS_[A-Z0-9_]+|collections/[a-z0-9_/]+|item/[a-z0-9_/\[\].-]+|equipment_[a-zA-Z0-9_\[\].-]+\.blueprint)",
                ful,
            ):
                tok = tok_b.decode("ascii", "ignore")
                if tok.startswith("PLAYERCLASS_"):
                    _add_ent(tok)
                elif collection_category_for_prefab(tok):
                    _add_col(tok)
                elif tok.startswith("item/") and tok not in items:
                    items[tok] = 1

        return {"items": items, "collections": collections, "entitlements": entitlements}


QUEST_MILESTONES = QUEST_MILESTONES  # exported symbol keep

_LOOT_TABLE = [
    "$prefabs_item_crafting_warpseed_item_name",
    "$prefabs_item_crafting_bulb_sun_item_name",
    "$prefabs_item_crafting_mushroomparts_item_name",
    "$prefabs_item_crafting_buggoo_item_name",
    "$prefabs_loot_Hat_equipment_hat_033_name",
    "$prefabs_loot_Face_1_8_name",
]

BIOME_MOB_PROFILES: dict[str, dict] = {
    "hub_outer": {
        "ground": ("biped_mushroom", "spider_brown"),
        "flyer": ("bee",),
        "elite": ("spider_crystal",),
        "bosses": ("biped_mushroom_boss",),
        "mobs": ("biped_mushroom", "spider_brown", "bee", "spider_crystal"),
        "hp_mult": 0.85, "xp": 90, "flux": (55, 110), "glim": (100, 190),
        "bag_items": ("item/crafting/bulb_sun", "item/crafting/mushroomparts", "item/crafting/warpseed"),
    },
    "highlands": {
        "ground": ("biped_mushroom", "spider_brown", "spider_crystal"),
        "flyer": ("bee", "dragon_ice"),
        "elite": ("golem_ice", "wraith_rimetalon"),
        "bosses": ("biped_mushroom_boss", "dragon_ice_boss"),
        "mobs": ("biped_mushroom", "spider_brown", "spider_crystal", "bee", "dragon_ice", "golem_ice", "wraith_rimetalon"),
        "hp_mult": 1.0, "xp": 110, "flux": (75, 145), "glim": (130, 230),
        "bag_items": ("item/crafting/ore_common", "item/crafting/ore_uncommon", "item/crafting/warpseed"),
    },
    "dragonfire": {
        "ground": ("biped_tail_dragon_balewarrior", "biped_baleman", "beetle_firebug", "crab_lava", "biped_skeleton_drak_lava"),
        "flyer": ("dragon_balefire", "wraith_emberdrake", "bat_balefly", "bee_magmito"),
        "elite": ("biped_tail_dragon_balecaster", "golem_flamer", "dragon_balefire"),
        "bosses": ("biped_baleking_boss", "biped_tail_dragon_balecaster_boss", "dragon_balefire_boss"),
        "mobs": ("biped_tail_dragon_balewarrior", "biped_baleman", "beetle_firebug", "crab_lava", "dragon_balefire", "wraith_emberdrake", "golem_flamer"),
        "hp_mult": 1.45, "xp": 180, "flux": (130, 240), "glim": (180, 320),
        "bag_items": ("item/crafting/dragonflame", "item/crafting/ore_fire", "item/crafting/dragoncoin"),
    },
    "candoria": {
        "ground": ("biped_candy_ginger_man", "biped_candy_icecream_man", "biped_candy_muffin_man", "beetle_candy"),
        "flyer": ("bee_candy", "bat_candy"),
        "elite": ("punchbot_candy_cake", "crab_candy_muffinmaker"),
        "bosses": ("biped_candy_muffin_king_boss", "punchbot_candy_cake_boss"),
        "mobs": ("biped_candy_ginger_man", "biped_candy_icecream_man", "biped_candy_muffin_man", "bee_candy", "bat_candy", "punchbot_candy_cake"),
        "hp_mult": 1.15, "xp": 135, "flux": (95, 175), "glim": (150, 260),
        "bag_items": ("item/crafting/cupcake", "item/crafting/chocolatealgae", "item/crafting/chaoscore"),
    },
    "neoncity": {
        "ground": ("biped_robot", "robot_cannon_biped", "spider_robot"),
        "flyer": ("robot_cannon_flying", "bee_cyberdrone", "robowraith"),
        "elite": ("punchbot", "robot_cannon_biped"),
        "bosses": ("biped_robot_boss", "robot_cannon_biped_boss", "robowraith_boss", "punchbot_boss"),
        "mobs": ("biped_robot", "robot_cannon_biped", "spider_robot", "robot_cannon_flying", "bee_cyberdrone", "punchbot"),
        "hp_mult": 1.35, "xp": 165, "flux": (120, 210), "glim": (160, 290),
        "bag_items": ("item/crafting/robotparts", "item/crafting/plasmium", "item/crafting/ancientgears"),
    },
    "faeforest": {
        "ground": ("fae_darkfae_fwarrior", "fae_darkfae_mcaster", "spider_fae"),
        "flyer": ("bat_faewing",),
        "elite": ("fae_darkfae_fwarrior",),
        "bosses": ("fae_darkfae_king_boss", "fae_darkfae_queen_boss"),
        "mobs": ("fae_darkfae_fwarrior", "fae_darkfae_mcaster", "spider_fae", "bat_faewing"),
        "hp_mult": 1.1, "xp": 125, "flux": (85, 160), "glim": (140, 245),
        "bag_items": ("item/crafting/faeriedust", "item/crafting/enchwood", "item/crafting/dreamdew"),
    },
    "cursedvale": {
        "ground": ("biped_skeleton_knight", "biped_zombie", "biped_wight_caster"),
        "flyer": ("bat_shadow",),
        "elite": ("biped_skeleton_drak",),
        "bosses": ("biped_death_knight_boss", "biped_wight_king_boss"),
        "mobs": ("biped_skeleton_knight", "biped_zombie", "biped_wight_caster", "bat_shadow", "biped_skeleton_drak"),
        "hp_mult": 1.3, "xp": 155, "flux": (110, 200), "glim": (155, 275),
        "bag_items": ("item/crafting/bones", "item/crafting/pumpkin", "item/crafting/shadowseve_candycorn"),
    },
    "desert": {
        "ground": ("biped_cactusman", "crab_desert", "beetle_scarab"),
        "flyer": ("bee",),
        "elite": ("trog_dino", "beetle_golden"),
        "bosses": ("biped_cactusking_boss", "beetle_golden_boss"),
        "mobs": ("biped_cactusman", "crab_desert", "beetle_scarab", "bee", "trog_dino", "beetle_golden"),
        "hp_mult": 1.25, "xp": 145, "flux": (105, 190), "glim": (145, 255),
        "bag_items": ("item/crafting/ore_rare", "item/crafting/sunsap", "item/crafting/goldensoul"),
    },
    "spires": {
        "ground": ("biped_terracotta", "fae_radiant_melee", "fae_radiant_caster", "beetle_jade"),
        "flyer": ("dragonfly_jade",),
        "elite": ("giant_terracotta", "radiant_knight", "giant_radiant"),
        "bosses": ("beetle_jade_boss", "giant_terracotta"),
        "mobs": ("biped_terracotta", "fae_radiant_melee", "fae_radiant_caster", "beetle_jade", "dragonfly_jade", "radiant_knight", "giant_radiant"),
        "hp_mult": 1.5, "xp": 195, "flux": (140, 260), "glim": (190, 340),
        "bag_items": ("item/crafting/bamboo", "item/crafting/radiantshard", "item/crafting/cinnabark"),
    },
    "geode": {
        "ground": ("biped_mushroom_cave", "beetle_cave"),
        "flyer": ("spider_crystal",),
        "elite": ("golem_minebot",),
        "bosses": ("biped_mushroom_cave_boss", "beetle_cave_boss"),
        "mobs": ("biped_mushroom_cave", "beetle_cave", "spider_crystal", "golem_minebot"),
        "hp_mult": 1.6, "xp": 220, "flux": (160, 290), "glim": (210, 370),
        "bag_items": ("item/crafting/delvekey_01_fragment", "item/crafting/crystalline_core", "item/crafting/geminite", "item/crafting/sparkzite"),
    },
    "club": {
        "ground": ("biped_mushroom", "beetle_ladybug"),
        "flyer": ("bee",),
        "elite": ("spider_brown",),
        "bosses": ("biped_mushroom_boss", "beetle_golden_boss"),
        "mobs": ("biped_mushroom", "beetle_ladybug", "bee", "spider_brown"),
        "hp_mult": 0.9, "xp": 100, "flux": (70, 130), "glim": (120, 210),
        "bag_items": ("item/crafting/builderite", "item/crafting/buildersblossom", "item/crafting/bulb_sun"),
    },
    "shadow": {
        "ground": ("shadowtitan/spikewalker_minion_spikebot", "shadowtitan/pinatagod_minion_pinman_basic", "shadowtitan/hydra_snake", "shadow_knight", "beetle_shadow", "wraith_strangler"),
        "flyer": ("bat_shadow", "bee_shadow"),
        "elite": ("shadowtitan/hydra_snake", "shadow_knight"),
        "bosses": ("shadowtitan/spikewalker", "shadowtitan/pinatagod", "shadowtitan/hydra", "shadowtitan/dreadnought"),
        "mobs": ("shadowtitan/spikewalker_minion_spikebot", "shadowtitan/pinatagod_minion_pinman_basic", "shadowtitan/hydra_snake", "shadow_knight", "beetle_shadow", "wraith_strangler", "bat_shadow", "bee_shadow"),
        "hp_mult": 1.75, "xp": 260, "flux": (190, 340), "glim": (240, 420),
        "bag_items": ("item/crafting/shadowshard", "item/crafting/shadowsoul", "item/crafting/titansoul", "item/lootbox/chaoschest_notrade"),
    },
    "tundra": {
        "ground": ("fae_frostfae_fwarrior", "fae_frostfae_fcaster", "fae_frostfae_mwarrior", "biped_yeti", "biped_wight", "beetle_icebeetle", "golem_ice"),
        "flyer": ("dragon_ice", "wraith_rimetalon", "fae_frostfae_fcaster"),
        "elite": ("biped_yeti", "biped_wight_caster", "golem_ice", "wraith_rimetalon"),
        "bosses": ("biped_yeti_boss", "biped_wight_king_boss", "dragon_ice_boss", "wraith_rimetalon_boss", "beetle_icebeetle_boss"),
        "mobs": ("fae_frostfae_fwarrior", "fae_frostfae_fcaster", "biped_yeti", "biped_wight", "beetle_icebeetle", "golem_ice", "dragon_ice", "wraith_rimetalon"),
        "hp_mult": 1.25, "xp": 145, "flux": (105, 190), "glim": (145, 260),
        "bag_items": ("item/crafting/ore_ice", "item/crafting/bulb_sun", "item/crafting/warpseed"),
    },
    "jurassic": {
        "ground": ("trog_dino", "beetle_sabretooth", "triceratops_event_dino"),
        "flyer": ("dragonfly_jade",),
        "elite": ("trog_dino", "trex_event_dino", "scissorhand_event_dino", "archeoceratops_event_dino"),
        "bosses": ("trog_dinoboss",),
        "mobs": ("trog_dino", "beetle_sabretooth", "triceratops_event_dino", "trex_event_dino", "dragonfly_jade"),
        "hp_mult": 1.35, "xp": 165, "flux": (120, 215), "glim": (160, 290),
        "bag_items": ("item/crafting/warpseed", "item/crafting/sunsap", "item/crafting/ore_rare"),
    },
    "treasure_isles": {
        "ground": ("biped_pirate_melee", "biped_pirate_cannoneer", "crab_coralshell", "biped_tail_dragon_pirate"),
        "flyer": ("bee", "bat_faewing"),
        "elite": ("biped_pirate_captain", "crab_coralshell"),
        "bosses": ("biped_pirate_captain_boss",),
        "mobs": ("biped_pirate_melee", "biped_pirate_cannoneer", "crab_coralshell", "biped_tail_dragon_pirate", "biped_pirate_captain"),
        "hp_mult": 1.30, "xp": 155, "flux": (115, 205), "glim": (155, 275),
        "bag_items": ("item/crafting/goldensoul", "item/crafting/sunsap", "item/crafting/bulb_sun"),
    },
    "drowned": {
        "ground": ("biped_tail_shark_basic", "biped_tail_shark_spear", "biped_tail_shark_caster", "biped_pirate_undead_melee", "biped_pirate_undead_cannoneer", "crab_coralshell"),
        "flyer": ("bee_shadow", "bat_shadow"),
        "elite": ("biped_tail_shark_caster", "biped_pirate_undead_captain"),
        "bosses": ("biped_tail_shark_caster_boss", "biped_pirate_undead_captain_boss"),
        "mobs": ("biped_tail_shark_basic", "biped_tail_shark_spear", "biped_tail_shark_caster", "biped_pirate_undead_melee", "biped_pirate_undead_cannoneer", "crab_coralshell"),
        "hp_mult": 1.35, "xp": 165, "flux": (120, 215), "glim": (160, 290),
        "bag_items": ("item/crafting/goldensoul", "item/crafting/sunsap", "item/crafting/bulb_sun"),
    },
}

_AI_RANDOM_DISPLAY_NAMES: tuple[str, ...] = (
    "Starlight", "AetherBlade", "PixelFox", "Valkyrie", "ShadowKite", "FrostNova",
    "CrimsonWing", "Mochi", "Zephyr", "Kurogane", "Luminos", "Vortex",
    "NekoMancer", "Solstice", "DracoRex", "Cobalt", "Astral", "ChibiKnight",
    "Prism", "Emberfall", "Sora", "Kitsune", "NovaSpark", "Obsidian",
    "Lyra", "Cinder", "Breeze", "Echo", "Aurelia", "RiftWalker",
    "RuneCraft", "Velvet", "Tempest", "Glacier", "Sunweaver", "Nightshade",
    "Quartz", "Sylph", "Ignis", "Wisp", "Onyx", "Seraph",
    "Terra", "Gale", "Moonblade", "Skyward", "Chronos", "Blaze",
    "Hoshino", "Kaelen", "Mirage", "TroveCub", "VoxelFox", "StarDust",
    "Arcadia", "Hyperion", "Zephyrus", "DawnStar", "Lumen", "Fenrir",
)
_AI_NAME_PREFIXES: tuple[str, ...] = (
    "Star", "Frost", "Neon", "Shadow", "Solar", "Lunar", "Pixel", "Amber",
    "Kuro", "Sky", "Rune", "Blaze", "Echo", "Nova", "Cinder", "Aether",
    "Crimson", "Drift", "Velvet", "Pulse", "Spark", "Draco", "Silver", "Azure",
)
_AI_NAME_SUFFIXES: tuple[str, ...] = (
    "Blade", "Wing", "Fox", "Nova", "Spark", "Walker", "Weaver", "Craft",
    "Knight", "Fang", "crest", "Mist", "Byte", "Flare", "Cloud", "Bolt",
    "Shade", "Song", "Star", "Rune", "Heart", "Dash", "Claw", "Pulse",
)

_AI_APPEARANCE_POOLS_CACHE: dict | None = None
_AI_CLEAN_CID44_IDLE = bytes.fromhex("00101e000010001e")
_AI_CLEAN_CID18_IDLE = bytes.fromhex("0000240000803f34000000001e")
_AI_CLEAN_CID81_UNMOUNT = bytes.fromhex("00001018200130001e")

_CLASS_COSTUME_PREFIXES: dict[int, tuple[str, ...]] = {
    0: ("knight_",),
    1: ("gunslinger_",),
    2: ("fae_trickster_", "faetrickster_", "fae_"),
    3: ("dracolyte_",),
    4: ("neon_ninja_", "neonninja_", "ninja_"),
    5: ("candybarbarian_", "candy_"),
    6: ("ice_mage_", "icemage_", "icesage_"),
    7: ("shadow_hunter_", "shadowhunter_"),
    8: ("pirate_",),
    9: ("adventurer_", "boomeranger_"),
    10: ("tomb_raiser_", "tombraiser_"),
    11: ("lunar_lancer_", "lunarlancer_"),
    12: ("spirittank_", "spirit_tank_", "revenant_"),
    13: ("chloromancer_",),
    14: ("dino_tamer_", "dinotamer_"),
    15: ("crimefighter_", "vanguardian_"),
    16: ("bard_",),
    17: ("solarion_",),
}
_CLASS_WEAPON_POOL_KEY: dict[int, str] = {
    0: "weapon_melee", 4: "weapon_melee", 5: "weapon_melee",
    1: "weapon_pistol", 8: "weapon_pistol", 14: "weapon_pistol",
    2: "weapon_staff", 3: "weapon_staff", 6: "weapon_staff", 10: "weapon_staff", 13: "weapon_staff",
    7: "weapon_bow", 9: "weapon_bow", 17: "weapon_bow",
    11: "weapon_spear", 12: "weapon_spear",
    15: "weapon_fist", 16: "weapon_fist",
}


def _generate_random_ai_names(count: int, rng) -> list[str]:
    """Generate `count` unique randomized AI player display names combining curated + procedural names."""
    picked: list[str] = []
    seen: set[str] = set()
    curated = list(_AI_RANDOM_DISPLAY_NAMES)
    rng.shuffle(curated)
    for nm in curated:
        if len(picked) >= count:
            break
        if rng.random() < 0.55 and nm not in seen:
            seen.add(nm)
            picked.append(nm)
    while len(picked) < count:
        p = rng.choice(_AI_NAME_PREFIXES)
        s = rng.choice(_AI_NAME_SUFFIXES)
        cand = f"{p}{s}"
        if cand in seen or rng.random() < 0.35:
            cand = f"{cand}{rng.randint(10, 99)}"
        if cand not in seen:
            seen.add(cand)
            picked.append(cand)
    return picked[:count]


def _get_ai_appearance_pools() -> dict:
    """Build cached validated Client461 pools (costumes per class, hats, faces, weapons per class)."""
    global _AI_APPEARANCE_POOLS_CACHE
    if _AI_APPEARANCE_POOLS_CACHE is not None:
        return _AI_APPEARANCE_POOLS_CACHE
    costumes_by_class: dict[int, list[str]] = {
        cid: [str(prof.get("skin") or "").strip()] for cid, prof in CLASS_PROFILES.items() if prof.get("skin")
    }
    hats: list[str] = []
    faces: list[str] = []
    weapons_by_cat: dict[str, list[str]] = {}
    seen_h: set[str] = set()
    seen_f: set[str] = set()
    seen_w: dict[str, set[str]] = {}

    loot_pool = _load_461_equipment_loot_pool()
    for bp, _, _ in loot_pool.get("hat") or ():
        if bp not in seen_h:
            seen_h.add(bp)
            hats.append(bp)
    for bp, _, _ in loot_pool.get("face") or ():
        if bp not in seen_f:
            seen_f.add(bp)
            faces.append(bp)
    for wcat in ("weapon_melee", "weapon_bow", "weapon_pistol", "weapon_staff", "weapon_spear", "weapon_fist"):
        wlist = weapons_by_cat.setdefault(wcat, [])
        wset = seen_w.setdefault(wcat, set())
        for bp, _, _ in loot_pool.get(wcat) or ():
            if bp not in wset:
                wset.add(bp)
                wlist.append(bp)

    for col in get_all_client461_collections():
        cat = collection_category_for_prefab(col)
        if cat == "costume":
            cl = col.lower()
            for cid, prefixes in _CLASS_COSTUME_PREFIXES.items():
                if any(cl.startswith(px) for px in prefixes):
                    if col not in costumes_by_class.setdefault(cid, []):
                        costumes_by_class[cid].append(col)
                    break
        elif cat == "style":
            if _is_hat_style(col) and col not in seen_h:
                seen_h.add(col)
                hats.append(col)
            elif _is_face_style(col) and col not in seen_f:
                seen_f.add(col)
                faces.append(col)

    for cid, prof in CLASS_PROFILES.items():
        wcat = _CLASS_WEAPON_POOL_KEY.get(cid, "weapon_melee")
        wbp = str(prof.get("weapon_bp") or "").strip()
        if wbp:
            wset = seen_w.setdefault(wcat, set())
            if wbp not in wset:
                wset.add(wbp)
                weapons_by_cat.setdefault(wcat, []).append(wbp)

    _AI_APPEARANCE_POOLS_CACHE = {
        "costumes_by_class": costumes_by_class,
        "hats": hats,
        "faces": faces,
        "weapons_by_cat": weapons_by_cat,
    }
    return _AI_APPEARANCE_POOLS_CACHE

_AI_PLAYER_DISPLAY_NAMES: dict[str, str] = {
    "biped_medium": "Hero_Knight",
    "spirit_tank": "Hero_Revenant",
    "solarion": "Hero_Solarion",
    "gun_slinger": "Hero_Gunner",
    "lunar_lancer": "Hero_Lancer",
    "fae_trickster": "Hero_Fae",
    "shadow_hunter": "Hero_Shadow",
    "bard": "Hero_Bard",
}

_CID23_AI_TEMPLATE = bytes.fromhex(
    "0c340000000000000000000000001c34000000000000000000000000340000e8c1440000003f50026c440000000000000000000000000000803f1e"
)


def build_cid23_transform(x: float, y: float, z: float, vx: float = 0.0, vy: float = 0.0, vz: float = 0.0, yaw: float = 0.0) -> bytes:
    """Build exact 59B CID=23 transform component matching Client461 remote player wire format."""
    buf = bytearray(_CID23_AI_TEMPLATE)
    struct.pack_into("<fff", buf, 2, float(x), float(y), float(z))
    struct.pack_into("<fff", buf, 16, float(vx), float(vy), float(vz))
    half = float(yaw) * 0.5
    struct.pack_into("<ffff", buf, 42, 0.0, math.sin(half), 0.0, math.cos(half))
    return bytes(buf)


def _patch_ai_cid0_name(c0: bytes, display_name: str) -> bytes:
    """Patch player display name (fid=2, wire=4) in second TWN struct of RemotePlayer CID=0."""
    if not display_name or not c0:
        return c0
    name_b = display_name.encode("ascii", "ignore")[:24]
    if not name_b:
        return c0
    pos = 0
    while pos < len(c0):
        if c0[pos] == 0x1E:
            pos += 1
            break
        _, w, p2 = _twn_read_tag(c0, pos)
        pos = _twn_skip_val(c0, p2, w)
    while pos < len(c0):
        if c0[pos] == 0x1E:
            break
        fid, w, p2 = _twn_read_tag(c0, pos)
        p3 = _twn_skip_val(c0, p2, w)
        if fid == 2 and w == 4:
            return c0[:p2] + pc.uleb_enc(len(name_b)) + name_b + c0[p3:]
        pos = p3
    return c0


_SKY_BRIDGE_MOUNT_TOKENS = ("raptor_birdgold", "raptor_paradise")
_FLYER_PET_KEYWORDS = (
    "qubesly", "octopus", "bird", "bat", "dragon", "fairy", "wisp", "ghost",
    "owl", "parrot", "bee", "butterfly", "drone", "eye", "skull", "star",
    "float", "fly", "cloud", "spirit", "phoenix",
)
_PET_APPEARANCE_CACHE: dict[str, dict | None] = {}
_BASE_PET_BLOB_TEMPLATE_CACHE: dict[int, pc.EntityBlob | None] = {}


def is_sky_bridge_mount(mount_prefab: str) -> bool:
    """Return True for Bird of Paradise / Ganda mounts that conjure temporary gold blocks beneath feet."""
    ml = str(mount_prefab or "").strip().lower()
    return any(tok in ml for tok in _SKY_BRIDGE_MOUNT_TOKENS)


def _patch_twn_top_string(buf: bytes, target_fid: int, new_val: str) -> bytes:
    """Rewrite a top-level wire=4 string field inside a TWN component buffer."""
    if not buf:
        return buf
    nb = str(new_val or "").encode("ascii", "ignore")
    pos = 0
    n = len(buf)
    out = bytearray()
    try:
        while pos < n:
            fid, fw, np = _twn_read_tag(buf, pos)
            if fw == 0x0F:
                out += buf[pos:]
                break
            ve = _twn_skip_val(buf, np, fw)
            if fid == target_fid and fw == 4:
                out += buf[pos:np] + pc.uleb_enc(len(nb)) + nb
            else:
                out += buf[pos:ve]
            pos = ve
        else:
            pass
        return bytes(out)
    except Exception:
        return buf


def _strip_twn_top_field(buf: bytes, drop_fid: int) -> bytes:
    if not buf:
        return buf
    pos = 0
    n = len(buf)
    out = bytearray()
    try:
        while pos < n:
            fid, fw, np = _twn_read_tag(buf, pos)
            if fw == 0x0F:
                out += buf[pos:]
                break
            ve = _twn_skip_val(buf, np, fw)
            if fid != drop_fid:
                out += buf[pos:ve]
            pos = ve
        return bytes(out)
    except Exception:
        return buf


def _load_client461_pet_appearance(pet_prefab: str) -> dict | None:
    """Extract verbatim 461 CID=40 mesh/skeleton block, .gsf, npc_prefab & flyer flag for any Client461 pet."""
    raw_pf = str(pet_prefab or "").strip().strip("/").lower()
    if not raw_pf:
        return None
    if not raw_pf.startswith("collections/"):
        raw_pf = f"collections/pet/{raw_pf}"
    if raw_pf in _PET_APPEARANCE_CACHE:
        return _PET_APPEARANCE_CACHE[raw_pf]

    npc_pf = raw_pf if raw_pf.endswith("_npc") else f"{raw_pf}_npc"
    item_bf = _load_client461_binfab(raw_pf)
    if item_bf:
        m_npc = re.search(rb"(collections/pet/[A-Za-z0-9_]+_npc)", item_bf)
        if m_npc:
            npc_pf = m_npc.group(1).decode("ascii", "ignore")

    npc_bf = _load_client461_binfab(npc_pf)
    if not npc_bf:
        npc_pf = "collections/pet/qubesly_friend_npc"
        npc_bf = _load_client461_binfab(npc_pf)
    if not npc_bf:
        _PET_APPEARANCE_CACHE[raw_pf] = None
        return None

    m_skel = re.search(rb"([A-Za-z0-9_/\.\-]+\.skeleton\.gr2)", npc_bf)
    if not m_skel:
        _PET_APPEARANCE_CACHE[raw_pf] = None
        return None
    skel_b = m_skel.group(1)
    needle = b"\x08" + pc.uleb_enc(len(skel_b)) + skel_b + b"\xce\x01\xae"
    c40_start = npc_bf.find(needle)
    if c40_start < 0:
        _PET_APPEARANCE_CACHE[raw_pf] = None
        return None

    # The binfab embeds CID=40 as field id 5 wire=0/len (<50> <uleb_len> <cid40_bytes...>) OR scan to matching 0x1E
    c40_bytes = b""
    if c40_start >= 2:
        for p_try in range(max(0, c40_start - 4), c40_start):
            if npc_bf[p_try] == 0x50:
                try:
                    blen, bpos = pc.uleb_dec(npc_bf, p_try + 1)
                    if bpos == c40_start and blen > len(needle) and bpos + blen <= len(npc_bf):
                        c40_bytes = npc_bf[bpos:bpos + blen]
                        break
                except Exception:
                    pass
    if not c40_bytes:
        # Walk top-level TWN fields starting at c40_start until closing 0x1E
        pos = c40_start
        n_bf = len(npc_bf)
        try:
            while pos < n_bf:
                _fid, fw, np_i = _twn_read_tag(npc_bf, pos)
                if fw == 0x0F:
                    pos = np_i
                    break
                pos = _twn_skip_val(npc_bf, np_i, fw)
            c40_bytes = npc_bf[c40_start:pos]
        except Exception:
            c40_bytes = b""

    if not c40_bytes:
        _PET_APPEARANCE_CACHE[raw_pf] = None
        return None

    m_gsf = re.search(rb"([A-Za-z0-9_/\.\-]+\.gsf)", npc_bf)
    gsf_s = m_gsf.group(1).decode("ascii", "ignore") if m_gsf else ""
    skel_s = skel_b.decode("ascii", "ignore").lower()
    is_flyer = any(k in skel_s or k in raw_pf for k in _FLYER_PET_KEYWORDS)
    res = {
        "prefab": raw_pf,
        "npc_prefab": npc_pf,
        "skeleton": skel_b.decode("ascii", "ignore"),
        "gsf": gsf_s,
        "c40_bytes": c40_bytes,
        "is_flyer": is_flyer,
    }
    _PET_APPEARANCE_CACHE[raw_pf] = res
    return res


def _get_base_pet_entity_blob(templates: TemplateStore) -> pc.EntityBlob | None:
    """Return clean 461 non-hostile NPC EntityBlob cloned from captured qacat_wanderer_01 (0x6c)."""
    tid = id(templates)
    if tid in _BASE_PET_BLOB_TEMPLATE_CACHE:
        return _BASE_PET_BLOB_TEMPLATE_CACHE[tid]
    hlw = getattr(templates, "hub_live_world", None) or {}
    raw_b = None
    for e in hlw.get("entities") or ():
        if e.get("eid") == 0x6C or "qacat_wanderer" in str(e.get("prefab") or ""):
            raw_b = _b64d(e["body_b64"])
            break
    if raw_b is None:
        _BASE_PET_BLOB_TEMPLATE_CACHE[tid] = None
        return None
    sp = pc.decode_entity_spawn(raw_b)
    eb = sp["entity_blob"]
    clean_comps = []
    for c in eb.components:
        if c.cid == 239:  # Strip hub tutorial personal objective
            continue
        if c.cid == 43:
            # Clear "hobbes wanderer" overhead label (fid=9)
            clean_comps.append(pc.Component(43, _patch_twn_top_string(c.data, 9, "")))
        elif c.cid == 106:
            # Keep noaggro (fid=2) while dropping Hub requirement_visibility gate (fid=0)
            clean_comps.append(pc.Component(106, _strip_twn_top_field(c.data, 0)))
        else:
            clean_comps.append(pc.Component(c.cid, bytes(c.data)))
    tpl_eb = pc.EntityBlob(eb.prefab_id, eb.eid, clean_comps, eb.has_header)
    _BASE_PET_BLOB_TEMPLATE_CACHE[tid] = tpl_eb
    return tpl_eb


def build_pet_spawn_msg(
    templates: TemplateStore,
    pet_eid: int,
    pet_prefab: str,
    x: float,
    y: float,
    z: float,
    yaw: float = 0.0,
) -> bytes | None:
    """Build 0x0C31A170 spawn payload for an equipped Client461 pet/ally."""
    app = _load_client461_pet_appearance(pet_prefab)
    base_eb = _get_base_pet_entity_blob(templates)
    if app is None or base_eb is None:
        return None
    comps: list[pc.Component] = []
    for c in base_eb.components:
        data = bytes(c.data)
        if c.cid == 0:
            data = _patch_twn_top_string(data, 0, app["npc_prefab"])
        elif c.cid == 40:
            data = app["c40_bytes"]
        elif c.cid == 41 and app.get("gsf"):
            data = _patch_twn_top_string(data, 0, app["gsf"])
        comps.append(pc.Component(c.cid, data))
    eb = pc.EntityBlob(base_eb.prefab_id, int(pet_eid), comps, base_eb.has_header)
    patch_cid23_pos_rot(eb, x, y, z, 0.0, 0.0, 0.0, yaw=yaw)
    cx = (int(math.floor(x)) // 16) * 16
    cy = (int(math.floor(y)) >> 4) << 4
    cz = (int(math.floor(z)) // 16) * 16
    return pc.encode_entity_spawn(int(pet_eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)


def _normalize_ai_player_blob_comps(eb: pc.EntityBlob) -> None:
    """Force spawned AI player EntityBlob into clean grounded IDLE state so walk/jump animations never loop."""
    for c in eb.components:
        if c.cid == 44:
            c.data = _AI_CLEAN_CID44_IDLE
        elif c.cid == 18:
            c.data = _AI_CLEAN_CID18_IDLE
        elif c.cid == 81:
            c.data = _AI_CLEAN_CID81_UNMOUNT
        elif c.cid == 137:
            c.data = b"\x1e"


def build_ai_player_spawn_msg(
    tpl: dict,
    eid: int,
    x: float,
    y: float,
    z: float,
    yaw: float = 0.0,
    display_name: str | None = None,
) -> bytes:
    """Build authentic 0x0E3E4612 CompressedRemotePlayer message from captured 461 template."""
    raw_eb = _b64d(tpl["eb_b64"])
    eb = pc.decode_entity_blob(raw_eb)
    eb.eid = int(eid)
    _normalize_ai_player_blob_comps(eb)
    patch_cid23_pos_rot(eb, x, y, z, 0.0, 0.0, 0.0, yaw=yaw)
    if display_name:
        for c in eb.components:
            if c.cid == 0:
                c.data = _patch_ai_cid0_name(c.data, display_name)
                break
    out_raw = pc.encode_entity_blob(eb)
    zblob = zlib.compress(out_raw, 1)
    return pc.encode_twn_fields([(0, 3, int(eid)), (1, 6, zblob)])


def synthesize_ai_player_spawn_msg(
    base_tpl: dict,
    eid: int,
    x: float,
    y: float,
    z: float,
    yaw: float = 0.0,
    display_name: str = "Hero_AI",
    class_id: int = 1,
    costume: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    weapon_bp: str | None = None,
    hide_weapons: bool = False,
    hide_hat: bool = False,
    mounted: bool = False,
    mount_prefab: str = "",
    wings_prefab: str = "",
    gliding: bool = False,
) -> bytes:
    """Synthesize a fully customized 0x0E3E4612 remote/AI player (class/costume/hat/face/weapon/mounts/wings)."""
    try:
        raw_eb = _b64d(base_tpl["eb_b64"])
        eb = pc.decode_entity_blob(raw_eb)
        eb.eid = int(eid)
        cid_int = max(0, min(17, int(class_id)))
        eff_hide_wpn = bool(hide_weapons) or (bool(mounted) and not bool(gliding))
        eff_helm = "" if hide_hat else helm_bp
        c40_wire, _, _ = _build_comp40_full_spawn_wire(
            cid_int,
            weapon_bp=weapon_bp,
            helm_bp=eff_helm,
            face_bp=face_bp,
            hide_weapons=eff_hide_wpn,
            hide_hat=bool(hide_hat),
            filter_461_missing=True,
            equipped_costume=costume,
        )
        c41_wire = build_comp41_class(cid_int, delta=False)
        base_110 = _get_base_461_comp110()
        c188_wire = empty_comp188()
        c81_wire = build_comp81_mounted(bool(mounted))
        if gliding and wings_prefab:
            c137_wire = build_comp137_mount(wings_prefab, active=True)
        elif mounted and mount_prefab:
            c137_wire = build_comp137_mount(mount_prefab, active=True)
        else:
            c137_wire = b"\x1e"
        _normalize_ai_player_blob_comps(eb)
        seen_cids: set[int] = set()
        for c in eb.components:
            seen_cids.add(c.cid)
            if c.cid == 0:
                c.data = _patch_ai_cid0_name(c.data, display_name)
            elif c.cid == 10:
                c.data = patch_lp_cid10_unlocked(c.data, cid_int)
            elif c.cid == 40 and c40_wire:
                c.data = c40_wire
            elif c.cid == 41:
                c.data = c41_wire
            elif c.cid == 81:
                c.data = c81_wire
            elif c.cid == 110:
                c.data = patch_comp110_intl_461(
                    base_110 or c.data,
                    cid_int,
                    helm_blueprint=eff_helm,
                    face_blueprint=face_bp,
                    hide_hat=bool(hide_hat),
                )
            elif c.cid == 137:
                c.data = c137_wire
            elif c.cid == 188:
                c.data = c188_wire
        if (mounted or gliding) and 81 not in seen_cids:
            eb.components.append(pc.Component(81, c81_wire))
        if (mounted or gliding) and (mount_prefab or wings_prefab) and 137 not in seen_cids:
            eb.components.append(pc.Component(137, c137_wire))
        patch_cid23_pos_rot(eb, x, y, z, 0.0, 0.0, 0.0, yaw=yaw)
        out_raw = pc.encode_entity_blob(eb)
        zblob = zlib.compress(out_raw, 1)
        return pc.encode_twn_fields([(0, 3, int(eid)), (1, 6, zblob)])
    except Exception:
        return build_ai_player_spawn_msg(
            base_tpl, eid, x, y, z, yaw=yaw, display_name=display_name
        )


def build_cn1044_remote_player_spawn_msg(
    base_tpl: dict,
    eid: int,
    x: float,
    y: float,
    z: float,
    yaw: float = 0.0,
    display_name: str = "Player",
    class_id: int = 0,
    costume: str | None = None,
    helm_bp: str = "",
    face_bp: str = "",
    weapon_bp: str | None = None,
    hide_weapons: bool = False,
    hide_hat: bool = False,
    mounted: bool = False,
    mount_prefab: str = "",
    wings_prefab: str = "",
    gliding: bool = False,
) -> bytes:
    """Synthesize a CN 1.0.1044-safe 0x0E3E4612 remote player spawn message with live appearance & mounts."""
    if comp40_is_intl():
        return synthesize_ai_player_spawn_msg(
            base_tpl,
            eid,
            x,
            y,
            z,
            yaw=yaw,
            display_name=display_name,
            class_id=class_id,
            costume=costume,
            helm_bp=helm_bp,
            face_bp=face_bp,
            weapon_bp=weapon_bp,
            hide_weapons=hide_weapons,
            hide_hat=hide_hat,
            mounted=mounted,
            mount_prefab=mount_prefab,
            wings_prefab=wings_prefab,
            gliding=gliding,
        )
    raw_eb = _b64d(base_tpl["eb_b64"])
    eb = pc.decode_entity_blob(raw_eb)
    eb.eid = int(eid)
    cid_int = max(0, min(_CN1044_MAX_CLASSES - 1, int(class_id)))
    eff_hide_wpn = bool(hide_weapons) or (bool(mounted) and not bool(gliding))
    c40_wire, _, _ = _build_comp40_full_spawn_wire(
        cid_int,
        weapon_bp=weapon_bp,
        helm_bp=helm_bp,
        face_bp=face_bp,
        hide_weapons=eff_hide_wpn,
        hide_hat=bool(hide_hat),
        filter_461_missing=False,
        equipped_costume=costume,
    )
    c41_wire = build_comp41_class(cid_int, delta=False)
    eff_helm_110 = "" if hide_hat else (
        helm_bp if (helm_bp and is_cn1044_valid_prefab(helm_bp))
        else resolve_cn1044_costume_helm(cid_int, costume)
    )
    eff_face_110 = face_bp if (face_bp and is_cn1044_valid_prefab(face_bp)) else ""
    c110_wire = build_comp110_class(
        cid_int,
        helm_blueprint=eff_helm_110,
        face_blueprint=eff_face_110,
        hide_hat=bool(hide_hat),
        equipped_costume=costume,
    )
    c188_wire = build_comp188_class(cid_int, equipped_costume=costume)
    _normalize_ai_player_blob_comps(eb)
    for c in eb.components:
        if c.cid == 0:
            c.data = _patch_ai_cid0_name(c.data, display_name)
        elif c.cid == 10:
            c.data = build_comp10_active_class(cid_int)
        elif c.cid == 40 and c40_wire:
            c.data = c40_wire
        elif c.cid == 41:
            c.data = c41_wire
        elif c.cid == 81:
            c.data = build_comp81_mounted(bool(mounted))
        elif c.cid == 110:
            c.data = c110_wire
        elif c.cid == 137:
            if gliding and wings_prefab:
                c.data = build_comp137_mount(wings_prefab, active=True)
            elif mounted and mount_prefab:
                c.data = build_comp137_mount(mount_prefab, active=True)
            else:
                c.data = b"\x1e"
        elif c.cid == 188:
            c.data = c188_wire
    patch_cid23_pos_rot(eb, x, y, z, 0.0, 0.0, 0.0, yaw=yaw)
    out_raw = pc.encode_entity_blob(eb)
    zblob = zlib.compress(out_raw, 1)
    return pc.encode_twn_fields([(0, 3, int(eid)), (1, 6, zblob)])


_ALL_COLLECTIONS_CACHE: dict[bool, list[str]] = {}
_ALL_COLLECTIONS_SET_CACHE: dict[bool, set[str]] = {}
_ALL_TEST_BAG_ITEMS_CACHE: dict[bool, dict[str, int]] = {}


def _get_all_cols_set() -> set[str]:
    intl = comp40_is_intl()
    hit = _ALL_COLLECTIONS_SET_CACHE.get(intl)
    if hit is None:
        hit = set(get_all_client461_collections() if intl else get_all_cn1044_collections())
        _ALL_COLLECTIONS_SET_CACHE[intl] = hit
    return hit


def _scan_collections_and_styles(client_dir: str, valid_bps: set[str], *, intl: bool) -> list[str]:
    """Scan playable `prefabs/collections/*`, `prefabs/skins`, and equipment styles from a Trove client root."""
    out: list[str] = []
    seen: set[str] = set()
    bad_toks = (
        "_npc", "_projectile", "_explosion", "_effect", "_bullet",
        "_spawner", "_trigger", "effect_", "_decoy", "_minion", "test_", "debug_",
    )
    if os.path.isdir(client_dir):
        col_dir = os.path.join(client_dir, "prefabs", "collections")
        cats = ("mount", "wings", "pet", "costume", "magrider", "flask", "tome", "boat", "sail", "fishing", "badge", "aura")
        for cat in cats:
            ip = os.path.join(col_dir, cat, "index.tfi")
            if not os.path.isfile(ip):
                continue
            try:
                data = open(ip, "rb").read()
                p = 0
                while p < len(data):
                    nl, p = pc.uleb_dec(data, p)
                    nm = data[p:p + nl].decode("ascii", "ignore")
                    p += nl
                    for _ in range(4):
                        _, p = pc.uleb_dec(data, p)
                    low = nm.lower()
                    if low.endswith(".binfab") and (
                        (cat == "flask" and low.startswith("effect_"))
                        or not any(bt in low for bt in bad_toks)
                    ):
                        pref = f"collections/{cat}/{low[:-7]}"
                        if cat == "mount" and "cannon" in low:
                            bf_chk = _load_client461_binfab(pref) if intl else _load_cn1044_binfab(pref)
                            has_mnt_comp = False
                            if bf_chk and len(bf_chk) > 4:
                                try:
                                    _, bp = pc.uleb_dec(bf_chk, 1)
                                    blen, bp = pc.uleb_dec(bf_chk, bp)
                                    b_inner = bf_chk[bp:bp + blen]
                                    bq = 0
                                    while bq < len(b_inner):
                                        bz, bq = pc.uleb_dec(b_inner, bq)
                                        bl, bq = pc.uleb_dec(b_inner, bq)
                                        bq += bl
                                        if ((bz >> 1) ^ -(bz & 1)) == 80:
                                            has_mnt_comp = True
                                            break
                                except Exception:
                                    has_mnt_comp = False
                            if not has_mnt_comp:
                                continue
                        if pref not in seen:
                            seen.add(pref)
                            out.append(pref)
            except Exception:
                pass
        skins_ip = os.path.join(client_dir, "prefabs", "skins", "index.tfi")
        if os.path.isfile(skins_ip):
            try:
                data = open(skins_ip, "rb").read()
                p = 0
                while p < len(data):
                    nl, p = pc.uleb_dec(data, p)
                    nm = data[p:p + nl].decode("ascii", "ignore")
                    p += nl
                    for _ in range(4):
                        _, p = pc.uleb_dec(data, p)
                    low = nm.lower()
                    if low.endswith(".binfab") and not any(bt in low for bt in bad_toks):
                        bare = low[:-7]
                        if collection_category_for_prefab(bare) == "costume" and bare not in seen:
                            seen.add(bare)
                            out.append(bare)
            except Exception:
                pass
        try:
            if intl:
                for pool_items in _load_461_equipment_loot_pool().values():
                    for bp, _, _ in pool_items[:16]:
                        b_str = str(bp).strip()
                        if b_str and b_str not in seen:
                            seen.add(b_str)
                            out.append(b_str)
            per_style_cat: dict[str, int] = {}
            extra_styles = 0
            style_limit = 96
            per_cat_limit = 12
            for b in sorted(valid_bps):
                if intl and extra_styles >= style_limit:
                    break
                if "/" not in b and b.startswith("equipment_") and b.endswith(".blueprint") and "_ui" not in b:
                    if b in seen:
                        continue
                    if b.startswith("equipment_hat_"):
                        s_cat = "hat"
                    elif b.startswith("equipment_face_"):
                        s_cat = "face"
                    elif b.startswith("equipment_weapon_"):
                        parts = b.split("_", 4)
                        s_cat = "_".join(parts[:3]) if len(parts) >= 3 else "weapon"
                    else:
                        s_cat = "other"
                    if (not intl) or per_style_cat.get(s_cat, 0) < per_cat_limit:
                        per_style_cat[s_cat] = per_style_cat.get(s_cat, 0) + 1
                        seen.add(b)
                        out.append(b)
                        extra_styles += 1
        except Exception:
            pass
    return out


def get_all_client461_collections() -> list[str]:
    """Return playable Client461 collections + curated equippable styles for fast LocalPlayer load."""
    hit = _ALL_COLLECTIONS_CACHE.get(True)
    if hit is not None:
        return hit
    _, bps = load_intl461_valid_assets()
    out = _scan_collections_and_styles(_CLIENT461_DIR, bps, intl=True)
    _ALL_COLLECTIONS_CACHE[True] = out
    _ALL_COLLECTIONS_SET_CACHE[True] = set(out)
    return out


def get_all_cn1044_collections() -> list[str]:
    """Return all playable CN 1.0.1044 collections, class costumes, and curated equippable styles."""
    hit = _ALL_COLLECTIONS_CACHE.get(False)
    if hit is not None:
        return hit
    _, bps, _ = load_cn1044_valid_assets()
    out = _scan_collections_and_styles(_CN_CLIENT_DIR, bps, intl=False)
    _ALL_COLLECTIONS_CACHE[False] = out
    _ALL_COLLECTIONS_SET_CACHE[False] = set(out)
    return out


def get_all_test_bag_items() -> dict[str, int]:
    """Return validated active-client crafting mats + bombs/chests with rich testing quantities."""
    intl = comp40_is_intl()
    hit = _ALL_TEST_BAG_ITEMS_CACHE.get(intl)
    if hit is not None:
        return dict(hit)
    cands = (
        ("item/crafting/flux", 9999),
        ("item/crafting/chaoscore", 9999),
        ("item/crafting/dragoncoin", 9999),
        ("item/crafting/ore_common", 9999),
        ("item/crafting/ore_uncommon", 9999),
        ("item/crafting/ore_rare", 9999),
        ("item/crafting/ore_fire", 9999),
        ("item/crafting/ore_ice", 9999),
        ("item/crafting/radiantshard", 9999),
        ("item/crafting/robotparts", 9999),
        ("item/crafting/goldensoul", 9999),
        ("item/crafting/crystalline_core", 9999),
        ("item/crafting/builderite", 9999),
        ("item/crafting/warpseed", 9999),
        ("item/crafting/bulb_sun", 9999),
        ("item/crafting/faeriedust", 9999),
        ("item/crafting/enchwood", 9999),
        ("item/crafting/cupcake", 9999),
        ("item/crafting/bones", 9999),
        ("item/crafting/dragonflame", 9999),
        ("item/crafting/shadowshard", 9999),
        ("item/crafting/shadowsoul", 9999),
        ("item/crafting/titansoul", 9999),
        ("item/crafting/ancientgears", 9999),
        ("item/crafting/plasmium", 9999),
        ("item/crafting/sunsap", 9999),
        ("item/crafting/bamboo", 9999),
        ("item/crafting/geminite", 9999),
        ("item/crafting/sparkzite", 9999),
        ("item/crafting/prism", 9999),
        ("item/bomb", 9999),
        ("item/fishing/lure", 999),
        ("item/fishing/pole_basic", 1),
        ("item/lootbox/chaoschest_notrade", 99),
        ("item/lootbox/chaoschest_gold_notrade", 50),
        ("item/lootbox/adventure_lunchbox", 50),
        ("item/lootbox/dailychest", 50),
        ("item/lootbox/delve_cache", 50),
    )
    active_dir = _CLIENT461_DIR if intl else _CN_CLIENT_DIR
    out: dict[str, int] = {}
    for pf, qty in cands:
        if (not os.path.isdir(active_dir)) or (_load_active_binfab(pf) is not None):
            out[pf] = qty
    _ALL_TEST_BAG_ITEMS_CACHE[intl] = out
    return dict(out)


CN1044_HUB_PORTAL_SPECS: tuple[tuple[float, float, str, int], ...] = (
    (57.5, 57.5, "placeable/portal/adventure_world_basic_interactive", 37020),
    (61.5, 55.5, "placeable/portal/adventure2_highlands_rank10_interactive", 37021),
    (65.5, 54.5, "placeable/portal/adventure2_magic_rank10_interactive", 37025),
    (69.5, 54.5, "placeable/portal/adventure2_flood_rank10_interactive", 37002),
    (73.5, 55.5, "placeable/portal/adventure2_floodlava_rank10_interactive", 37022),
    (76.5, 58.5, "placeable/portal/adventure2_shadow_rank11_interactive", 37011),
    (76.5, 69.5, "placeable/portal/sky_interactive", 37028),
    (73.5, 72.5, "placeable/portal/dino_interactive", 37031),
    (69.5, 73.5, "placeable/portal/clubhq_active_interactive", 37014),
    (65.5, 73.5, "placeable/portal/shadowtower_lobby_interactive", 37011),
    (61.5, 72.5, "placeable/portal/linked_green_interactive", 37023),
    (57.5, 70.5, "placeable/portal/linked_blue_interactive", 37024),
    (56.5, 66.5, "placeable/portal/linked_red_interactive", 37026),
    (56.5, 61.5, "placeable/portal/linked_yellow_interactive", 37027),
    (59.5, 75.5, "placeable/portal/adventure2_highlands_rank8_interactive", 37030),
    (71.5, 75.5, "placeable/portal/adventure2_flood_rank6_interactive", 37029),
)


_PORTAL_CID333_BASE_PREFIX = bytes.fromhex("1e0000100628")
_PORTAL_CID21_3X3 = bytes.fromhex("0c3400004040000040400000803f1e")
_PORTAL_CID21_1X1 = bytes.fromhex("0c340000803f0000803f0000803f1e")


def _extract_portal_pkfx_name(comps: list[pc.Component]) -> str:
    for c in comps:
        if c.cid == 22:
            m = re.search(rb"([A-Za-z0-9_]+\.pkfx)", c.data)
            if m:
                return m.group(1).decode("ascii", "ignore")
    return "item_adventurePortal_portal_11.pkfx"


def _build_cn1044_portal_cid333(pkfx_name: str) -> bytes:
    bf = _load_cn1044_binfab("placeable/portal/linked_yellow_interactive")
    prefix = _PORTAL_CID333_BASE_PREFIX
    if bf:
        try:
            zz_pf, pos = pc.uleb_dec(bf, 0)
            _, pos = pc.uleb_dec(bf, pos)
            ilen, pos = pc.uleb_dec(bf, pos)
            end = min(len(bf), pos + ilen) if ilen > 0 else len(bf)
            for c in pc.decode_comp_list(bf, pos, end):
                if c.cid == 333 and len(c.data) >= 6:
                    prefix = c.data[:6]
                    break
        except Exception:
            pass
    pb = str(pkfx_name or "item_adventurePortal_portal_11.pkfx").encode("ascii", "ignore")
    return prefix + pc.uleb_enc(len(pb)) + pb + b"\x1e"


def build_cn1044_portal_spawn_msg(
    portal_eid: int,
    prefab_path: str,
    x: float,
    y: float,
    z: float,
    yaw: float = 0.0,
) -> bytes | None:
    """Build CN 1.0.1044 native `0x0C31A170` portal spawn packet directly from `Client1044` `.binfab`."""
    bf = _load_cn1044_binfab(prefab_path)
    if not bf or len(bf) <= 4:
        return None
    try:
        zz_pf, pos = pc.uleb_dec(bf, 0)
        prefab_id = pc.zz_dec(zz_pf)
        _, pos = pc.uleb_dec(bf, pos)
        ilen, pos = pc.uleb_dec(bf, pos)
        end = min(len(bf), pos + ilen) if ilen > 0 else len(bf)
        comps = pc.decode_comp_list(bf, pos, end)
    except Exception:
        return None
    pkfx_name = _extract_portal_pkfx_name(comps)
    has_c0 = False
    has_c23 = False
    filtered_comps: list[pc.Component] = []
    for c in comps:
        # Strip CID=239 (ZoneRankPowerRank / Permission / ClubMetaLevel) so no portal is client-gated
        if c.cid == 239:
            continue
        if c.cid == 0:
            c.data = _patch_entity_cid0_prefab(c.data, prefab_path)
            has_c0 = True
        elif c.cid == 21 and c.data == _PORTAL_CID21_1X1:
            # Widen 1x1x1 interact bounds (e.g. shadowtower_lobby) to 3x3x1 matching other portals
            c.data = _PORTAL_CID21_3X3
        elif c.cid == 23:
            has_c23 = True
        elif c.cid == 154:
            # Replace Shadow Tower lobby queue CID=154 (`b0 03 02 1e`) or empty-world CID=154 (`clubhq`)
            # with direct-interact CID=333 (like linked_* portals) so E always sends BeginOrQueueInteraction
            is_st_lobby = "shadowtower_lobby" in str(prefab_path).lower() or c.data.endswith(b"\xb0\x03\x02\x1e")
            is_empty_dest = c.data.startswith(b"\x1e\x00\x1e\x10\x00")
            if is_st_lobby or is_empty_dest:
                filtered_comps.append(pc.Component(333, _build_cn1044_portal_cid333(pkfx_name)))
                continue
        filtered_comps.append(c)
    comps = filtered_comps
    if not has_c0:
        comps.insert(0, pc.Component(0, _patch_entity_cid0_prefab(b"", prefab_path)))
    if not has_c23:
        c23 = (
            b"\x0c\x34" + struct.pack("<fff", float(x), float(y), float(z))
            + b"\x1c\x34" + (b"\x00" * 12)
            + b"\x34\x00\x00\x20\xc1\x44\x00\x00\x80\x3f\x50\x02\x6c\x44"
            + struct.pack("<ffff", 0.0, 0.0, 0.0, 1.0)
            + b"\x1e"
        )
        comps.insert(1, pc.Component(23, c23))
    eb = pc.EntityBlob(prefab_id=int(prefab_id), eid=int(portal_eid), components=comps, has_header=True)
    patch_cid23_pos_rot(eb, float(x), float(y), float(z), 0.0, 0.0, 0.0, yaw=yaw)
    cx = (int(math.floor(x)) >> 4) << 4
    cy = (int(math.floor(y)) // 16) * 16
    cz = (int(math.floor(z)) >> 4) << 4
    return pc.encode_entity_spawn(int(portal_eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)


def build_dungeon_exit_portal_spawn_msg(
    portal_eid: int,
    x: float,
    y: float,
    z: float,
    dest_x: float,
    dest_y: float,
    dest_z: float,
    yaw: float = 0.0,
) -> bytes | None:
    """Build native `lair_portal_01` dungeon exit portal (`0x0C31A170`) with patched `CID=85` destination."""
    bf = _load_active_binfab("lair_portal_01")
    if not bf or len(bf) <= 4:
        return None
    try:
        zz_pf, pos = pc.uleb_dec(bf, 0)
        prefab_id = pc.zz_dec(zz_pf)
        _, pos = pc.uleb_dec(bf, pos)
        ilen, pos = pc.uleb_dec(bf, pos)
        end = min(len(bf), pos + ilen) if ilen > 0 else len(bf)
        comps = pc.decode_comp_list(bf, pos, end)
    except Exception:
        return None
    c21_wide = b"\x0c\x34" + struct.pack("<fff", 2.0, 2.5, 2.0) + b"\x1e"
    c85_dest = (
        b"\x1e\x0c\x34"
        + struct.pack("<fff", float(dest_x), float(dest_y), float(dest_z))
        + b"\x14\x00\x00\x00\x00\x26"
        + (b"\x00" * 8)
        + b"\x38\x00\x1e"
    )
    has_c0 = False
    has_c23 = False
    has_c85 = False
    for c in comps:
        if c.cid == 0:
            c.data = _patch_entity_cid0_prefab(c.data, "lair_portal_01")
            has_c0 = True
        elif c.cid == 21:
            c.data = c21_wide
        elif c.cid == 23:
            has_c23 = True
        elif c.cid == 85:
            c.data = c85_dest
            has_c85 = True
    if not has_c0:
        comps.insert(0, pc.Component(0, _patch_entity_cid0_prefab(b"", "lair_portal_01")))
    if not has_c23:
        c23 = (
            b"\x0c\x34" + struct.pack("<fff", float(x), float(y), float(z))
            + b"\x1c\x34" + (b"\x00" * 12)
            + b"\x34\x00\x00\x20\xc1\x44\x00\x00\x80\x3f\x50\x02\x6c\x44"
            + struct.pack("<ffff", 0.0, 0.0, 0.0, 1.0)
            + b"\x1e"
        )
        comps.insert(1, pc.Component(23, c23))
    if not has_c85:
        comps.append(pc.Component(85, c85_dest))
    eb = pc.EntityBlob(prefab_id=int(prefab_id), eid=int(portal_eid), components=comps, has_header=True)
    patch_cid23_pos_rot(eb, float(x), float(y), float(z), 0.0, 0.0, 0.0, yaw=yaw)
    cx = (int(math.floor(x)) >> 4) << 4
    cy = (int(math.floor(y)) // 16) * 16
    cz = (int(math.floor(z)) >> 4) << 4
    return pc.encode_entity_spawn(int(portal_eid), eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)


class WorldStateManager:
    """Authoritative dynamic world state (saves, player RPG state, AOI entity lifecycle, live patrol/combat AI)."""

    def __init__(
        self,
        templates: TemplateStore,
        world_key: str = "adv_live",
        player_name: str = "default_cn",
        saves_dir: str = SAVES_DIR,
    ):
        self.templates = templates
        self.world_key = world_key
        self.player_name = re.sub(r"[^A-Za-z0-9_\-]", "_", player_name or "default_cn")
        self.saves_dir = saves_dir
        os.makedirs(self.saves_dir, exist_ok=True)
        self._next_eid = 0x00200001
        self.start_wall = time.time()
        self.base_world_time = 870.0
        self.day_len = float(templates.entry_cfg.get("day_len", 480.0))
        self.world_id = int(templates.entry_cfg.get("world_id", -56014))
        self.active_entities: dict[int, LiveEntity] = {}
        self.spawned_cells: set[tuple] = set()
        self.outpost_ready = False
        self.loot_drops: dict[int, dict] = {}
        self.kills = 0
        self.flux = 300
        self.glim = 150
        self.cubits = 2000
        self.credits = 1000
        self.level = 1
        self.xp = 0
        self.xp_next = xp_needed_for_level(1)
        self.class_levels: dict[str, int] = {str(i): 1 for i in range(18)}
        self.class_xp: dict[str, int] = {str(i): 0 for i in range(18)}
        self.equipped_gear: dict[str, dict] = default_starter_gear()
        self.active_class = "gunslinger"
        self.active_class_id = 1
        self.player_stats: dict = calc_player_stats(1, 1, self.equipped_gear)
        self.max_hp = int(self.player_stats["max_hp"])
        self.hp = self.max_hp
        self.attack_power = int(self.player_stats["attack_power"])
        self.power_rank = int(self.player_stats["power_rank"])
        self.crit_hit = float(self.player_stats["crit_hit"])
        self.crit_dmg = float(self.player_stats["crit_dmg"])
        self.max_energy = 100
        self.energy = 100
        self.max_flask_charges = int(self.player_stats["max_flasks"])
        self.flask_charges = self.max_flask_charges
        self._progression_v2: bool = is_authentic_progression()
        self.mounted = False
        self.mount_slot: int | None = None
        self.mount_prefab = ""
        self.gliding = False
        self.wings_prefab = ""
        self.fuel = 25.0
        self.max_fuel = 25.0
        self.mode = 0
        self.hidden_slots: dict[str, bool] = {}
        self.equipped_slots: dict[str, int] = {}
        self.unlocked_products: list[str] = [prof["entitlement"] for prof in CLASS_PROFILES.values() if prof.get("entitlement")]
        self.inventory_items: dict[str, int] = {}
        self.inventory_equipment: list[dict] = []
        self.unlocked_collections: list[str] = []
        self.equipped_collections: dict[str, dict[str, str]] = {}
        self.completed_quests: list[str] = []
        self.blocks_mined = 0
        self.blocks_placed = 0
        self.last_player_hit_t = 0.0
        self.last_gem_nova_t = 0.0
        self.last_gem_expl_t = 0.0
        self._ai_player_state: dict[int, dict] = {}
        self._kill_reports: dict[int, dict] = {}
        self.ai_players_ready = False
        self._cpg_tiles: dict[tuple[int, int], bytearray] = {}
        self.transient_vfx: dict[int, tuple[float, float, float, float]] = {}
        self._last_trap_hit_t: float = 0.0
        self._collected_loot_eids: set[int] = set()
        self.claimed_cornerstone: dict | None = None
        self.cornerstone_blueprint_voxels: list[list[int]] = []
        self._cornerstone_fixture_eids: list[tuple[int, float, float, float]] = []
        self.active_build_block_id: int = 207
        self._pending_bombs: list[dict] = []
        self._pending_grapples: list[dict] = []
        self._delayed_vfx: list[dict] = []
        self.fishing_state: dict | None = None
        self.is_dead: bool = False
        self.respawn_at: float = 0.0
        self.respawn_invuln_until: float = 0.0
        self.death_pos: tuple[float, float, float] | None = None
        self.recall_active: bool = False
        self.recall_start_at: float = 0.0
        self.recall_end_at: float = 0.0
        self.recall_origin: tuple[float, float, float] = (0.0, 0.0, 0.0)
        self.cleared_dungeons: set[str] = set()
        self.cleared_dungeons_ever: set[str] = set()
        self.dungeon_miniboss_kills: dict[str, set[int]] = {}
        self.style_unlocks: list[str] = []
        self.mastery_points: int = 0
        self.mastery_rank: int = 1
        self._recipe_dungeon_ids: set[str] = set()
        self.learned_recipes: list[str] = []
        self._rally_cursor: int = 0
        self._mount_temp_blocks: dict[tuple[int, int, int], float] = {}
        self.active_pet: LiveEntity | None = None
        self._pet_last_think_t: float = 0.0
        self._pet_was_moving: bool = False
        self.world_difficulty: dict = get_world_difficulty_profile(0, world_key)
        self._synced_bag_slots: dict[int, dict[int, tuple[str, int, int]]] = {144: {}, 203: {}}
        self._bag_key_to_slot: dict[int, dict[str, int]] = {144: {}, 203: {}}
        self._next_bag_uid: int = 0x380000
        self._bag_initialized: bool = False
        _auth_prog = is_authentic_progression()
        _unl_slots = os.environ.get("TROVE_UNLOCK_ALL", "1") == "1" and self.player_name != "selftest_cn"
        self.bag_slots_203: int = 150 if _unl_slots else 100
        self.bag_slots_201: int = 150 if _unl_slots else 100
        self.marketplace_slots: int = 36 if _unl_slots else 1
        self.unlocked_chest_tabs: list[int] = [1, 2, 3, 4, 6] if _unl_slots else [1]
        self.unlocked_cs_slots: int = 4 if _unl_slots else 1
        if _unl_slots:
            for slot_ent in (
                "TROVE_PERSONAL_INVENTORY_2",
                "TROVE_PERSONAL_INVENTORY_3",
                "TROVE_PERSONAL_INVENTORY_4",
                "TROVE_PERSONAL_INVENTORY_6",
            ):
                if slot_ent not in self.unlocked_products:
                    self.unlocked_products.append(slot_ent)
        if (not _auth_prog) and _unl_slots:
            self.level = 30
            self.class_levels = {str(i): 30 for i in range(18)}
            self.cubits = 9999999
            self.credits = 9999999
            self.flux = 9999999
            self.glim = 9999999
            self.max_flask_charges = 20
            self.flask_charges = 20
            self.recalc_stats()
            self.hp = self.max_hp
            self.inventory_items.update(get_all_test_bag_items())
        elif _auth_prog and self.player_name != "selftest_cn":
            self.inventory_items.setdefault("item/bomb", 10)
            self.inventory_items.setdefault("item/crafting/warpseed", 8)
            self.recalc_stats()
            self.hp = self.max_hp
            self.flask_charges = self.max_flask_charges

    def _get_lp_comp_bytes(self, cid: int) -> bytes:
        target = int(cid)
        if comp40_is_intl() and self.templates.pure_lp_131:
            for c in (self.templates.pure_lp_131.get("comps") or ()):
                if int(c["cid"]) == target:
                    return _b64d(c["data_b64"])
        for c in (self.templates.local_player.get("entity_blob", {}).get("components") or ()):
            if int(c.get("cid", -1)) == target:
                return _b64d(c["data_b64"])
        return load_base_lp_components().get(target, b"")

    def build_bag_expansion_comp_bytes(self, cid: int) -> bytes:
        """Build a sparse CID=201/203 bag resize delta expanding client slots up to current cap."""
        target = int(cid)
        new_cnt = max(75, int(self.bag_slots_201 if target == 201 else self.bag_slots_203))
        old_cnt = max(75, new_cnt - 5)
        body = bytearray(b"\x3e\xae" + pc.uleb_enc(new_cnt))
        for s in range(old_cnt, new_cnt):
            body.extend(pc.uleb_enc((s << 4) | 4))
            body.extend(b"\x5e\x01\x00\x10\x00\x1e")
        body.extend(b"\x08\x1e")
        return bytes(body)

    def build_marketplace_slots_comp328(self) -> bytes:
        raw = self._get_lp_comp_bytes(328)
        return unlock_marketplace_comp328(raw, int(self.marketplace_slots))

    def build_personal_chest_comp(self, cid: int) -> bytes:
        target = int(cid)
        raw = self._get_lp_comp_bytes(target)
        tab_num = target - 120
        if tab_num in self.unlocked_chest_tabs or os.environ.get("TROVE_UNLOCK_ALL", "1") == "1":
            return unlock_personal_chest_comp(raw)
        return raw

    def build_cornerstone_slots_comp75(self) -> bytes:
        raw = self._get_lp_comp_bytes(75)
        return unlock_cornerstone_slots_comp75(raw, int(self.unlocked_cs_slots))

    def build_session_bag_deltas(self) -> list[tuple[int, bytes]]:
        """Build stateful CID=144/203 bag deltas emitting `5e` sub-entities ONCE per slot, then `<slot> 10 <zz_qty> 1e` ONLY."""
        if not self._bag_initialized:
            for cid_init in (144, 203):
                _, b_map, _ = _get_bag_base_slots(
                    cid_init, target_cnt=(int(self.bag_slots_203) if cid_init == 203 else 0)
                )
                for pf_b, (sl_b, qty_b) in b_map.items():
                    self._synced_bag_slots[cid_init][sl_b] = (pf_b, 0, int(qty_b))
                    self._bag_key_to_slot[cid_init][pf_b] = sl_b
            self._bag_initialized = True

        by_cid: dict[int, list[tuple[str, int]]] = {144: [], 203: []}
        for prefab, qty in sorted((self.inventory_items or {}).items()):
            q = int(qty)
            p = str(prefab).strip()
            if not p or q <= 0:
                continue
            by_cid[144 if p.startswith("item/crafting/") else 203].append((p, q))

        out: list[tuple[int, bytes]] = []
        for cid in (144, 203):
            cnt, base_map, free_slots = _get_bag_base_slots(
                cid, target_cnt=(int(self.bag_slots_203) if cid == 203 else 0)
            )
            if cnt <= 0:
                continue
            free_set = set(free_slots)
            desired_slots: dict[int, tuple[str, int, dict | None]] = {}
            used_slots: set[int] = set()
            pending_new: list[tuple[str, int, dict | None]] = []

            for pf_b, (sl_b, qty_b) in base_map.items():
                desired_slots[sl_b] = (pf_b, int(qty_b), None)
                used_slots.add(sl_b)

            for prefab, add_qty in by_cid[cid]:
                if prefab in base_map:
                    sl_b, base_qty = base_map[prefab]
                    desired_slots[sl_b] = (prefab, int(base_qty) + add_qty, None)
                    used_slots.add(sl_b)
                elif prefab in self._bag_key_to_slot[cid]:
                    sl_prev = self._bag_key_to_slot[cid][prefab]
                    if sl_prev not in used_slots:
                        desired_slots[sl_prev] = (prefab, add_qty, None)
                        used_slots.add(sl_prev)
                    else:
                        pending_new.append((prefab, add_qty, None))
                else:
                    pending_new.append((prefab, add_qty, None))

            if cid == 203:
                for eq in self.inventory_equipment or ():
                    bp = str(eq.get("blueprint", "equipment_hat_chicken_001.blueprint"))
                    if not eq.get("uid"):
                        u_eq = self._next_bag_uid
                        self._next_bag_uid += 1
                        eq["uid"] = u_eq
                    eq_key = f"eq:{int(eq['uid'])}:{bp}"
                    if eq_key in self._bag_key_to_slot[cid]:
                        sl_prev = self._bag_key_to_slot[cid][eq_key]
                        if sl_prev not in used_slots:
                            desired_slots[sl_prev] = (eq_key, 1, eq)
                            used_slots.add(sl_prev)
                            continue
                    pending_new.append((eq_key, 1, eq))

            # Assign free slots to new items (preferring truly empty free slots first, then reclaimable ones)
            empty_free = [s for s in free_slots if s not in used_slots and s not in self._synced_bag_slots[cid]]
            stale_free = [s for s in free_slots if s not in used_slots and s in self._synced_bag_slots[cid]]
            alloc_order = empty_free + stale_free
            for p_item, p_qty, p_eq in pending_new:
                if not alloc_order:
                    break
                sl = alloc_order.pop(0)
                used_slots.add(sl)
                desired_slots[sl] = (p_item, p_qty, p_eq)

            prev_map = self._synced_bag_slots[cid]
            body = bytearray(b"\x3e\xae" + pc.uleb_enc(cnt))
            wrote = False
            all_slots = sorted(set(prev_map.keys()) | set(desired_slots.keys()))
            for slot in all_slots:
                prev = prev_map.get(slot)
                want = desired_slots.get(slot)
                tag_b = pc.uleb_enc((slot << 4) | 4)
                if want is None:
                    if slot in free_set and prev is not None:
                        body += tag_b + b"\x5e\x01\x00\x10\x00\x1e"
                        wrote = True
                        prev_key, _, _ = prev
                        prev_map.pop(slot, None)
                        if self._bag_key_to_slot[cid].get(prev_key) == slot:
                            self._bag_key_to_slot[cid].pop(prev_key, None)
                    continue
                want_key, want_qty, eq_dict = want
                if prev is not None and prev[0] == want_key:
                    prev_key, prev_uid, prev_qty = prev
                    if prev_qty == want_qty:
                        continue
                    body += tag_b + b"\x10" + pc.uleb_enc(pc.zz_enc(int(want_qty))) + b"\x1e"
                    prev_map[slot] = (want_key, prev_uid, int(want_qty))
                    wrote = True
                else:
                    if prev is not None and self._bag_key_to_slot[cid].get(prev[0]) == slot:
                        self._bag_key_to_slot[cid].pop(prev[0], None)
                    uid_int = self._next_bag_uid
                    self._next_bag_uid += 1
                    if eq_dict is not None:
                        blob = build_equipment_item_blob(
                            str(eq_dict.get("slot_kind", "weapon")),
                            str(eq_dict.get("blueprint", "equipment_hat_chicken_001.blueprint")),
                            str(eq_dict.get("loc_name", "$prefabs_loot_Hat_8_14_name")),
                            str(eq_dict.get("loc_desc", "$prefabs_loot_Hat_8_14_desc")),
                            str(eq_dict.get("gear_tag", "Gear Hat")),
                            uid_int=uid_int,
                        )
                    else:
                        bf = _load_active_binfab(want_key)
                        if bf is not None:
                            blob = binfab_to_slot_blob(bf, want_key, uid_int)
                        else:
                            pb = want_key.encode("ascii", "ignore")
                            c0 = b"\x08" + pc.uleb_enc(len(pb)) + pb + b"\x20\x04\x1e"
                            inner = b"\x00" + pc.uleb_enc(len(c0)) + c0
                            blob = b"\x01\x01\x36" + pc.uleb_enc(uid_int) + pc.uleb_enc(len(inner)) + inner
                    body += (
                        tag_b
                        + b"\x5e" + pc.uleb_enc(len(blob)) + blob
                        + b"\x10" + pc.uleb_enc(pc.zz_enc(int(want_qty))) + b"\x1e"
                    )
                    prev_map[slot] = (want_key, uid_int, int(want_qty))
                    self._bag_key_to_slot[cid][want_key] = slot
                    wrote = True
            if wrote:
                body += b"\x08\x1e"
                out.append((cid, bytes(body)))
        return out

    def schedule_grapple_pull(
        self,
        start_at: float,
        end_at: float,
        start_pos: tuple[float, float, float],
        target_pos: tuple[float, float, float],
        yaw: float,
        lp_eid: int,
    ) -> None:
        self._pending_grapples = [g for g in self._pending_grapples if g.get("lp_eid") != int(lp_eid)]
        dx_s = float(target_pos[0]) - float(start_pos[0])
        dy_s = float(target_pos[1]) - float(start_pos[1])
        dz_s = float(target_pos[2]) - float(start_pos[2])
        d_s3 = math.sqrt(dx_s * dx_s + dy_s * dy_s + dz_s * dz_s)
        dir_x = dx_s / d_s3 if d_s3 > 1e-4 else 0.0
        dir_y = dy_s / d_s3 if d_s3 > 1e-4 else 0.0
        dir_z = dz_s / d_s3 if d_s3 > 1e-4 else 0.0
        self._pending_grapples.append({
            "start_at": float(start_at),
            "end_at": float(end_at),
            "sx": float(start_pos[0]),
            "sy": float(start_pos[1]),
            "sz": float(start_pos[2]),
            "tx": float(target_pos[0]),
            "ty": float(target_pos[1]),
            "tz": float(target_pos[2]),
            "dir_x": float(dir_x),
            "dir_y": float(dir_y),
            "dir_z": float(dir_z),
            "yaw": float(yaw),
            "lp_eid": int(lp_eid),
            "started": False,
            "last_step_t": 0.0,
            "last_pos": (float(start_pos[0]), float(start_pos[1]), float(start_pos[2])),
            "stall_since": 0.0,
        })

    def step_grapple_pulls(self, now: float, cur_x: float, cur_y: float, cur_z: float) -> list[tuple[int, float, float, float]]:
        out: list[tuple[int, float, float, float]] = []
        keep: list[dict] = []
        cx_f, cy_f, cz_f = float(cur_x), float(cur_y), float(cur_z)
        for g in self._pending_grapples:
            if now < g["start_at"]:
                keep.append(g)
                continue
            dx = g["tx"] - cx_f
            dy = g["ty"] - cy_f
            dz = g["tz"] - cz_f
            dist_xz = math.hypot(dx, dz)
            dist_3d = math.sqrt(dx * dx + dy * dy + dz * dz)
            dot_3d = (
                dx * float(g.get("dir_x", 0.0))
                + dy * float(g.get("dir_y", 0.0))
                + dz * float(g.get("dir_z", 0.0))
            )
            arrived = (dist_3d <= 2.2) or (dist_xz <= 1.8 and abs(dy) <= 2.5)
            overshot = bool(g.get("started")) and (dot_3d <= 0.0)
            stalled = False
            if g.get("started"):
                lpx, lpy, lpz = g.get("last_pos", (cx_f, cy_f, cz_f))
                moved = math.sqrt((cx_f - lpx) ** 2 + (cy_f - lpy) ** 2 + (cz_f - lpz) ** 2)
                if moved >= 0.15:
                    g["last_pos"] = (cx_f, cy_f, cz_f)
                    g["stall_since"] = 0.0
                else:
                    if float(g.get("stall_since", 0.0)) <= 0.0:
                        g["stall_since"] = float(now)
                    elif (now - float(g["stall_since"])) >= 0.45:
                        stalled = True
            else:
                g["last_pos"] = (cx_f, cy_f, cz_f)
                g["stall_since"] = 0.0
            if now >= g["end_at"] or arrived or overshot or stalled:
                if g.get("started"):
                    out.append((int(g["lp_eid"]), 0.0, 0.0, 0.0))
                continue
            if g.get("started") and (now - float(g.get("last_step_t", 0.0))) < 0.04:
                keep.append(g)
                continue
            spd = min(34.0, max(20.0, dist_3d * 3.0))
            denom = max(0.1, dist_3d)
            vx = (dx / denom) * spd
            base_vy = (dy / denom) * spd
            lift = 4.8 if dist_xz > 2.4 else 2.2
            vy = max(-8.0, min(22.0, max(3.5 if dist_xz > 2.4 and dy >= -1.0 else -8.0, base_vy + lift)))
            vz = (dz / denom) * spd
            out.append((int(g["lp_eid"]), float(vx), float(vy), float(vz)))
            g["started"] = True
            g["last_step_t"] = float(now)
            keep.append(g)
        self._pending_grapples = keep
        return out

    def schedule_delayed_vfx(
        self,
        at_t: float,
        prefab: str,
        x: float,
        y: float,
        z: float,
        yaw: float,
        owner_eid: int,
        mode: str = "explosion",
        lifetime: float = 0.65,
    ) -> None:
        self._delayed_vfx.append({
            "at": float(at_t),
            "prefab": str(prefab),
            "x": float(x),
            "y": float(y),
            "z": float(z),
            "yaw": float(yaw),
            "owner_eid": int(owner_eid),
            "mode": str(mode),
            "lifetime": float(lifetime),
        })

    def pop_due_delayed_vfx(self, now: float) -> list[dict]:
        due: list[dict] = []
        keep: list[dict] = []
        for item in self._delayed_vfx:
            if float(now) >= float(item["at"]):
                due.append(item)
            else:
                keep.append(item)
        self._delayed_vfx = keep
        return due

    def schedule_bomb_detonation(
        self,
        detonate_at: float,
        x: float,
        y: float,
        z: float,
        radius: float,
        dmg: int,
        explosion_prefab: str,
        proj_eid: int,
        owner_eid: int,
    ) -> None:
        self._pending_bombs.append({
            "at": float(detonate_at),
            "x": float(x),
            "y": float(y),
            "z": float(z),
            "radius": float(radius),
            "dmg": int(dmg),
            "explosion_prefab": str(explosion_prefab),
            "proj_eid": int(proj_eid),
            "owner_eid": int(owner_eid),
        })

    def pop_due_bomb_detonations(self, now: float) -> list[dict]:
        due: list[dict] = []
        keep: list[dict] = []
        for b in self._pending_bombs:
            if now >= b["at"]:
                due.append(b)
            else:
                keep.append(b)
        self._pending_bombs = keep
        return due

    def reveal_cpg_radius(self, px: float, pz: float, chunk_radius: int = 11) -> list[tuple[int, int, bytes]]:
        """Mark 64x64 minimap sectors within chunk_radius*32 blocks as revealed; return changed (tx, tz, mask_32B)."""
        rad_b = max(64.0, float(chunk_radius) * 32.0)
        lim = rad_b + 32.0
        c_x0 = (int(math.floor(px - rad_b)) // 64) * 64
        c_x1 = (int(math.floor(px + rad_b)) // 64) * 64
        c_z0 = (int(math.floor(pz - rad_b)) // 64) * 64
        c_z1 = (int(math.floor(pz + rad_b)) // 64) * 64
        modified: dict[tuple[int, int], bytearray] = {}
        for cx_c in range(c_x0, c_x1 + 1, 64):
            for cz_c in range(c_z0, c_z1 + 1, 64):
                if math.hypot((cx_c + 32.0) - px, (cz_c + 32.0) - pz) > lim:
                    continue
                tx = (cx_c // 1024) * 1024
                tz = (cz_c // 1024) * 1024
                sx = (cx_c - tx) // 64
                row = 15 - ((cz_c - tz) // 64)
                b_idx = row * 2 + (sx >> 3)
                bit = 1 << (sx & 7)
                tkey = (tx, tz)
                mask = self._cpg_tiles.get(tkey)
                if mask is None:
                    mask = bytearray(32)
                    self._cpg_tiles[tkey] = mask
                if (mask[b_idx] & bit) == 0:
                    mask[b_idx] |= bit
                    modified[tkey] = mask
        return [(tx, tz, bytes(mask)) for (tx, tz), mask in modified.items()]

    def build_initial_cpg_msg(self, px: float, pz: float, *, chunk_radius: int = 11) -> bytes:
        """Build initial 0x087837a2 ChunkPresenceGrid payload revealing the landing sector region."""
        entries = self.reveal_cpg_radius(px, pz, chunk_radius=chunk_radius)
        if not entries:
            return b"\x0f"
        return pc.encode_chunk_presence_grid(entries)

    def update_cpg_for_pos(self, px: float, pz: float, *, chunk_radius: int = 11) -> bytes | None:
        """Return incremental 0x087837a2 ChunkPresenceGrid payload when player movement reveals new sectors."""
        entries = self.reveal_cpg_radius(px, pz, chunk_radius=chunk_radius)
        if not entries:
            return None
        return pc.encode_chunk_presence_grid(entries)

    def register_transient_vfx(self, eid: int, ttl: float, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> None:
        """Track a temporary skill projectile/explosion entity EID + position for timed 0x0460DFBC despawn."""
        self.transient_vfx[int(eid)] = (time.time() + max(0.2, float(ttl)), float(x), float(y), float(z))

    def pop_expired_vfx(self, now: float) -> list[tuple[int, float, float, float]]:
        """Remove and return expired transient skill VFX tuples [(eid, x, y, z), ...]."""
        expired = [(eid, vx, vy, vz) for eid, (exp_t, vx, vy, vz) in self.transient_vfx.items() if now >= exp_t]
        for eid, _, _, _ in expired:
            self.transient_vfx.pop(eid, None)
        return expired

    def set_world_difficulty(self, server_port: int, biome_key: str = "highlands") -> dict:
        """Bind active world Power Rank & Uber HP/damage/reward multipliers."""
        self.world_difficulty = get_world_difficulty_profile(server_port, biome_key or self.world_key)
        return self.world_difficulty

    def sync_equipped_pet(
        self,
        px: float,
        py: float,
        pz: float,
        yaw: float = 0.0,
    ) -> tuple[list[tuple[int, bytes]], list[tuple[int, float, float, float]]]:
        """Spawn/swap/despawn the currently equipped pet entity to match active_class equipped collections."""
        cls_k = str(self.active_class_id)
        pet_pf = str(
            (self.equipped_collections.get(cls_k, {}) or {}).get("pet")
            or (self.equipped_collections.get("global", {}) or {}).get("pet")
            or ""
        ).strip()
        if pet_pf:
            norm_pf = pet_pf.lower().strip("/")
            if not norm_pf.startswith("collections/"):
                norm_pf = f"collections/pet/{norm_pf}"
            pet_pf = norm_pf

        cur_pet = self.active_pet
        if cur_pet is not None and str(cur_pet.label).lower() == pet_pf:
            return [], []

        despawns: list[tuple[int, float, float, float]] = []
        if cur_pet is not None:
            self.active_entities.pop(cur_pet.eid, None)
            despawns.append((int(cur_pet.eid), float(cur_pet.x), float(cur_pet.y), float(cur_pet.z)))
            self.active_pet = None
            self._pet_was_moving = False

        spawns: list[tuple[int, bytes]] = []
        if pet_pf:
            ang = float(yaw) - 2.2
            sx = float(px) + math.sin(ang) * 1.6
            sz = float(pz) + math.cos(ang) * 1.6
            app = _load_client461_pet_appearance(pet_pf)
            is_flyer = bool(app.get("is_flyer")) if app else True
            sy = float(py) + (0.9 if is_flyer else 0.1)
            pet_eid = self.alloc_eid()
            spawn_msg = build_pet_spawn_msg(self.templates, pet_eid, pet_pf, sx, sy, sz, yaw=float(yaw))
            if spawn_msg:
                pent = LiveEntity(
                    pet_eid, "pet", pet_pf, ("pet", pet_pf),
                    sx, sy, sz, {"is_flyer": is_flyer}, max_hp=999999, ground_y=sy,
                )
                pent.yaw = float(yaw)
                self.active_entities[pet_eid] = pent
                self.active_pet = pent
                spawns.append((pet_eid, spawn_msg))
        return spawns, despawns

    def step_pet_follow(
        self,
        now: float,
        px: float,
        py: float,
        pz: float,
        pyaw: float,
        terrain_gen,
        build_set_velocity_fn,
        build_set_rotation_fn,
        build_teleport_fn,
    ) -> list[tuple[int, bytes]]:
        """Smoothly steer equipped pet companion to follow behind/beside the player."""
        pet = self.active_pet
        if pet is None or (now - self._pet_last_think_t) < 0.18:
            return []
        self._pet_last_think_t = float(now)
        is_flyer = bool((pet.template_dict or {}).get("is_flyer", True))
        # Target slot ~1.8m behind-right of player facing
        ang = float(pyaw) - 2.35
        tx = float(px) + math.sin(ang) * 1.8
        tz = float(pz) + math.cos(ang) * 1.8
        if is_flyer:
            ty = float(py) + 0.9
        else:
            if hasattr(terrain_gen, "surface_info_at"):
                gy = float(terrain_gen.surface_info_at(int(math.floor(tx)), int(math.floor(tz))).get("y", py - 1.0)) + 1.0
            else:
                gy, _, _ = terrain_gen.height_at(int(math.floor(tx)), int(math.floor(tz)))
                gy = float(gy) + 1.0
            ty = gy + 0.1 if abs(gy - float(py)) <= 5.0 else float(py)

        dx = tx - float(pet.x)
        dy = ty - float(pet.y)
        dz = tz - float(pet.z)
        dist_hz = math.hypot(dx, dz)
        dist_3d = math.sqrt(dx * dx + dy * dy + dz * dz)

        msgs: list[tuple[int, bytes]] = []
        if dist_3d > 22.0:
            pet.x, pet.y, pet.z = tx, ty, tz
            pet.vx = pet.vy = pet.vz = 0.0
            pet.yaw = float(pyaw)
            self._pet_was_moving = False
            c23 = build_cid23_transform(tx, ty, tz, 0.0, 0.0, 0.0, yaw=pet.yaw)
            msgs.append((0x0C814638, pc.encode_component_delta(pet.eid, [pc.Component(23, c23)])))
            msgs.append((0x06A9613B, build_teleport_fn(pet.eid, tx, ty, tz, pet.yaw)))
            return msgs

        if dist_hz > 1.3 or abs(dy) > 0.8:
            spd = min(14.0, max(3.5, dist_hz * 2.6))
            vx = (dx / max(0.1, dist_hz)) * spd if dist_hz > 0.2 else 0.0
            vz = (dz / max(0.1, dist_hz)) * spd if dist_hz > 0.2 else 0.0
            vy = max(-6.0, min(8.0, dy * 3.0))
            step_dt = 0.18
            pet.x += vx * step_dt
            pet.y += vy * step_dt
            pet.z += vz * step_dt
            pet.vx, pet.vy, pet.vz = vx, vy, vz
            pet.yaw = math.atan2(dx, dz) if dist_hz > 0.15 else float(pyaw)
            half = pet.yaw * 0.5
            qx, qy, qz, qw = 0.0, math.sin(half), 0.0, math.cos(half)
            c23 = build_cid23_transform(pet.x, pet.y, pet.z, vx, vy, vz, yaw=pet.yaw)
            msgs.append((0x0C814638, pc.encode_component_delta(pet.eid, [pc.Component(23, c23)])))
            msgs.append((0x06A9613B, build_set_velocity_fn(pet.eid, vx, vy, vz)))
            msgs.append((0x06A9613B, build_set_rotation_fn(pet.eid, qx, qy, qz, qw)))
            self._pet_was_moving = True
        elif self._pet_was_moving:
            pet.vx = pet.vy = pet.vz = 0.0
            self._pet_was_moving = False
            c23 = build_cid23_transform(pet.x, pet.y, pet.z, 0.0, 0.0, 0.0, yaw=pet.yaw)
            msgs.append((0x0C814638, pc.encode_component_delta(pet.eid, [pc.Component(23, c23)])))
            msgs.append((0x06A9613B, build_set_velocity_fn(pet.eid, 0.0, 0.0, 0.0)))
        return msgs

    def step_traps(self, now: float, px: float, py: float, pz: float) -> tuple[LiveEntity, int, int, bool] | None:
        """Check dungeon flamethrower/hazard traps near the player; return (trap_ent, dmg, new_hp, died) on hit."""
        if self.is_dead or now < float(getattr(self, "respawn_invuln_until", 0.0)):
            return None
        if now - self._last_trap_hit_t < 2.2:
            return None
        wd = getattr(self, "world_difficulty", None) or {}
        base_trap = float(wd.get("mob_atk", 60)) * 0.75
        for ent in self.active_entities.values():
            if ent.kind != "trap" or not ent.alive:
                continue
            if now < ent.next_attack_t:
                continue
            if abs(ent.y - py) <= 4.0 and math.hypot(ent.x - px, ent.z - pz) <= 3.2:
                ent.next_attack_t = now + 2.8
                self._last_trap_hit_t = now
                dmg = max(12, int(base_trap * (0.9 + (ent.eid % 20) / 100.0)))
                new_hp, died = self.apply_mob_attack(dmg)
                return ent, dmg, new_hp, died
        return None

    def alloc_eid(self) -> int:
        eid = self._next_eid
        self._next_eid += 1
        return eid

    def current_world_times(self) -> tuple[float, float]:
        wt = self.base_world_time + (time.time() - self.start_wall)
        phase = wt % max(1.0, self.day_len)
        return wt, phase

    def _save_path(self) -> str:
        return os.path.join(self.saves_dir, f"{self.world_key}_{self.player_name}.json")

    def _profile_path(self) -> str:
        return os.path.join(self.saves_dir, f"profile_{self.player_name}.json")

    def calc_mastery(self) -> tuple[int, int]:
        """Compute live Mastery Points & Mastery Rank from class levels, styles, collections, recipes & dungeons."""
        cls_pts = sum(max(1, int(v)) for v in (self.class_levels or {}).values()) * 15
        style_pts = len(getattr(self, "style_unlocks", []) or ()) * 2
        col_pts = min(20000, len(set(self.unlocked_collections or ())) * 15)
        rec_pts = len(self.learned_recipes or ()) * 5
        dng_pts = len(getattr(self, "cleared_dungeons_ever", set()) or ()) * 10
        pts = cls_pts + style_pts + col_pts + rec_pts + dng_pts
        rank = max(1, 1 + pts // 100)
        self.mastery_points = int(pts)
        self.mastery_rank = int(rank)
        return self.mastery_points, self.mastery_rank

    def unlock_equipment_style(self, blueprint: str) -> tuple[bool, int, str]:
        """Record an unlocked gear style blueprint and award +2 Mastery points if new."""
        bp = str(blueprint or "").strip()
        if not bp:
            return False, 0, ""
        cur_styles = getattr(self, "style_unlocks", None)
        if not isinstance(cur_styles, list):
            cur_styles = []
            self.style_unlocks = cur_styles
        if bp in cur_styles:
            return False, 0, ""
        cur_styles.append(bp)
        cat = collection_category_for_prefab(bp)
        if cat == "style" and bp not in self.unlocked_collections:
            if comp40_is_intl() or is_cn1044_valid_prefab(bp):
                self.unlocked_collections.append(bp)
        self.recalc_stats()
        return True, 2, bp

    def _spend_flux(self, amount: int) -> bool:
        """Deduct `amount` Flux atomically across `self.flux` and Crafting Bag inventory."""
        cost = max(0, int(amount))
        if int(self.flux) < cost:
            return False
        self.flux = int(self.flux) - cost
        if "item/crafting/flux" in self.inventory_items:
            rem_b = max(0, int(self.inventory_items.get("item/crafting/flux", 0)) - cost)
            if rem_b > 0:
                self.inventory_items["item/crafting/flux"] = rem_b
            else:
                self.inventory_items.pop("item/crafting/flux", None)
        return True

    def recalc_stats(self) -> dict:
        """Recompute active class Lv/XP, Mastery, Power Rank, MaxHP, Attack Power, Crit and Flask caps."""
        cls_k = str(int(self.active_class_id))
        if cls_k not in self.class_levels:
            self.class_levels[cls_k] = max(1, min(30, int(self.level)))
        if cls_k not in self.class_xp:
            self.class_xp[cls_k] = max(0, int(self.xp))
        self.level = max(1, min(30, int(self.class_levels[cls_k])))
        self.xp = max(0, int(self.class_xp[cls_k]))
        self.xp_next = xp_needed_for_level(self.level)
        _, m_rank = self.calc_mastery()
        stats = calc_player_stats(
            self.active_class_id,
            self.level,
            equipped_gear=self.equipped_gear,
            mastery_rank=m_rank,
        )
        self.player_stats = stats
        self.max_hp = int(stats["max_hp"])
        self.attack_power = int(stats["attack_power"])
        self.power_rank = int(stats["power_rank"])
        self.crit_hit = float(stats["crit_hit"])
        self.crit_dmg = float(stats["crit_dmg"])
        if is_authentic_progression():
            self.max_flask_charges = int(stats["max_flasks"])
            if self.flask_charges > self.max_flask_charges:
                self.flask_charges = self.max_flask_charges
        if self.hp > self.max_hp:
            self.hp = self.max_hp
        if self.hp <= 0:
            self.hp = self.max_hp
        return stats

    def _recalc_progression_caps(self) -> None:
        self.recalc_stats()

    def try_equip_gear_item(self, equip_meta: dict, *, force: bool = False) -> tuple[bool, int, dict | None]:
        """Equip a gear entry if stronger (or `force=True`); returns `(equipped, pr_delta, replaced_old)`."""
        if not isinstance(equip_meta, dict):
            return False, 0, None
        sk = str(equip_meta.get("slot_kind") or "weapon").lower()
        if sk not in ("weapon", "hat", "face", "ring"):
            sk = "weapon"
        new_pr = int(equip_meta.get("pr") or 0)
        if new_pr <= 0:
            rolled = roll_equipment_for_world(getattr(self, "world_difficulty", None), sk, int(equip_meta.get("uid", 1)))
            equip_meta = {**equip_meta, **rolled}
            new_pr = int(equip_meta["pr"])
        old_gear = self.equipped_gear.get(sk)
        old_pr = int(old_gear.get("pr", 0)) if isinstance(old_gear, dict) else 0
        if (not force) and new_pr <= old_pr:
            return False, 0, None
        new_entry = {
            "uid": int(equip_meta.get("uid") or 0),
            "slot_kind": sk,
            "blueprint": str(equip_meta.get("blueprint") or ""),
            "loc_name": str(equip_meta.get("loc_name") or ""),
            "rarity_tier": int(equip_meta.get("rarity_tier", 0)),
            "rarity_name": str(equip_meta.get("rarity_name") or RARITY_TIERS[0][0]),
            "forge_stars": int(equip_meta.get("forge_stars", 0)),
            "pr": new_pr,
            "hp": int(equip_meta.get("hp", 0)),
            "atk": int(equip_meta.get("atk", 0)),
            "crit_dmg": int(equip_meta.get("crit_dmg", 0)),
        }
        old_pr_tot = int(self.power_rank)
        self.equipped_gear[sk] = new_entry
        if isinstance(old_gear, dict) and old_gear.get("blueprint") and old_gear.get("uid"):
            if not any(int(e.get("uid", 0)) == int(old_gear.get("uid", 0)) for e in self.inventory_equipment):
                self.inventory_equipment.append(dict(old_gear))
                self.inventory_equipment = self.inventory_equipment[-40:]
        self.recalc_stats()
        return True, int(self.power_rank) - old_pr_tot, old_gear

    def load_player_pos(
        self,
        terrain_gen,
        default_x: float = 448.5,
        default_z: float = -575.5,
        default_y: float | None = None,
    ) -> tuple[float, float, float]:
        prof_path = self._profile_path()
        legacy_path = self._save_path()
        data: dict | None = None
        if os.path.isfile(prof_path):
            try:
                data = json.load(open(prof_path, "r", encoding="utf-8"))
            except Exception:
                data = None
        if data is None:
            # Migrate from the newest existing *_{player_name}.json save file if present
            cand_files: list[tuple[int, float, str]] = []
            suffix = f"_{self.player_name}.json"
            if os.path.isdir(self.saves_dir):
                for fname in os.listdir(self.saves_dir):
                    if not fname.endswith(suffix) or fname.startswith("profile_"):
                        continue
                    fp = os.path.join(self.saves_dir, fname)
                    try:
                        d_tmp = json.load(open(fp, "r", encoding="utf-8"))
                        cand_files.append((int(d_tmp.get("updated_at", 0)), os.path.getmtime(fp), fp))
                    except Exception:
                        pass
            if cand_files:
                cand_files.sort(reverse=True)
                try:
                    data = json.load(open(cand_files[0][2], "r", encoding="utf-8"))
                except Exception:
                    data = None
            elif os.path.isfile(legacy_path):
                try:
                    data = json.load(open(legacy_path, "r", encoding="utf-8"))
                except Exception:
                    data = None

        resume_last_pos = os.environ.get("TROVE_RESUME_LAST_POS", "0") == "1"
        px, pz = float(default_x), float(default_z)
        py: float | None = float(default_y) if default_y is not None else None
        had_v2 = False
        if isinstance(data, dict):
            try:
                if resume_last_pos:
                    wpos_map = data.get("world_positions")
                    if isinstance(wpos_map, dict) and isinstance(wpos_map.get(self.world_key), dict):
                        wp = wpos_map[self.world_key]
                        px = float(wp.get("x", px))
                        pz = float(wp.get("z", pz))
                        py = float(wp.get("y", py)) if "y" in wp else py
                    elif data.get("world_key") == self.world_key:
                        px = float(data.get("x", px))
                        pz = float(data.get("z", pz))
                        py = float(data.get("y", py)) if "y" in data else py
                    elif os.path.isfile(legacy_path):
                        try:
                            ldata = json.load(open(legacy_path, "r", encoding="utf-8"))
                            px = float(ldata.get("x", px))
                            pz = float(ldata.get("z", pz))
                            py = float(ldata.get("y", py)) if "y" in ldata else py
                        except Exception:
                            pass
                # 若存档坐标偏离该世界出生点过远、落在抓包范围外、落在海底水盆或旧版高空信标上，自动重置到出生点实心地表
                if (px - float(default_x)) ** 2 + (pz - float(default_z)) ** 2 > 350.0 * 350.0:
                    px, pz = float(default_x), float(default_z)
                    py = float(default_y) if default_y is not None else None
                elif (
                    hasattr(terrain_gen, "has_captured_chunk")
                    and getattr(getattr(terrain_gen, "_chunk_cache", None), "captured_chunks", None)
                    and not terrain_gen.has_captured_chunk((int(math.floor(px)) // 16) * 16, (int(math.floor(pz)) // 16) * 16)
                ):
                    px, pz = float(default_x), float(default_z)
                    py = float(default_y) if default_y is not None else None
                elif hasattr(terrain_gen, "surface_info_at") and getattr(getattr(terrain_gen, "_chunk_cache", None), "captured_chunks", None):
                    sinfo_p = terrain_gen.surface_info_at(int(math.floor(px)), int(math.floor(pz)))
                    if not sinfo_p.get("dry", True) or (py is not None and abs(float(py) - (float(sinfo_p.get("y", 0)) + 1.5)) > 12.0):
                        px, pz = float(default_x), float(default_z)
                        py = None
                auth_prog = is_authentic_progression()
                had_v2 = bool(data.get("progression_v2"))
                is_legacy_pre_v2 = auth_prog and (not had_v2) and (self.player_name != "selftest_cn")
                if is_legacy_pre_v2 and os.path.isfile(prof_path):
                    bak_path = prof_path + ".bak_pre_v2"
                    if not os.path.isfile(bak_path):
                        try:
                            with open(prof_path, "rb") as _sf, open(bak_path, "wb") as _df:
                                _df.write(_sf.read())
                        except Exception:
                            pass
                self.kills = int(data.get("kills", 0))
                self.active_class = str(data.get("active_class", "gunslinger"))
                self.active_class_id = int(data.get("active_class_id", 1))
                self.mode = int(data.get("mode", 0))
                self.hidden_slots = {
                    str(k): bool(v) for k, v in dict(data.get("hidden_slots", {})).items()
                    if str(k) in ("4", "5") and bool(v)
                }
                if is_legacy_pre_v2:
                    # One-time clear of legacy stuck hidden hat/face slots from old white-cube saves
                    self.hidden_slots.clear()
                self.equipped_slots = dict(data.get("equipped_slots", {}))
                self.unlocked_products = list(data.get("unlocked_products", []))
                for prof in CLASS_PROFILES.values():
                    ent = prof.get("entitlement")
                    if ent and ent not in self.unlocked_products:
                        self.unlocked_products.append(ent)
                self.inventory_items = {str(k): int(v) for k, v in dict(data.get("inventory_items", {})).items() if int(v) > 0}
                self.inventory_equipment = [
                    dict(eq) for eq in list(data.get("inventory_equipment") or ())[-40:]
                    if isinstance(eq, dict) and eq.get("blueprint")
                ]
                self.unlocked_collections = list(data.get("unlocked_collections", []))
                self.equipped_collections = {
                    str(ck): dict(cv) for ck, cv in dict(data.get("equipped_collections", {})).items() if isinstance(cv, dict)
                }
                if is_legacy_pre_v2:
                    for cv_fix in self.equipped_collections.values():
                        if isinstance(cv_fix, dict):
                            if "hide_hat" in str(cv_fix.get("hat", "")).lower():
                                cv_fix.pop("hat", None)
                            if "hide_hat" in str(cv_fix.get("style", "")).lower():
                                cv_fix.pop("style", None)
                if had_v2:
                    self._progression_v2 = True
                    self.flux = max(0, int(data.get("flux", 300)))
                    self.glim = max(0, int(data.get("glim", 150)))
                    self.cubits = max(0, int(data.get("cubits", 2000)))
                    self.credits = max(0, int(data.get("credits", 1000)))
                    raw_cl = data.get("class_levels") or {}
                    raw_cx = data.get("class_xp") or {}
                    self.class_levels = {
                        str(i): max(1, min(30, int(raw_cl.get(str(i), data.get("level", 1) if i == self.active_class_id else 1))))
                        for i in range(18)
                    }
                    self.class_xp = {
                        str(i): max(0, int(raw_cx.get(str(i), data.get("xp", 0) if i == self.active_class_id else 0)))
                        for i in range(18)
                    }
                    raw_gear = data.get("equipped_gear")
                    base_gear = default_starter_gear()
                    if isinstance(raw_gear, dict):
                        for sk_g in ("weapon", "hat", "face", "ring"):
                            if isinstance(raw_gear.get(sk_g), dict) and int(raw_gear[sk_g].get("pr", 0)) > 0:
                                base_gear[sk_g] = dict(raw_gear[sk_g])
                    self.equipped_gear = base_gear
                    self.style_unlocks = [str(s) for s in list(data.get("style_unlocks") or ()) if str(s)]
                    self.cleared_dungeons_ever = {str(d) for d in list(data.get("cleared_dungeons_ever") or ()) if str(d)}
                elif is_legacy_pre_v2:
                    self._progression_v2 = True
                    old_lv = max(1, min(30, int(data.get("level", 1))))
                    old_flux = int(data.get("flux", 300))
                    old_cubits = int(data.get("cubits", 2000))
                    is_sandbox_save = (old_lv >= 30 and (old_flux >= 9000000 or old_cubits >= 9000000))
                    if is_sandbox_save:
                        self.flux = 500
                        self.glim = 250
                        self.cubits = 2000
                        self.credits = 1000
                        self.class_levels = {str(i): 1 for i in range(18)}
                        self.class_xp = {str(i): 0 for i in range(18)}
                        self.equipped_gear = default_starter_gear()
                        self.inventory_items.setdefault("item/bomb", 10)
                    else:
                        self.flux = max(0, old_flux)
                        self.glim = max(0, int(data.get("glim", 150)))
                        self.cubits = max(0, old_cubits)
                        self.credits = max(0, int(data.get("credits", 1000)))
                        self.class_levels = {str(i): (old_lv if i == self.active_class_id else 1) for i in range(18)}
                        self.class_xp = {str(i): (max(0, int(data.get("xp", 0))) if i == self.active_class_id else 0) for i in range(18)}
                        self.equipped_gear = default_starter_gear()
                else:
                    self.flux = int(data.get("flux", 200))
                    self.glim = int(data.get("glim", 150))
                    self.cubits = int(data.get("cubits", 9999))
                    self.credits = int(data.get("credits", 9999))
                    self.level = max(1, int(data.get("level", 1)))
                    self.xp = max(0, int(data.get("xp", 0)))
                    self.class_levels[str(self.active_class_id)] = max(1, min(30, self.level))
                    self.class_xp[str(self.active_class_id)] = self.xp
                self.recalc_stats()
                self.hp = max(1, min(self.max_hp, int(data.get("hp", self.max_hp))))
                self.energy = max(0, min(self.max_energy, int(data.get("energy", self.max_energy))))
                self.flask_charges = max(0, min(self.max_flask_charges, int(data.get("flask_charges", self.max_flask_charges))))
                if not comp40_is_intl():
                    self.inventory_items = {
                        k: v for k, v in self.inventory_items.items()
                        if is_cn1044_valid_prefab(k) and (not os.path.isdir(_CN_CLIENT_DIR) or _load_cn1044_binfab(k) is not None)
                    }
                    self.inventory_equipment = [
                        eq for eq in self.inventory_equipment
                        if is_cn1044_valid_prefab(str(eq.get("blueprint", "")))
                    ]
                    self.unlocked_collections = [
                        c for c in self.unlocked_collections if is_cn1044_valid_prefab(str(c))
                    ]
                    for ck_clean, cv_clean in list(self.equipped_collections.items()):
                        for ik_clean, iv_clean in list(cv_clean.items()):
                            if isinstance(iv_clean, str) and iv_clean and not is_cn1044_valid_prefab(iv_clean):
                                cv_clean.pop(ik_clean, None)
                cls_k = str(self.active_class_id)
                self.mount_prefab = (
                    self.equipped_collections.get(cls_k, {}).get("mount")
                    or self.equipped_collections.get("global", {}).get("mount", "")
                )
                if self.mount_prefab:
                    self.equipped_collections.setdefault(cls_k, {})["mount"] = self.mount_prefab
                self.wings_prefab = (
                    self.equipped_collections.get(cls_k, {}).get("wings")
                    or self.equipped_collections.get("global", {}).get("wings", "")
                )
                if self.wings_prefab:
                    self.equipped_collections.setdefault(cls_k, {})["wings"] = self.wings_prefab
                self.completed_quests = list(data.get("completed_quests", []))
                self.learned_recipes = [str(r) for r in list(data.get("learned_recipes", [])) if str(r)]
                self.blocks_mined = int(data.get("blocks_mined", 0))
                self.blocks_placed = int(data.get("blocks_placed", 0))
                self.bag_slots_203 = max(self.bag_slots_203, int(data.get("bag_slots_203", self.bag_slots_203)))
                self.bag_slots_201 = max(self.bag_slots_201, int(data.get("bag_slots_201", self.bag_slots_201)))
                self.marketplace_slots = max(self.marketplace_slots, int(data.get("marketplace_slots", self.marketplace_slots)))
                _saved_tabs = data.get("unlocked_chest_tabs")
                if isinstance(_saved_tabs, list):
                    for _tb in _saved_tabs:
                        if int(_tb) not in self.unlocked_chest_tabs:
                            self.unlocked_chest_tabs.append(int(_tb))
                self.unlocked_cs_slots = max(self.unlocked_cs_slots, int(data.get("unlocked_cs_slots", self.unlocked_cs_slots)))
                if os.environ.get("TROVE_UNLOCK_ALL", "1") == "1" and self.player_name != "selftest_cn":
                    for slot_ent in (
                        "TROVE_PERSONAL_INVENTORY_2",
                        "TROVE_PERSONAL_INVENTORY_3",
                        "TROVE_PERSONAL_INVENTORY_4",
                        "TROVE_PERSONAL_INVENTORY_6",
                    ):
                        if slot_ent not in self.unlocked_products:
                            self.unlocked_products.append(slot_ent)
                bp_vox = data.get("cornerstone_blueprint_voxels")
                if isinstance(bp_vox, list):
                    self.cornerstone_blueprint_voxels = sanitize_cornerstone_voxels(bp_vox)
                world_cs = None
                cs_by_world = data.get("claimed_cornerstones_by_world")
                if isinstance(cs_by_world, dict) and isinstance(cs_by_world.get(self.world_key), dict):
                    world_cs = dict(cs_by_world[self.world_key])
                elif data.get("world_key") == self.world_key and isinstance(data.get("claimed_cornerstone"), dict):
                    world_cs = dict(data["claimed_cornerstone"])
                elif os.path.isfile(legacy_path):
                    try:
                        ldata_cs = json.load(open(legacy_path, "r", encoding="utf-8"))
                        if isinstance(ldata_cs.get("claimed_cornerstone"), dict):
                            world_cs = dict(ldata_cs["claimed_cornerstone"])
                    except Exception:
                        world_cs = None
                if isinstance(world_cs, dict) and "chunk_x" in world_cs and "chunk_z" in world_cs:
                    if int(world_cs.get("owner_eid", 0) or 0) != 0:
                        world_cs["owner_eid"] = 0x99E05
                    self.claimed_cornerstone = world_cs
            except Exception:
                py = float(default_y) if default_y is not None else None
        if default_y is not None and os.environ.get("TROVE_PROC_TERRAIN", "1") == "0":
            if py is None or abs(py - float(default_y)) > 60.0:
                py = float(default_y)
        else:
            if (
                hasattr(terrain_gen, "outpost_surface_y")
                and math.hypot(px - float(getattr(terrain_gen, "spawn_x", px)), pz - float(getattr(terrain_gen, "spawn_z", pz))) <= 24.0
            ):
                ground_y = int(terrain_gen.outpost_surface_y(int(math.floor(px)), int(math.floor(pz))))
            else:
                ground_y, _, _ = terrain_gen.height_at(int(math.floor(px)), int(math.floor(pz)))
            safe_y = float(ground_y) + 1.5
            if py is None or py < safe_y - 0.3 or py > safe_y + 12.0:
                py = safe_y
        if (not is_authentic_progression()) and os.environ.get("TROVE_UNLOCK_ALL", "1") == "1" and self.player_name != "selftest_cn":
            self.level = max(self.level, 30)
            self.class_levels[str(self.active_class_id)] = max(30, int(self.level))
            self.cubits = max(self.cubits, 9999999)
            self.credits = max(self.credits, 9999999)
            self.flux = max(self.flux, 9999999)
            self.glim = max(self.glim, 9999999)
            self.max_flask_charges = max(self.max_flask_charges, 20)
            self.flask_charges = max(self.flask_charges, self.max_flask_charges)
            self.recalc_stats()
            self.hp = self.max_hp
            for ik, iq in get_all_test_bag_items().items():
                self.inventory_items[ik] = max(int(self.inventory_items.get(ik, 0)), int(iq))
        else:
            self.recalc_stats()
            if not had_v2 and is_authentic_progression() and self.player_name != "selftest_cn":
                self.hp = self.max_hp
        return px, py, pz

    def save_player_pos(self, x: float, y: float, z: float) -> None:
        now_ts = int(time.time())
        prof_path = self._profile_path()
        path = self._save_path()
        tid_suffix = f".{os.getpid()}.{threading.get_ident()}.tmp"
        with _SAVE_FILE_LOCK:
            world_positions: dict[str, dict[str, float]] = {}
            claimed_cs_by_world: dict[str, dict] = {}
            if os.path.isfile(prof_path):
                try:
                    with open(prof_path, "r", encoding="utf-8") as rf:
                        old_prof = json.load(rf)
                    if isinstance(old_prof.get("world_positions"), dict):
                        world_positions = dict(old_prof["world_positions"])
                    if isinstance(old_prof.get("claimed_cornerstones_by_world"), dict):
                        claimed_cs_by_world = dict(old_prof["claimed_cornerstones_by_world"])
                except Exception:
                    world_positions = {}
                    claimed_cs_by_world = {}
            world_positions[self.world_key] = {
                "x": round(float(x), 3),
                "y": round(float(y), 3),
                "z": round(float(z), 3),
            }
            if isinstance(self.claimed_cornerstone, dict):
                claimed_cs_by_world[self.world_key] = dict(self.claimed_cornerstone)
            else:
                claimed_cs_by_world.pop(self.world_key, None)
            shared_payload = {
                "progression_v2": bool(self._progression_v2),
                "world_key": self.world_key,
                "player": self.player_name,
                "x": round(float(x), 3),
                "y": round(float(y), 3),
                "z": round(float(z), 3),
                "kills": self.kills,
                "flux": self.flux,
                "glim": self.glim,
                "cubits": self.cubits,
                "credits": self.credits,
                "level": self.level,
                "xp": self.xp,
                "class_levels": {str(k): int(v) for k, v in self.class_levels.items()},
                "class_xp": {str(k): int(v) for k, v in self.class_xp.items()},
                "equipped_gear": {k: dict(v) for k, v in self.equipped_gear.items() if isinstance(v, dict)},
                "power_rank": int(self.power_rank),
                "mastery_points": int(getattr(self, "mastery_points", 0)),
                "mastery_rank": int(getattr(self, "mastery_rank", 1)),
                "hp": self.hp,
                "max_hp": self.max_hp,
                "energy": self.energy,
                "flask_charges": self.flask_charges,
                "max_flask_charges": self.max_flask_charges,
                "active_class": self.active_class,
                "active_class_id": self.active_class_id,
                "mode": self.mode,
                "hidden_slots": {str(k): bool(v) for k, v in self.hidden_slots.items() if str(k) in ("4", "5") and bool(v)},
                "equipped_slots": self.equipped_slots,
                "unlocked_products": self.unlocked_products,
                "inventory_items": self.inventory_items,
                "inventory_equipment": self.inventory_equipment[-40:],
                "unlocked_collections": self.unlocked_collections,
                "style_unlocks": list(getattr(self, "style_unlocks", []) or ())[-800:],
                "equipped_collections": self.equipped_collections,
                "completed_quests": self.completed_quests,
                "cleared_dungeons_ever": sorted(getattr(self, "cleared_dungeons_ever", set()) or ())[-500:],
                "learned_recipes": self.learned_recipes[-500:],
                "blocks_mined": self.blocks_mined,
                "blocks_placed": self.blocks_placed,
                "bag_slots_203": self.bag_slots_203,
                "bag_slots_201": self.bag_slots_201,
                "marketplace_slots": self.marketplace_slots,
                "unlocked_chest_tabs": list(self.unlocked_chest_tabs),
                "unlocked_cs_slots": self.unlocked_cs_slots,
                "cornerstone_blueprint_voxels": self.cornerstone_blueprint_voxels,
                "updated_at": now_ts,
            }
            prof_payload = dict(shared_payload)
            prof_payload["world_positions"] = world_positions
            prof_payload["claimed_cornerstones_by_world"] = claimed_cs_by_world
            tmp_prof = prof_path + tid_suffix
            try:
                with open(tmp_prof, "w", encoding="utf-8") as f:
                    json.dump(prof_payload, f, indent=2)
                os.replace(tmp_prof, prof_path)
            except Exception:
                if os.path.exists(tmp_prof):
                    try:
                        os.remove(tmp_prof)
                    except OSError:
                        pass
                raise

            world_payload = dict(shared_payload)
            world_payload["claimed_cornerstone"] = self.claimed_cornerstone
            tmp = path + tid_suffix
            try:
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(world_payload, f, indent=2)
                os.replace(tmp, path)
            except Exception:
                if os.path.exists(tmp):
                    try:
                        os.remove(tmp)
                    except OSError:
                        pass
                raise

    def grant_xp(self, amount: int) -> tuple[int, int, bool, int]:
        """Add XP and process level-ups (persisted per-class); returns (gained, new_level, leveled_up, new_hp)."""
        gained = max(0, int(amount))
        if gained <= 0:
            return 0, self.level, False, self.hp
        cls_k = str(int(self.active_class_id))
        if self.level >= 30:
            self.xp = 0
            self.xp_next = 0
            self.class_levels[cls_k] = 30
            self.class_xp[cls_k] = 0
            return gained, 30, False, self.hp
        self.xp += gained
        leveled_up = False
        while self.level < 30:
            need = xp_needed_for_level(self.level)
            if need <= 0 or self.xp < need:
                break
            self.xp -= need
            self.level += 1
            leveled_up = True
        if self.level >= 30:
            self.level = 30
            self.xp = 0
        self.class_levels[cls_k] = int(self.level)
        self.class_xp[cls_k] = int(self.xp)
        self.recalc_stats()
        if leveled_up:
            self.hp = self.max_hp
            self.energy = self.max_energy
        return gained, self.level, leveled_up, self.hp

    def use_flask(self) -> tuple[bool, int, int, int]:
        """Consume a flask charge and heal +45% max HP + restore full energy."""
        if self.flask_charges <= 0:
            return False, self.hp, self.energy, 0
        self.flask_charges -= 1
        heal = max(250, int(self.max_hp * 0.45))
        self.hp = min(self.max_hp, self.hp + heal)
        self.energy = self.max_energy
        return True, self.hp, self.energy, self.flask_charges

    def restore_flask_charge(self, amount: int = 1) -> tuple[int, int] | None:
        """Restore Health Flask charges (e.g. Death-Defying Vial kill recharge); returns (old, new) or None."""
        if self.flask_charges >= self.max_flask_charges:
            return None
        old_val = int(self.flask_charges)
        self.flask_charges = min(self.max_flask_charges, old_val + max(1, int(amount)))
        return old_val, int(self.flask_charges)

    def consume_energy(self, cost: int) -> int | None:
        if cost <= 0:
            return None
        new_e = max(0, self.energy - int(cost))
        if new_e == self.energy:
            return None
        self.energy = new_e
        return self.energy

    def regen_energy(self, amount: int) -> int | None:
        if self.energy >= self.max_energy:
            return None
        self.energy = min(self.max_energy, self.energy + max(1, int(amount)))
        return self.energy

    def apply_mob_attack(self, dmg: int) -> tuple[int, bool]:
        """Apply incoming monster damage to player; returns (new_hp, player_died)."""
        self.hp -= max(1, int(dmg))
        if self.hp <= 0:
            self.hp = 0
            return 0, True
        return self.hp, False

    def respawn_player(self) -> tuple[int, int, int]:
        """Reset player HP, energy, and flask charges after death or RequestImmediateRespawn."""
        self.is_dead = False
        self.respawn_at = 0.0
        self.respawn_invuln_until = time.time() + 4.0
        self.death_pos = None
        self.hp = self.max_hp
        self.energy = self.max_energy
        self.flask_charges = self.max_flask_charges
        return self.hp, self.energy, self.flask_charges

    def start_recall(self, now: float, x: float, y: float, z: float, duration: float = 2.0) -> bool:
        """Begin a timed hold-H recall channel; returns True if newly started."""
        if self.is_dead or self.recall_active:
            return False
        self.recall_active = True
        self.recall_start_at = float(now)
        self.recall_end_at = float(now) + max(0.5, float(duration))
        self.recall_origin = (float(x), float(y), float(z))
        return True

    def cancel_recall(self) -> bool:
        """Cancel any active hold-H recall channel; returns True if one was active."""
        was = bool(self.recall_active)
        self.recall_active = False
        self.recall_start_at = 0.0
        self.recall_end_at = 0.0
        return was

    def poll_recall_ready(self, now: float, x: float, y: float, z: float, max_move: float = 1.6) -> tuple[bool, bool]:
        """Check hold-H recall channel progress; returns (completed, cancelled_by_move)."""
        if not self.recall_active:
            return False, False
        ox, oy, oz = self.recall_origin
        if math.hypot(float(x) - ox, float(z) - oz) > max_move or abs(float(y) - oy) > max_move + 1.0:
            self.cancel_recall()
            return False, True
        if float(now) >= float(self.recall_end_at):
            self.cancel_recall()
            return True, False
        return False, False

    def try_purchase(self, product_id: str, category: str, claimed_price: int) -> tuple[bool, str]:
        """Process store purchase against saved Credits / Cubits (including converted USD packs)."""
        price = max(0, int(claimed_price))
        cat_up = str(category or "").upper()
        pid_up = str(product_id or "").upper()
        prefer_cubits = ("TWP" in cat_up or "CUBIT" in cat_up)
        prefer_credits = ("TWC" in cat_up or "CREDIT" in cat_up or "PACK" in pid_up or "PATRON" in cat_up or "USD" in cat_up)
        if price <= 0:
            currency = "Free"
        elif prefer_cubits and self.cubits >= price:
            self.cubits -= price
            currency = "Cubits"
        elif prefer_credits and self.credits >= price:
            self.credits -= price
            currency = "Credits"
        elif self.cubits >= price:
            self.cubits -= price
            currency = "Cubits"
        elif self.credits >= price:
            self.credits -= price
            currency = "Credits"
        else:
            return False, f"余额不足 (Cubits={self.cubits}, Credits={self.credits}, price={price})"
        for ent in expand_product_entitlements(product_id):
            if ent and ent not in self.unlocked_products:
                self.unlocked_products.append(ent)
        if "FLASK" in category.upper() or "FLASK" in product_id.upper():
            self.max_flask_charges = min(20, self.max_flask_charges + 1)
            self.flask_charges = self.max_flask_charges
        return True, currency

    def apply_purchase_rewards(self, product_id: str, rewards: dict | None = None) -> dict:
        """Persist extracted items, collections, and entitlements into saved inventory/collections."""
        rew = dict(rewards or {})
        added_items: dict[str, int] = {}
        new_cols: list[str] = []
        new_ents: list[str] = []
        for ent in rew.get("entitlements") or expand_product_entitlements(product_id):
            if ent and ent not in self.unlocked_products:
                self.unlocked_products.append(ent)
                new_ents.append(ent)
        for prefab, qty in dict(rew.get("items") or {}).items():
            q = int(qty)
            if prefab and q > 0:
                self.inventory_items[prefab] = self.inventory_items.get(prefab, 0) + q
                added_items[prefab] = self.inventory_items[prefab]
        for col in rew.get("collections") or ():
            if col and col not in self.unlocked_collections:
                self.unlocked_collections.append(col)
                new_cols.append(col)
        return {"items": added_items, "collections": new_cols, "entitlements": new_ents}

    def set_equipped_collection(
        self,
        class_id: int,
        prefab: str,
        unequip: bool = False,
        cat_hint: str = "",
    ) -> tuple[str, str]:
        """Update equipped collection prefab per class in CID=222 state; returns (category, applied_prefab)."""
        cls_k = str(max(0, int(class_id)))
        slot_map = self.equipped_collections.setdefault(cls_k, {})
        cat = collection_category_for_prefab(prefab) if prefab else ""
        if not cat and cat_hint and cat_hint in _COLLECTION_CAT_TAGS:
            cat = cat_hint
        if not cat:
            low = str(prefab or "").lower()
            for cand in _COLLECTION_CAT_TAGS:
                if cand in low:
                    cat = cand
                    break
            if not cat:
                cat = "mount"
        store_key = "emblem2" if (cat == "emblem" and cat_hint == "emblem2") else cat
        applied = "" if unequip else str(prefab).strip()
        if applied:
            slot_map[store_key] = applied
            if cat == "style":
                if "banner" in applied.lower():
                    slot_map["banner"] = applied
                elif _is_hat_style(applied):
                    slot_map["hat"] = applied
                elif _is_face_style(applied):
                    slot_map["face"] = applied
                else:
                    slot_map["weapon"] = applied
                slot_map.setdefault("style_slots", {})[str(style_slot_fid(applied, class_id))] = applied
            if applied not in self.unlocked_collections:
                self.unlocked_collections.append(applied)
        else:
            slot_map.pop(store_key, None)
            if cat == "style":
                raw_target = str(prefab or "").strip()
                low = raw_target.lower()
                if raw_target:
                    slot_map.setdefault("style_slots", {})[str(style_slot_fid(raw_target, class_id))] = ""
                    if "banner" in low:
                        slot_map.pop("banner", None)
                    elif _is_hat_style(low):
                        slot_map.pop("hat", None)
                        slot_map.pop("helmet", None)
                    elif _is_face_style(low):
                        slot_map.pop("face", None)
                    else:
                        slot_map.pop("weapon", None)
                else:
                    slot_map.pop("hat", None)
                    slot_map.pop("helmet", None)
                    slot_map.pop("face", None)
                    slot_map.pop("weapon", None)
                    slot_map.pop("banner", None)
                    slot_map.pop("style_slots", None)
        if cat == "mount":
            self.mount_prefab = applied
        elif cat == "wings":
            self.wings_prefab = applied
        return cat, applied

    def complete_quest(self, quest_id: str) -> dict | None:
        """Complete a Golden Thread quest once, crediting XP/currencies and returning the reward record."""
        if quest_id in self.completed_quests:
            return None
        spec = QUEST_MILESTONES.get(quest_id)
        if not spec:
            return None
        self.completed_quests.append(quest_id)
        self.flux += int(spec["flux"])
        self.glim += int(spec["glim"])
        self.cubits += int(spec["cubits"])
        return {"id": quest_id, **spec}

    def _spawn_msg_for_entity(self, ent: LiveEntity) -> bytes:
        eb = _deserialize_eb(ent.template_dict["entity_blob"], eid_override=ent.eid)
        if ent.kind == "mob" and ent.max_hp > 0:
            patch_mob_cid7_max_hp(eb, ent.max_hp)
        patch_cid23_pos_rot(eb, ent.x, ent.y, ent.z, ent.vx, ent.vy, ent.vz, yaw=ent.yaw)
        cx = (int(math.floor(ent.x)) >> 4) << 4
        cy = (int(math.floor(ent.y)) >> 4) << 4
        cz = (int(math.floor(ent.z)) >> 4) << 4
        return pc.encode_entity_spawn(ent.eid, eb, chunk_x=cx, chunk_y=cy, chunk_z=cz)

    def ensure_outpost(self, terrain_gen, spawn_x: float, spawn_z: float, biome_key: str = "highlands") -> list[tuple[LiveEntity, bytes]]:
        """Create initial outpost NPCs & crafting workbenches strictly flush on solid spawn plaza deck."""
        if self.outpost_ready:
            return []
        self.outpost_ready = True
        spawns = []
        bk = str(biome_key or "highlands")
        has_outpost_surf = hasattr(terrain_gen, "outpost_surface_y")
        has_surf_info = hasattr(terrain_gen, "surface_info_at")
        sp_ix, sp_iz = int(math.floor(spawn_x)), int(math.floor(spawn_z))
        if has_surf_info:
            sp_sinfo = terrain_gen.surface_info_at(sp_ix, sp_iz)
            spawn_fy = int(sp_sinfo["y"])
        elif has_outpost_surf:
            spawn_fy = int(terrain_gen.outpost_surface_y(sp_ix, sp_iz))
        else:
            spawn_fy = int(terrain_gen.height_at(sp_ix, sp_iz)[0])

        def _probe_deck(wx_v: float, wz_v: float) -> tuple[int, bool, int]:
            ix_v, iz_v = int(math.floor(wx_v)), int(math.floor(wz_v))
            if has_surf_info:
                si = terrain_gen.surface_info_at(ix_v, iz_v)
                return int(si.get("y", 0)), bool(si.get("dry", False)), int(si.get("slope", 0))
            if has_outpost_surf:
                return int(terrain_gen.outpost_surface_y(ix_v, iz_v)), True, 0
            hv, _, _ = terrain_gen.height_at(ix_v, iz_v)
            return int(hv), True, 0

        placed_xz: list[tuple[float, float]] = [(float(spawn_x), float(spawn_z))]

        def _valid_deck_spot(tx: float, tz: float, *, max_dy: int = 1, max_slope: int = 1, min_sep: float = 2.2) -> int | None:
            if math.hypot(tx - spawn_x, tz - spawn_z) < 2.4:
                return None
            for px_p, pz_p in placed_xz[1:]:
                if math.hypot(tx - px_p, tz - pz_p) < min_sep:
                    return None
            fy_v, dry_v, slope_v = _probe_deck(tx, tz)
            if not dry_v or fy_v <= 4 or abs(fy_v - spawn_fy) > max_dy or slope_v > max_slope:
                return None
            # Guard cardinal neighbors so props never overhang a cliff edge
            for nx_o, nz_o in ((1.0, 0.0), (-1.0, 0.0), (0.0, 1.0), (0.0, -1.0)):
                n_fy, n_dry, _ = _probe_deck(tx + nx_o, tz + nz_o)
                if not n_dry or abs(n_fy - fy_v) > 2:
                    return None
            return fy_v

        is_intl_op = comp40_is_intl()
        raw_props = list(self.templates.archetypes.get("outpost_props", []))
        def _prop_prio(p_rec: dict) -> tuple[int, str]:
            pl = str(p_rec.get("label") or "").lower()
            if "refiller_healthflask" in pl:
                return (0, pl)
            if "friendstone" in pl:
                return (1, pl)
            return (2, pl)
        raw_props.sort(key=_prop_prio)
        for prop in raw_props:
            lbl = str(prop.get("label") or "")
            if not is_intl_op and lbl and not is_cn1044_valid_prefab(lbl):
                continue
            if bk != "highlands" and ("workbench_biome_permafrost" in lbl or "tundra_adventure" in lbl):
                continue
            is_vital_fixture = ("refiller_healthflask" in lbl.lower()) or ("friendstone" in lbl.lower())
            if bk == "shadow" and "howto_adv_world" in lbl:
                continue
            if bk == "club" and "friendstone" in lbl:
                continue
            if bk == "geode" and ("howto_adv_world" in lbl or "armorforge" in lbl):
                continue
            nom_dx = float(prop["dx"])
            nom_dz = float(prop["dz"])
            x = float(spawn_x) + nom_dx
            z = float(spawn_z) + nom_dz
            fy = _valid_deck_spot(x, z, max_dy=1, max_slope=1, min_sep=2.2)
            if fy is None:
                pref_ang = math.atan2(nom_dz, nom_dx) if (nom_dx or nom_dz) else 0.0
                angles = sorted(
                    ((i * 2.0 * math.pi) / 16.0 for i in range(16)),
                    key=lambda a: abs(((a - pref_ang + math.pi) % (2.0 * math.pi)) - math.pi),
                )
                search_tiers = ((1, 1, 2.2), (2, 2, 1.7), (5, 4, 1.4)) if is_vital_fixture else ((1, 1, 2.2), (2, 2, 1.7))
                for max_dy, max_slope, min_sep in search_tiers:
                    for rad in (3.5, 4.5, 5.5, 6.5, 7.5, 8.5, 2.8):
                        for ang in angles:
                            cx_c = round(float(spawn_x) + math.cos(ang) * rad) + 0.5
                            cz_c = round(float(spawn_z) + math.sin(ang) * rad) + 0.5
                            cand_fy = _valid_deck_spot(cx_c, cz_c, max_dy=max_dy, max_slope=max_slope, min_sep=min_sep)
                            if cand_fy is not None:
                                x, z, fy = cx_c, cz_c, cand_fy
                                break
                        if fy is not None:
                            break
                    if fy is not None:
                        break
            if fy is None and is_vital_fixture:
                x = float(spawn_x) + (-3.5 if "refiller" in lbl.lower() else 3.5)
                z = float(spawn_z) + 2.5
                p_fy, _, _ = _probe_deck(x, z)
                fy = p_fy if p_fy > 4 else spawn_fy
            if fy is None:
                continue
            placed_xz.append((x, z))
            y = float(fy) + 1.0
            eid = self.alloc_eid()
            ent = LiveEntity(eid, "outpost", lbl, ("outpost", lbl), x, y, z, prop, max_hp=999999, ground_y=y)
            self.active_entities[eid] = ent
            spawns.append((ent, self._spawn_msg_for_entity(ent)))
        if (not is_intl_op) and bk not in ("hub", "hub_outer"):
            ret_pf = "placeable/portal/hub_interactive"
            if is_cn1044_valid_prefab(ret_pf):
                rx, rz, rfy = float(spawn_x) + 4.5, float(spawn_z) + 4.5, None
                cand_fy = _valid_deck_spot(rx, rz, max_dy=1, max_slope=1, min_sep=2.2)
                if cand_fy is not None:
                    rfy = cand_fy
                else:
                    for rad in (4.5, 5.5, 6.5, 3.5):
                        for i_a in range(8):
                            ang = (i_a * 2.0 * math.pi) / 8.0
                            cx_c = round(float(spawn_x) + math.cos(ang) * rad) + 0.5
                            cz_c = round(float(spawn_z) + math.sin(ang) * rad) + 0.5
                            cf = _valid_deck_spot(cx_c, cz_c, max_dy=2, max_slope=2, min_sep=1.8)
                            if cf is not None:
                                rx, rz, rfy = cx_c, cz_c, cf
                                break
                        if rfy is not None:
                            break
                if rfy is not None:
                    ry = float(rfy) + 1.0
                    reid = self.alloc_eid()
                    ret_msg = build_cn1044_portal_spawn_msg(reid, ret_pf, rx, ry, rz, yaw=0.0)
                    if ret_msg:
                        rent = LiveEntity(reid, "portal", ret_pf, ("outpost", ret_pf), rx, ry, rz, {}, max_hp=999999, ground_y=ry, biome=bk)
                        self.active_entities[reid] = rent
                        spawns.append((rent, ret_msg))
        return spawns

    def update_aoi_entities(
        self,
        px: float,
        pz: float,
        terrain_gen,
        spawn_x: float = 448.5,
        spawn_z: float = -575.5,
        r_spawn: float = 112.0,
        r_despawn: float = 156.0,
        safe_radius: float = 20.0,
        min_ground_y: int = 90,
        biome_key: str = "highlands",
        excluded_chunks: set[tuple[int, int]] | None = None,
    ) -> tuple[list[tuple[LiveEntity, bytes]], list[int]]:
        """Spawn terrain-grounded biome dungeons, cornerstones & outdoor mobs (excluding Hub/void/ocean)."""
        new_spawns: list[tuple[LiveEntity, bytes]] = []
        despawns: list[int] = []
        excl = excluded_chunks or set()

        def _is_excluded(wx_v: float, wz_v: float) -> bool:
            if excl:
                cx_k = (int(math.floor(wx_v)) // 16) * 16
                cz_k = (int(math.floor(wz_v)) // 16) * 16
                if (cx_k, cz_k) in excl:
                    return True
            if math.hypot(wx_v - spawn_x, wz_v - spawn_z) > 2280.0:
                return True
            return False

        # 1. Despawn distant mobs/chests/dungeon_pois/traps/unclaimed cornerstones
        claimed_cs_eid = int(self.claimed_cornerstone.get("eid", 0)) if self.claimed_cornerstone else 0
        active_dungeon_anchors = {
            str(e.dungeon_id)
            for e in self.active_entities.values()
            if getattr(e, "dungeon_id", "") and (e.kind == "dungeon_poi" or e.is_boss)
        }
        despawn_dungeon_ids: set[str] = set()
        for eid, ent in list(self.active_entities.items()):
            if ent.kind in ("outpost", "hub", "ai_player", "loot", "cornerstone_fixture", "pet"):
                continue
            if ent.kind == "cornerstone" and eid == claimed_cs_eid:
                continue
            if math.hypot(ent.x - px, ent.z - pz) > r_despawn:
                d_id_chk = str(getattr(ent, "dungeon_id", "") or "")
                if d_id_chk and d_id_chk in active_dungeon_anchors:
                    if ent.kind == "dungeon_poi" or ent.is_boss:
                        despawn_dungeon_ids.add(d_id_chk)
                    continue
                self.active_entities.pop(eid, None)
                self.loot_drops.pop(eid, None)
                self.spawned_cells.discard(ent.cell_key)
                despawns.append(eid)
        if despawn_dungeon_ids:
            for eid, ent in list(self.active_entities.items()):
                if str(getattr(ent, "dungeon_id", "") or "") in despawn_dungeon_ids:
                    self.active_entities.pop(eid, None)
                    self.loot_drops.pop(eid, None)
                    self.spawned_cells.discard(ent.cell_key)
                    despawns.append(eid)
            for did_d in despawn_dungeon_ids:
                self.spawned_cells.discard(("dungeon", did_d))

        # 2. Populate nearby Biome Dungeons (POI + Boss + Mini-Bosses + Dungeon Guards + Traps)
        _pool_cache: dict[str, tuple[tuple, tuple, tuple, tuple, float]] = {}

        def _pools_for(bk: str) -> tuple[tuple, tuple, tuple, tuple, float]:
            res_p = _pool_cache.get(bk)
            if res_p is not None:
                return res_p
            p = BIOME_MOB_PROFILES.get(bk, BIOME_MOB_PROFILES["highlands"])
            gp = tuple(p.get("ground") or p.get("mobs") or ("biped_mushroom",))
            fp = tuple(p.get("flyer") or p.get("mobs") or gp)
            ep = tuple(p.get("elite") or gp)
            bp = tuple(p.get("bosses") or ep)
            hm = float(p.get("hp_mult", 1.0))
            res_p = (gp, fp, ep, bp, hm)
            _pool_cache[bk] = res_p
            return res_p

        sea = terrain_gen.local_sea_level() if hasattr(terrain_gen, "local_sea_level") else 89
        has_walk = hasattr(terrain_gen, "find_walkable_spot")
        has_eff_biome = hasattr(terrain_gen, "effective_biome_at")
        has_cap_fn = hasattr(terrain_gen, "has_captured_chunk")

        def _is_cap(wx_v: float, wz_v: float) -> bool:
            return bool(has_cap_fn and terrain_gen.has_captured_chunk((int(math.floor(wx_v)) // 16) * 16, (int(math.floor(wz_v)) // 16) * 16))

        def _spawn_one_mob(
            mob_name: str,
            mx_c: float,
            ground_y_val: float,
            mz_c: float,
            ckey_val,
            h_seed: int,
            hp_scale: float = 1.0,
            *,
            is_boss: bool = False,
            dungeon_id: str = "",
            poi_eid: int = 0,
            dungeon_tier: int = 1,
            biome: str = "",
            affixes: tuple[str, ...] = (),
            eid_override: int = 0,
        ) -> LiveEntity | None:
            tpl = self.templates.get_mob_template(mob_name)
            if not tpl:
                return None
            if float(ground_y_val) <= 4.0:
                return None
            eff_b = str(biome or biome_key)
            _, _, _, _, local_hp_mult = _pools_for(eff_b)
            lbl_s = str(tpl.get("label") or mob_name)
            is_flyer = _is_flyer_mob(lbl_s)
            gy_floor = float(ground_y_val) + 1.0
            sy = gy_floor + (1.2 if is_flyer else 0.0)
            eid = int(eid_override) if int(eid_override or 0) > 0 else self.alloc_eid()
            wd = getattr(self, "world_difficulty", None) or {}
            if is_boss:
                base_hp = float(wd.get("boss3_hp" if int(dungeon_tier or 1) >= 3 else "boss1_hp", 2600))
            else:
                base_hp = float(wd.get("mob_hp", 420))
            jitter = 0.92 + ((h_seed % 17) / 100.0)
            mob_hp = max(120, int(base_hp * local_hp_mult * float(hp_scale) * jitter))
            ent = LiveEntity(
                eid, "mob", lbl_s, ckey_val, mx_c, sy, mz_c, tpl,
                max_hp=mob_hp, ground_y=gy_floor,
                is_boss=is_boss, dungeon_id=dungeon_id, poi_eid=poi_eid,
                dungeon_tier=dungeon_tier, biome=eff_b, affixes=affixes,
            )
            ent.yaw = ((h_seed >> 3) % 628) / 100.0
            self.active_entities[eid] = ent
            new_spawns.append((ent, self._spawn_msg_for_entity(ent)))
            return ent

        nearby_dungeons: list[dict] = []
        if hasattr(terrain_gen, "get_dungeon_sites_near"):
            nearby_dungeons = terrain_gen.get_dungeon_sites_near(px, pz, radius=r_spawn + 40.0)

        for dng in nearby_dungeons:
            d_id = str(dng["dungeon_id"])
            dx_c = float(dng["cx"]) + 0.5
            dy_c = float(dng["cy"])
            dz_c = float(dng["cz"]) + 0.5
            if _is_excluded(dx_c, dz_c):
                continue
            if _is_cap(dx_c, dz_c):
                d_sinfo = terrain_gen.surface_info_at(int(math.floor(dx_c)), int(math.floor(dz_c)))
                if not d_sinfo.get("dry") or dy_c <= 4.0:
                    continue
            elif dy_c <= float(sea) + 1.0:
                continue
            dkey = ("dungeon", d_id)
            if dkey in self.spawned_cells:
                continue
            self.spawned_cells.add(dkey)
            is_cleared = d_id in self.cleared_dungeons
            is_recipe_dng = bool(dng.get("is_recipe"))
            if is_recipe_dng:
                self._recipe_dungeon_ids.add(d_id)
            tier = int(dng.get("tier", 1) or 1)
            d_biome = str(dng.get("biome") or biome_key)
            d_ground, _, d_elite, d_boss, _ = _pools_for(d_biome)
            bpos = dng.get("boss_pos")
            if bpos and len(bpos) >= 3:
                bx_c, by_c, bz_c = float(bpos[0]), float(bpos[1]), float(bpos[2])
            else:
                bx_c, by_c, bz_c = dx_c, dy_c, dz_c
            dh = ((int(dng["gx"]) * 9187) ^ (int(dng["gz"]) * 4999) ^ 0x4D2F1) & 0x7FFFFFFF
            boss_name = d_boss[dh % len(d_boss)]
            boss_prefab = boss_name if str(boss_name).startswith("npc/") else f"npc/{boss_name}"
            chest_prefab = resolve_chest_prefab(d_biome, tier=tier, is_recipe=is_recipe_dng)

            boss_eid = self.alloc_eid() if not is_cleared else 0
            poi_eid = 0
            if comp40_is_intl():
                poi_eid = self.alloc_eid()
                poi_ent = LiveEntity(
                    poi_eid, "dungeon_poi", d_id, dkey,
                    bx_c, by_c + 1.0, bz_c, {}, max_hp=999999, ground_y=by_c + 1.0,
                    dungeon_id=d_id, poi_eid=poi_eid, dungeon_tier=tier, biome=d_biome,
                )
                self.active_entities[poi_eid] = poi_ent
                new_spawns.append((
                    poi_ent,
                    build_dungeon_poi_spawn_msg(
                        poi_eid, dng, boss_prefab, chest_prefab, cleared=is_cleared, boss_eid=boss_eid,
                    ),
                ))

            tier_scale = 1.45 if tier >= 3 else 1.0
            n_std = 2 if tier >= 3 else 1
            boss_affs: list[str] = []
            b_low = str(boss_name).lower()
            if "spikewalker" in b_low:
                boss_affs.append("titan_spike")
            elif "hydra" in b_low:
                boss_affs.append("titan_hydra")
            elif "dreadnought" in b_low:
                boss_affs.append("titan_dread")
            for a_i in range(n_std):
                cand_a = _STD_BOSS_AFFIXES[((dh >> (10 + a_i * 4)) + a_i) % len(_STD_BOSS_AFFIXES)]
                if cand_a not in boss_affs:
                    boss_affs.append(cand_a)
            if not is_cleared and float(by_c) > 4.0:
                _spawn_one_mob(
                    boss_name, bx_c, by_c, bz_c, ("dngboss", d_id), dh,
                    hp_scale=tier_scale, is_boss=True, dungeon_id=d_id, poi_eid=poi_eid,
                    dungeon_tier=tier, biome=d_biome, affixes=tuple(boss_affs),
                    eid_override=boss_eid,
                )

                # Mini-Bosses on upper/basement dungeon wings (up to 2)
                for mb_i, mbp in enumerate((dng.get("miniboss_positions") or ())[:2]):
                    if float(mbp[1]) <= 4.0:
                        continue
                    mb_name = d_elite[(dh >> (5 + mb_i * 4)) % len(d_elite)]
                    _spawn_one_mob(
                        mb_name, float(mbp[0]), float(mbp[1]), float(mbp[2]),
                        ("dngminiboss", d_id, mb_i), dh ^ (0x2468 * (mb_i + 1)),
                        hp_scale=1.65, is_boss=False, dungeon_id=d_id, dungeon_tier=tier,
                        biome=d_biome,
                    )

                # Dungeon minion guards (multi-floor positions from structure metadata, fallback to flanking offsets)
                guard_pool = d_ground + d_elite
                g_list = list((dng.get("guard_positions") or ())[:4])
                if not g_list:
                    for gx_off, gz_off in ((-4.0, 4.0), (4.0, -4.0)):
                        gm_x, gm_z = dx_c + gx_off, dz_c + gz_off
                        gm_y = dy_c
                        if has_walk:
                            gspot = terrain_gen.find_walkable_spot(gm_x, gm_z, max_radius=4, min_y=min_ground_y, avoid_obstacles=True)
                            if gspot is not None:
                                gm_x, gm_y, gm_z = gspot
                        if float(gm_y) > 4.0:
                            g_list.append((gm_x, gm_y, gm_z))
                for g_i, gpos in enumerate(g_list):
                    if float(gpos[1]) <= 4.0:
                        continue
                    g_name = guard_pool[(dh >> (3 + g_i * 4)) % len(guard_pool)]
                    _spawn_one_mob(
                        g_name, float(gpos[0]), float(gpos[1]), float(gpos[2]),
                        ("dngguard", d_id, g_i), dh ^ (0x1357 * (g_i + 1)),
                        hp_scale=1.15, is_boss=False, dungeon_id=d_id, dungeon_tier=tier,
                        biome=d_biome,
                    )

                # Dungeon traps (flamethrowers placed inside halls/basements, up to 3)
                for t_i, tpos in enumerate((dng.get("trap_positions") or ())[:3]):
                    teid = self.alloc_eid()
                    tx, ty_f, tz = float(tpos[0]), float(tpos[1]) + 1.0, float(tpos[2])
                    tent = LiveEntity(
                        teid, "trap", "trap_flamethrower", ("dngtrap", d_id, t_i),
                        tx, ty_f, tz, {}, max_hp=999999, ground_y=ty_f,
                        dungeon_id=d_id, dungeon_tier=tier, biome=d_biome,
                    )
                    self.active_entities[teid] = tent
                    new_spawns.append((
                        tent,
                        build_ability_vfx_spawn_msg(
                            teid, "abilities/environment/trap_flamethrower", tx, ty_f, tz, mode="trap"
                        ),
                    ))

        # 3. Populate nearby 38x38 outdoor macro cells (NEVER spawn unguarded wild chests)
        cs = 38
        gx_min = math.floor((px - r_spawn) / cs)
        gx_max = math.floor((px + r_spawn) / cs)
        gz_min = math.floor((pz - r_spawn) / cs)
        gz_max = math.floor((pz + r_spawn) / cs)
        eff_safe_r = safe_radius if biome_key in ("hub_outer", "club") else max(float(safe_radius), 32.0)
        wild_mob_cnt = sum(1 for e in self.active_entities.values() if e.kind == "mob" and not e.dungeon_id)

        def _inside_any_dungeon(wx_v: float, wz_v: float) -> bool:
            for dng in nearby_dungeons:
                rx_b = int(dng.get("rx", dng.get("radius", 9))) + 4
                rz_b = int(dng.get("rz", dng.get("radius", 9))) + 4
                if abs(wx_v - dng["cx"]) <= rx_b and abs(wz_v - dng["cz"]) <= rz_b:
                    return True
            return False

        for gx in range(gx_min, gx_max + 1):
            for gz in range(gz_min, gz_max + 1):
                if wild_mob_cnt >= 28:
                    break
                ckey = ("mobcell", gx, gz)
                if ckey in self.spawned_cells:
                    continue
                hval = ((gx * 73856093) ^ (gz * 19349663) ^ 0x5A17C3) & 0x7FFFFFFF
                mx = gx * cs + 7.0 + (hval % 24)
                mz = gz * cs + 7.0 + ((hval >> 7) % 24)
                if math.hypot(mx - px, mz - pz) > r_spawn:
                    continue
                self.spawned_cells.add(ckey)
                if math.hypot(mx - spawn_x, mz - spawn_z) < eff_safe_r:
                    continue
                if _inside_any_dungeon(mx, mz):
                    continue
                if (hval % 9) >= 4:
                    continue

                eff_min_y = min_ground_y
                if has_walk:
                    spot = terrain_gen.find_walkable_spot(mx, mz, max_radius=8, min_y=eff_min_y, avoid_obstacles=True)
                    if spot is None:
                        continue
                    mx, fy, mz = spot
                    gy = int(round(fy))
                    _, temp, _ = terrain_gen.height_at(int(math.floor(mx)), int(math.floor(mz)))
                else:
                    gy, temp, _ = terrain_gen.height_at(int(math.floor(mx)), int(math.floor(mz)))
                    if gy <= eff_min_y:
                        continue

                if gy <= 4:
                    continue
                if hasattr(terrain_gen, "surface_info_at"):
                    s_chk = terrain_gen.surface_info_at(int(math.floor(mx)), int(math.floor(mz)))
                    if int(s_chk.get("y", 0)) <= 4 or not bool(s_chk.get("walkable", True)):
                        continue
                if math.hypot(mx - spawn_x, mz - spawn_z) < eff_safe_r or _inside_any_dungeon(mx, mz) or _is_excluded(mx, mz):
                    continue
                if not _is_cap(mx, mz):
                    if gy <= sea + 1:
                        continue
                    hs_nbr = [terrain_gen.height_at(int(math.floor(mx)) + dx_s, int(math.floor(mz)) + dz_s)[0] for dx_s, dz_s in ((-2, 0), (2, 0), (0, -2), (0, 2))]
                    if hs_nbr and (max(hs_nbr) - min(hs_nbr)) > 4:
                        continue

                local_b = terrain_gen.effective_biome_at(int(math.floor(mx)), int(math.floor(mz))) if has_eff_biome else biome_key
                m_ground, m_flyer, m_elite, _, _ = _pools_for(local_b)

                # Select species matching elevation & local climate habitat
                is_high_ridge = (gy >= sea + 16)
                is_elite_cell = False
                if local_b == "highlands" and temp < -0.18:
                    cold_pool = ("spider_crystal", "golem_ice", "dragon_ice")
                    mob_name = cold_pool[(hval >> 15) % len(cold_pool)]
                elif is_high_ridge:
                    pool_hi = m_elite + m_flyer
                    mob_name = pool_hi[(hval >> 11) % len(pool_hi)]
                    is_elite_cell = True
                elif ((hval >> 9) & 3) == 0:
                    mob_name = m_flyer[(hval >> 11) % len(m_flyer)]
                else:
                    mob_name = m_ground[(hval >> 11) % len(m_ground)]

                spawned_m = _spawn_one_mob(
                    mob_name, mx, gy, mz, ("mobcell_elite" if is_elite_cell else "mobcell", gx, gz),
                    hval, hp_scale=1.25 if is_high_ridge else 1.0, biome=local_b,
                )
                if spawned_m is None:
                    continue
                wild_mob_cnt += 1

                # Natural packmate / flyer escort on clearings & ridges (capped for clean spacing)
                if wild_mob_cnt < 26 and ((hval >> 5) % 5 == 0) and has_walk:
                    p_off_x = 3.8 if ((hval >> 4) & 1) == 0 else -3.8
                    p_off_z = 3.5 if ((hval >> 6) & 1) == 0 else -3.5
                    pspot = terrain_gen.find_walkable_spot(
                        mx + p_off_x, mz + p_off_z, max_radius=4, min_y=min_ground_y, avoid_obstacles=True,
                    )
                    if pspot is not None and not _inside_any_dungeon(pspot[0], pspot[2]):
                        px2, fy2, pz2 = pspot
                        mate_ok = float(fy2) > 4.0
                        if mate_ok and hasattr(terrain_gen, "surface_info_at"):
                            s_pk = terrain_gen.surface_info_at(int(math.floor(px2)), int(math.floor(pz2)))
                            if int(s_pk.get("y", 0)) <= 4 or not bool(s_pk.get("walkable", True)):
                                mate_ok = False
                        if mate_ok:
                            mate_pool = m_flyer if is_high_ridge else m_ground
                            mate_name = mate_pool[(hval >> 17) % len(mate_pool)]
                            if _spawn_one_mob(
                                mate_name, px2, fy2, pz2, ("mobpack", gx, gz),
                                hval ^ 0x9E37, hp_scale=0.95, biome=local_b,
                            ) is not None:
                                wild_mob_cnt += 1

        # 4. Populate nearby 16x16 Cornerstone plots with official prefab_id=39 signposts
        if biome_key not in ("hub_outer", "club", "shadow") and hasattr(terrain_gen, "get_cornerstones_near"):
            for cs_x, cs_y, cs_z in terrain_gen.get_cornerstones_near(px, pz, radius=r_spawn + 24.0):
                if _is_excluded(float(cs_x), float(cs_z)) or cs_y <= sea + 2:
                    continue
                cs_key = ("cornerstone", cs_x, cs_z)
                if cs_key in self.spawned_cells:
                    continue
                self.spawned_cells.add(cs_key)
                is_mine = bool(
                    self.claimed_cornerstone
                    and self.claimed_cornerstone.get("cx") == cs_x
                    and self.claimed_cornerstone.get("cz") == cs_z
                )
                cs_eid = int(self.claimed_cornerstone["eid"]) if (is_mine and self.claimed_cornerstone.get("eid")) else self.alloc_eid()
                own_eid = int(self.claimed_cornerstone.get("owner_eid", 0)) if is_mine else 0
                own_name = self.player_name if is_mine else ""
                chunk_x = int(cs_x) - 8
                chunk_z = int(cs_z) - 8
                cs_ent = LiveEntity(
                    cs_eid, "cornerstone", "cornerstone", cs_key,
                    float(chunk_x) + 8.0, float(cs_y) + 1.0, float(chunk_z) + 0.2,
                    {}, max_hp=999999, ground_y=float(cs_y) + 1.0, biome=biome_key,
                )
                cs_ent.home_x = float(cs_x)
                cs_ent.home_y = float(cs_y)
                cs_ent.home_z = float(cs_z)
                self.active_entities[cs_eid] = cs_ent
                new_spawns.append((
                    cs_ent,
                    build_cornerstone_spawn_msg(cs_eid, cs_x, cs_y, cs_z, owner_eid=own_eid, owner_name=own_name),
                ))

        return new_spawns, despawns

    def step_ai(
        self,
        now: float,
        px: float,
        pz: float,
        terrain_gen,
        max_updates: int = 12,
        py: float | None = None,
    ):
        """Advance prioritized patrol/chase/ranged-standoff AI + respawns; returns [(eid, pos3, vel3, quat4, yaw, is_moving)]."""
        updates = []
        mob_cands: list[tuple[float, LiveEntity]] = []
        for ent in self.active_entities.values():
            if ent.kind != "mob":
                continue
            is_dng_mob = bool(getattr(ent, "dungeon_id", ""))
            is_flyer = _is_flyer_mob(ent.label)
            if not ent.alive:
                if ent.respawn_at > 0.0 and now >= ent.respawn_at:
                    if is_dng_mob:
                        ent.x = ent.home_x
                        ent.y = ent.home_y
                        ent.ground_y = ent.home_y - (1.2 if is_flyer else 0.0)
                        ent.z = ent.home_z
                    else:
                        ry, _, _ = terrain_gen.height_at(int(math.floor(ent.home_x)), int(math.floor(ent.home_z)))
                        ent.x = ent.home_x
                        ent.ground_y = float(ry) + 1.0
                        ent.y = ent.ground_y + (1.2 if is_flyer else 0.0)
                        ent.z = ent.home_z
                    ent.hp = ent.max_hp
                    ent.alive = True
                    ent.respawn_at = 0.0
                    ent.next_think_t = now + 0.5
                    ent._pending_respawn_msg = True
                    if ent.is_boss and ent.poi_eid:
                        ent._revived_poi_eid = int(ent.poi_eid)
                    if getattr(ent, "dungeon_id", ""):
                        did_rev = str(ent.dungeon_id)
                        if ent.is_boss:
                            self.cleared_dungeons.discard(did_rev)
                            self.dungeon_miniboss_kills.pop(did_rev, None)
                        elif "dngminiboss" in str(ent.cell_key):
                            mb_set = self.dungeon_miniboss_kills.get(did_rev)
                            if mb_set is not None:
                                mb_set.discard(ent.eid)
                continue
            if now < ent.next_think_t:
                continue
            mob_cands.append((math.hypot(ent.x - px, ent.z - pz), ent))

        mob_cands.sort(key=lambda item: item[0])
        for d_player, ent in mob_cands:
            is_dng_mob = bool(getattr(ent, "dungeon_id", ""))
            is_flyer = _is_flyer_mob(ent.label)
            is_ranged = any(rk in str(ent.label).lower() for rk in _RANGED_MOB_KEYWORDS)
            ent.next_think_t = now + (0.35 if d_player <= 26.0 else 1.2 + ((ent.eid % 7) * 0.15))
            dx_p = px - ent.x
            dz_p = pz - ent.z
            aggro_lim = 20.0 if ent.is_boss else 16.0
            vert_ok = True if py is None else (abs(ent.y - float(py)) <= (6.0 if is_ranged else 4.2))
            stop_dist = 9.5 if (is_ranged and not ent.is_boss) else (3.0 if ent.is_boss else 2.2)

            if vert_ok and d_player < aggro_lim:
                ent.yaw = math.atan2(dx_p, dz_p)
                if d_player > stop_dist:
                    spd = 4.5 if ent.is_boss else 4.0
                    vx = (dx_p / max(0.1, d_player)) * spd
                    vz = (dz_p / max(0.1, d_player)) * spd
                elif is_ranged and not ent.is_boss and d_player < 5.0:
                    vx = -(dx_p / max(0.1, d_player)) * 2.6
                    vz = -(dz_p / max(0.1, d_player)) * 2.6
                else:
                    vx, vz = 0.0, 0.0
            else:
                orbit_r = 3.2 if ent.is_boss else (2.8 if is_dng_mob else 4.5)
                ang = (now * 0.45 + (ent.eid % 31)) % (2.0 * math.pi)
                tx = ent.home_x + math.cos(ang) * orbit_r
                tz = ent.home_z + math.sin(ang) * orbit_r
                dx = tx - ent.x
                dz = tz - ent.z
                dist = math.hypot(dx, dz)
                if dist < 0.4:
                    vx, vz = 0.0, 0.0
                else:
                    spd = 1.8
                    vx = (dx / dist) * spd
                    vz = (dz / dist) * spd

            dt_step = 0.35
            nx = ent.x + vx * dt_step
            nz = ent.z + vz * dt_step
            leash_r = 9.0 if ent.is_boss else 8.0
            if (ent.is_boss or is_dng_mob) and math.hypot(nx - ent.home_x, nz - ent.home_z) > leash_r:
                rx = ent.home_x - ent.x
                rz = ent.home_z - ent.z
                rd = max(0.1, math.hypot(rx, rz))
                vx, vz = (rx / rd) * 2.2, (rz / rd) * 2.2
                nx, nz = ent.x + vx * dt_step, ent.z + vz * dt_step
            if is_dng_mob:
                next_y = ent.y
                if hasattr(terrain_gen, "surface_info_at"):
                    sinfo = terrain_gen.surface_info_at(int(math.floor(nx)), int(math.floor(nz)))
                    if is_flyer or sinfo.get("walkable", True):
                        cand_y = float(sinfo["y"]) + 1.0 + (1.2 if is_flyer else 0.0)
                        if abs(cand_y - ent.y) <= 2.5:
                            next_y = cand_y
                ent.x = nx
                ent.z = nz
                ent.y = next_y
                ent.ground_y = next_y - (1.2 if is_flyer else 0.0)
            else:
                if hasattr(terrain_gen, "surface_info_at"):
                    sinfo = terrain_gen.surface_info_at(int(math.floor(nx)), int(math.floor(nz)))
                    ny = int(sinfo["y"])
                    if not is_flyer and not sinfo["walkable"]:
                        nx, nz = ent.x, ent.z
                        ny = int(round(ent.ground_y - 1.0))
                        vx = vz = 0.0
                else:
                    ny, _, _ = terrain_gen.height_at(int(math.floor(nx)), int(math.floor(nz)))
                ent.x = nx
                ent.ground_y = float(ny) + 1.0
                ent.y = ent.ground_y + (1.2 if is_flyer else 0.0)
                ent.z = nz
            ent.vx, ent.vy, ent.vz = vx, 0.0, vz
            is_moving = (abs(vx) + abs(vz)) > 0.08
            anim_changed = (is_moving != bool(ent.prev_moving))
            ent.prev_moving = is_moving
            if is_moving and not (vert_ok and d_player < aggro_lim):
                ent.yaw = math.atan2(vx, vz)
            half = ent.yaw * 0.5
            quat = (0.0, math.sin(half), 0.0, math.cos(half))
            updates.append((ent.eid, (ent.x, ent.y, ent.z), (vx, 0.0, vz), quat, ent.yaw, is_moving, anim_changed))
            if len(updates) >= max_updates:
                break
        return updates

    def step_mob_combat(
        self,
        now: float,
        px: float,
        pz: float,
        attack_range: float = 2.8,
        spawn_x: float = 448.5,
        spawn_z: float = -575.5,
        safe_radius: float = 20.0,
        py: float | None = None,
    ):
        """Return (attacker_mob, dmg, new_hp, died, is_ranged) if a nearby living mob strikes the player."""
        if self.is_dead or now < float(getattr(self, "respawn_invuln_until", 0.0)):
            return None
        if math.hypot(px - spawn_x, pz - spawn_z) < safe_radius:
            return None
        if now - self.last_player_hit_t < 0.75:
            return None
        best_ent = None
        best_d = 1e9
        best_ranged = False
        for ent in self.active_entities.values():
            if ent.kind != "mob" or not ent.alive or now < ent.next_attack_t:
                continue
            is_ranged = any(rk in str(ent.label).lower() for rk in _RANGED_MOB_KEYWORDS)
            if py is not None:
                v_tol = 5.5 if is_ranged else (3.5 if ent.is_boss else 2.6)
                if abs(ent.y - float(py)) > v_tol:
                    continue
            r_hit = 14.0 if is_ranged else (3.8 if ent.is_boss else attack_range)
            d = math.hypot(ent.x - px, ent.z - pz)
            if d <= r_hit and d < best_d:
                best_d = d
                best_ent = ent
                best_ranged = is_ranged
        if best_ent is not None:
            best_ent.next_attack_t = now + (1.2 if best_ent.is_boss else 1.45)
            best_ent.yaw = math.atan2(px - best_ent.x, pz - best_ent.z)
            self.last_player_hit_t = now
            wd = getattr(self, "world_difficulty", None) or {}
            tier_d = 1.25 if (best_ent.is_boss and int(getattr(best_ent, "dungeon_tier", 1) or 1) >= 3) else 1.0
            base_dmg = float(wd.get("boss_atk" if best_ent.is_boss else "mob_atk", 55 if best_ent.is_boss else 28))
            atk_jitter = 0.90 + ((best_ent.eid % 21) / 100.0)
            dmg = max(8, int(base_dmg * tier_d * atk_jitter))
            new_hp, died = self.apply_mob_attack(dmg)
            return best_ent, dmg, new_hp, died, best_ranged
        return None

    def step_boss_affixes(
        self,
        now: float,
        px: float,
        py: float,
        pz: float,
        *,
        spawn_x: float = 448.5,
        spawn_z: float = -575.5,
        safe_radius: float = 20.0,
    ) -> list[dict]:
        """Trigger Boss affix & Shadow Titan signature VFX + AoE hazard attacks in nearby combat."""
        if self.is_dead or now < float(getattr(self, "respawn_invuln_until", 0.0)) or not comp40_is_intl():
            return []
        if math.hypot(px - spawn_x, pz - spawn_z) < safe_radius:
            return []
        events: list[dict] = []
        for ent in list(self.active_entities.values()):
            if ent.kind != "mob" or not ent.alive or not ent.is_boss or not ent.affixes:
                continue
            d_p = math.hypot(ent.x - px, ent.z - pz)
            if d_p > 18.0 or abs(ent.y - py) > 12.0 or now < ent.next_affix_t:
                continue
            a_idx = int(now + ent.eid) % len(ent.affixes)
            a_key = ent.affixes[a_idx]
            spec = BOSS_AFFIX_CATALOG.get(a_key)
            if not spec:
                continue
            ent.next_affix_t = now + float(spec.get("cd", 6.0))
            life = float(spec.get("life", 1.2))
            mode = str(spec.get("mode", "aoe"))
            wt_now = self.current_world_times()[0]
            vfx_msgs: list[bytes] = []
            dx = px - ent.x
            dz = pz - ent.z
            d_hz = max(0.1, math.hypot(dx, dz))
            ux, uz = dx / d_hz, dz / d_hz
            vyaw = math.atan2(ux, uz)

            if mode == "radial_proj":
                cnt = int(spec.get("count", 6))
                spd = float(spec.get("speed", 14.0))
                for i_r in range(cnt):
                    ang = (i_r * 2.0 * math.pi) / cnt + (ent.eid % 5) * 0.2
                    vx_r, vz_r = math.cos(ang) * spd, math.sin(ang) * spd
                    veid = self.alloc_eid()
                    vfx_msgs.append(build_ability_vfx_spawn_msg(
                        veid, str(spec["prefab"]),
                        ent.x + math.cos(ang) * 1.2, ent.y + 0.8, ent.z + math.sin(ang) * 1.2,
                        vx=vx_r, vy=0.0, vz=vz_r, yaw=math.atan2(vx_r, vz_r),
                        owner_eid=ent.eid, mode="projectile", world_time=wt_now, lifetime=life,
                    ))
                    self.register_transient_vfx(veid, life, ent.x + math.cos(ang) * 1.2, ent.y + 0.8, ent.z + math.sin(ang) * 1.2)
            elif mode in ("aimed_proj", "aimed_pool"):
                spd = float(spec.get("speed", 22.0))
                uy = max(-0.35, min(0.35, (py + 0.8 - (ent.y + 1.0)) / d_hz))
                veid = self.alloc_eid()
                vfx_msgs.append(build_ability_vfx_spawn_msg(
                    veid, str(spec["prefab"]),
                    ent.x + ux * 1.2, ent.y + 1.0, ent.z + uz * 1.2,
                    vx=ux * spd, vy=uy * spd, vz=uz * spd, yaw=vyaw,
                    owner_eid=ent.eid, mode="projectile", world_time=wt_now, lifetime=min(1.0, life),
                ))
                self.register_transient_vfx(veid, min(1.0, life), ent.x + ux * 1.2, ent.y + 1.0, ent.z + uz * 1.2)
                if mode == "aimed_pool" and spec.get("pool_prefab"):
                    peid = self.alloc_eid()
                    vfx_msgs.append(build_ability_vfx_spawn_msg(
                        peid, str(spec["pool_prefab"]), px, py, pz,
                        yaw=vyaw, owner_eid=ent.eid, mode="explosion", world_time=wt_now, lifetime=life,
                    ))
                    self.register_transient_vfx(peid, life, px, py, pz)
            else:
                veid = self.alloc_eid()
                vfx_msgs.append(build_ability_vfx_spawn_msg(
                    veid, str(spec["prefab"]), ent.x, ent.y + 0.5, ent.z,
                    yaw=vyaw, owner_eid=ent.eid, mode="explosion", world_time=wt_now, lifetime=life,
                ))
                self.register_transient_vfx(veid, life, ent.x, ent.y + 0.5, ent.z)

            hit_tup = None
            if d_p <= float(spec.get("range", 9.0)) and (now - self.last_player_hit_t) >= 1.5:
                dmg_mult = float((getattr(self, "world_difficulty", None) or {}).get("dmg_mult", 1.0))
                dmg = max(1, int(int(spec.get("dmg", 125)) * 4.5 * dmg_mult))
                new_hp, died = self.apply_mob_attack(dmg)
                self.last_player_hit_t = now
                hit_tup = (ent, dmg, new_hp, died)
            events.append({"boss": ent, "affix": a_key, "vfx_msgs": vfx_msgs, "hit": hit_tup})
        return events

    def get_bag_item_by_slot(self, cid: int, slot_idx: int) -> str | None:
        """Look up synced bag item prefab string at slot index for CID=144 (crafting) or CID=203 (items)."""
        smap = self._synced_bag_slots.get(int(cid)) or {}
        rec = smap.get(int(slot_idx))
        return str(rec[0]) if rec else None

    def start_fishing(
        self,
        now: float,
        origin: tuple[float, float, float],
        bobber_pos: tuple[float, float, float],
        liquid_kind: str,
        pole_prefab: str,
        bobber_eid: int,
    ) -> dict:
        """Cast fishing line, consume 1 lure if available, and schedule fish bite."""
        if (self.inventory_items.get("item/fishing/lure", 0) or 0) > 0:
            self.inventory_items["item/fishing/lure"] -= 1
            if self.inventory_items["item/fishing/lure"] <= 0:
                self.inventory_items.pop("item/fishing/lure", None)
        rng = random.SystemRandom()
        bite_delay = rng.uniform(2.8, 5.0)
        st = {
            "state": "waiting",
            "bobber_eid": int(bobber_eid),
            "x": float(bobber_pos[0]),
            "y": float(bobber_pos[1]),
            "z": float(bobber_pos[2]),
            "origin": (float(origin[0]), float(origin[1]), float(origin[2])),
            "liquid": str(liquid_kind or "water"),
            "pole": str(pole_prefab or "collections/fishing/basic_pole"),
            "cast_at": float(now),
            "bite_at": float(now) + bite_delay,
            "expire_at": float(now) + bite_delay + 5.0,
        }
        self.fishing_state = st
        return dict(st)

    def poll_fishing(self, now: float, cur_x: float, cur_y: float, cur_z: float) -> dict | None:
        """Advance active fishing bobber: trigger bite or cancel if player walked away / missed window."""
        st = self.fishing_state
        if not st:
            return None
        ox, oy, oz = st["origin"]
        if math.hypot(float(cur_x) - ox, float(cur_z) - oz) > 4.5 or abs(float(cur_y) - oy) > 4.0:
            self.fishing_state = None
            return {"event": "cancel_move", **st}
        if st["state"] == "waiting" and float(now) >= float(st["bite_at"]):
            st["state"] = "biting"
            return {"event": "bite", **st}
        if st["state"] == "biting" and float(now) >= float(st["expire_at"]):
            self.fishing_state = None
            return {"event": "missed", **st}
        return None

    def cancel_fishing(self) -> dict | None:
        """Cancel active fishing cast and return previous state for bobber despawn."""
        st = self.fishing_state
        self.fishing_state = None
        return dict(st) if st else None

    def reel_fishing(self, now: float) -> dict:
        """Reel in fishing line; award random Trove fish/loot rewards if currently biting."""
        st = self.fishing_state
        self.fishing_state = None
        if not st:
            return {"caught": False, "reason": "not_fishing"}
        if st.get("state") != "biting":
            return {"caught": False, "reason": "too_early", **st}
        rng = random.SystemRandom()
        rew_scale = max(0.8, min(2.5, float((getattr(self, "world_difficulty", None) or {}).get("reward_mult", 1.0))))
        glim_gain = int(round(rng.randint(140, 460) * rew_scale))
        flux_gain = int(round(rng.randint(100, 320) * rew_scale))
        xp_gain = int(round(rng.randint(120, 260) * min(2.0, max(1.0, rew_scale * 0.8))))
        self.glim += glim_gain
        self.flux += flux_gain
        liq = str(st.get("liquid") or "water").lower()
        cat = liq if liq in ("water", "lava", "chocolate", "plasma") else "water"
        fish_cands: list[tuple[str, int]] = []
        if not comp40_is_intl():
            va2 = load_cn1044_valid_assets()[2]
            cat_fish = [pf for pf in va2 if pf.startswith(f"item/fish/{cat}/")]
            if cat == "water":
                cat_fish.extend(pf for pf in va2 if pf.startswith("item/fish/enchanted/"))
            if cat_fish:
                # Sample up to 6 catches from active liquid biome so fish roll weight matches other loot
                for fpf in rng.sample(cat_fish, k=min(6, len(cat_fish))):
                    fish_cands.append((fpf, 1))
        else:
            fish_cands.append(("item/fishing/boot_ancient", 1))
        pool = tuple(fish_cands) + (
            ("item/fishing/boot", 1),
            ("item/crafting/dragoncoin", rng.randint(2, 5)),
            ("item/crafting/chaoscore", rng.randint(1, 2)),
            ("item/crafting/goldensoul", rng.randint(1, 3)),
            ("item/lootbox/chaoschest_notrade", 1),
        )
        valid_pool = [
            (pf, qty) for pf, qty in pool
            if _is_active_item_valid(pf)
        ] or [("item/crafting/flux", flux_gain)]
        item_pf, item_qty = rng.choice(valid_pool)
        self.inventory_items[item_pf] = self.inventory_items.get(item_pf, 0) + item_qty
        toasts = [
            (_currency_loc_name("glim"), glim_gain),
            (_currency_loc_name("flux"), flux_gain),
            (get_item_loc_name(item_pf), item_qty),
        ]
        return {
            "caught": True,
            "glim": glim_gain,
            "flux": flux_gain,
            "xp": xp_gain,
            "item": (item_pf, item_qty),
            "toasts": toasts,
            **st,
        }

    def open_lootbox(self, box_prefab: str = "") -> dict | None:
        """Open one lootbox/chaos chest/cache from inventory and grant randomized loot + collections."""
        cand = str(box_prefab or "").strip()
        if not cand or cand not in self.inventory_items:
            cand = next(
                (k for k, v in self.inventory_items.items() if "lootbox" in k.lower() and int(v) > 0),
                "",
            )
        if not cand or int(self.inventory_items.get(cand, 0)) <= 0:
            return None
        self.inventory_items[cand] -= 1
        if self.inventory_items[cand] <= 0:
            self.inventory_items.pop(cand, None)
        rng = random.SystemRandom()
        rew_scale = max(0.8, min(2.5, float((getattr(self, "world_difficulty", None) or {}).get("reward_mult", 1.0))))
        flux_gain = int(round(rng.randint(400, 1400) * rew_scale))
        glim_gain = int(round(rng.randint(300, 900) * rew_scale))
        self.flux += flux_gain
        self.glim += glim_gain
        is_intl = comp40_is_intl()
        item_pool = (
            ("item/crafting/chaoscore", rng.randint(2, 6)),
            ("item/crafting/dragoncoin", rng.randint(4, 10)),
            ("item/crafting/goldensoul", rng.randint(2, 5)),
            (
                ("item/crafting/crystalline_core", rng.randint(3, 8))
                if is_intl
                else ("item/crafting/radiantshard", rng.randint(6, 15))
            ),
            ("item/bomb", rng.randint(5, 12)),
            ("item/fishing/lure", rng.randint(5, 15)),
        )
        drops = rng.sample(item_pool, k=2)
        items_out: dict[str, int] = {}
        toasts: list[tuple[str, int]] = [
            (_currency_loc_name("flux"), flux_gain),
        ]
        for dp, dq in drops:
            if _is_active_item_valid(dp):
                self.inventory_items[dp] = self.inventory_items.get(dp, 0) + dq
                items_out[dp] = dq
                toasts.append((get_item_loc_name(dp), dq))
        if not items_out and _is_active_item_valid("item/crafting/chaoscore"):
            fallback_q = rng.randint(2, 5)
            self.inventory_items["item/crafting/chaoscore"] = self.inventory_items.get("item/crafting/chaoscore", 0) + fallback_q
            items_out["item/crafting/chaoscore"] = fallback_q
            toasts.append((get_item_loc_name("item/crafting/chaoscore"), fallback_q))
        unlocked_col = ""
        if rng.random() < 0.35:
            unlocked_set = set(self.unlocked_collections)
            active_cols = get_all_client461_collections() if is_intl else get_all_cn1044_collections()
            all_cols = [
                c for c in active_cols
                if c.startswith(("collections/mount/", "collections/wings/", "collections/pet/", "collections/costume/"))
                and c not in unlocked_set
            ]
            if all_cols:
                unlocked_col = rng.choice(all_cols)
                self.unlocked_collections.append(unlocked_col)
                toasts.append((get_item_loc_name(unlocked_col), 1))
        return {
            "box": cand,
            "flux": flux_gain,
            "glim": glim_gain,
            "items": items_out,
            "collection": unlocked_col,
            "toasts": toasts,
        }

    def deconstruct_items(self, slot_indices: list[int] | None = None, deconstruct_all: bool = False) -> dict:
        """Deconstruct equipment or salvageable bag items into rarity-scaled Flux, Glim, Eyes/Tentacles & style unlocks."""
        flux_gain = 0
        glim_gain = 0
        count = 0
        unlocked_styles: list[str] = []
        extra_mats: dict[str, int] = {}
        old_pr = int(self.power_rank)

        def _salvage_gear(eq: dict) -> None:
            nonlocal flux_gain, glim_gain, count
            tier = max(0, min(len(RARITY_TIERS) - 1, int(eq.get("rarity_tier", 1))))
            stars = max(0, int(eq.get("forge_stars", 0)))
            count += 1
            flux_gain += int(round((45 + tier * 60 + tier * tier * 18) * (1.0 + stars * 0.25)))
            glim_gain += 30 + tier * 35
            is_new_s, _, u_bp = self.unlock_equipment_style(str(eq.get("blueprint") or ""))
            if is_new_s and u_bp:
                unlocked_styles.append(u_bp)
            if tier >= 3 and _is_active_item_valid("item/crafting/eye"):
                eq_eye = 1 + (tier - 3) // 2
                extra_mats["item/crafting/eye"] = extra_mats.get("item/crafting/eye", 0) + eq_eye
            if tier >= 6 and _is_active_item_valid("item/crafting/tentacle"):
                eq_ten = 1 + (tier - 6) // 3
                extra_mats["item/crafting/tentacle"] = extra_mats.get("item/crafting/tentacle", 0) + eq_ten

        if deconstruct_all:
            if self.inventory_equipment:
                for eq_d in list(self.inventory_equipment):
                    _salvage_gear(eq_d)
                self.inventory_equipment.clear()
            for k in list(self.inventory_items.keys()):
                if k.startswith(("item/fishing/boot", "item/fish/")):
                    q = int(self.inventory_items.pop(k, 0) or 0)
                    if q > 0:
                        count += q
                        glim_gain += q * 220
                        flux_gain += q * 65
        else:
            for sl in (slot_indices or ()):
                pf = self.get_bag_item_by_slot(203, int(sl))
                if not pf:
                    continue
                if pf.startswith("eq:"):
                    parts = pf.split(":", 2)
                    uid_t = int(parts[1]) if len(parts) >= 2 and parts[1].isdigit() else 0
                    matched_eq = next((e for e in self.inventory_equipment if int(e.get("uid", 0)) == uid_t), None)
                    if matched_eq is not None:
                        self.inventory_equipment = [e for e in self.inventory_equipment if int(e.get("uid", 0)) != uid_t]
                        _salvage_gear(matched_eq)
                elif pf in self.inventory_items and self.inventory_items[pf] > 0:
                    self.inventory_items[pf] -= 1
                    if self.inventory_items[pf] <= 0:
                        self.inventory_items.pop(pf, None)
                    count += 1
                    flux_gain += 90
                    glim_gain += 65

        if count == 0:
            return {
                "count": 0,
                "flux": 0,
                "glim": 0,
                "unlocked_styles": [],
                "stats_changed": False,
                "toasts": [("[分解台] 背包中暂无可分解的多余装备或鱼类", 1)],
            }

        self.flux += flux_gain
        self.glim += glim_gain
        self.inventory_items["item/crafting/flux"] = self.inventory_items.get("item/crafting/flux", 0) + flux_gain
        for mk, mq in extra_mats.items():
            self.inventory_items[mk] = self.inventory_items.get(mk, 0) + mq
        toasts: list[tuple[str, int]] = [
            (_currency_loc_name("flux"), flux_gain),
            (_currency_loc_name("glim"), glim_gain),
        ]
        for mk, mq in extra_mats.items():
            toasts.append((get_item_loc_name(mk), mq))
        for u_bp in unlocked_styles[:4]:
            toasts.append((f"[解锁样式] {u_bp[:26]} (+2专精点)", 1))
        return {
            "count": count,
            "flux": flux_gain,
            "glim": glim_gain,
            "unlocked_styles": unlocked_styles,
            "stats_changed": (int(self.power_rank) != old_pr),
            "toasts": toasts,
        }

    def forge_upgrade_slot(self, slot_kind: str = "") -> dict:
        """Upgrade stars/rarity of equipped gear using Flux + Q'bthulhu Eyes, updating live PR/HP/ATK."""
        slot_names = {"weapon": "武器", "hat": "帽子", "face": "面部", "ring": "戒指"}
        sk = str(slot_kind or "").strip().lower()
        if sk not in slot_names:
            cands = [
                (
                    int(self.equipped_gear[k].get("rarity_tier", 0)),
                    int(self.equipped_gear[k].get("forge_stars", 0)),
                    int(self.equipped_gear[k].get("pr", 0)),
                    k,
                )
                for k in ("weapon", "hat", "face", "ring")
                if isinstance(self.equipped_gear.get(k), dict)
            ]
            if not cands:
                return {"ok": False, "toasts": [("[锻造提示] 当前未穿戴可锻造装备", 1)]}
            cands.sort()
            sk = cands[0][3]
        g = self.equipped_gear.get(sk)
        if not isinstance(g, dict):
            return {"ok": False, "toasts": [(f"[锻造提示] 暂无已装备的{slot_names[sk]}，可用 /craft ring 获取戒指", 1)]}

        tier = max(0, min(len(RARITY_TIERS) - 1, int(g.get("rarity_tier", 0))))
        stars = max(0, min(5, int(g.get("forge_stars", 0))))
        if tier >= len(RARITY_TIERS) - 1 and stars >= 5:
            return {"ok": False, "toasts": [(f"[锻造满级] {slot_names[sk]} 已达到最高品阶 ★5", 1)]}

        promoting = stars >= 5
        flux_cost = (350 + tier * 280) if promoting else (120 + tier * 160 + stars * 110)
        has_eye = _is_active_item_valid("item/crafting/eye")
        eye_cost = (max(1, tier - 2) if (promoting and tier >= 3) else (max(0, tier - 3) if tier >= 4 else 0)) if has_eye else 0
        have_eye = int(self.inventory_items.get("item/crafting/eye", 0))
        if int(self.flux) < flux_cost or have_eye < eye_cost:
            eye_tip = f" + 魔眼 {eye_cost}(当前{have_eye})" if eye_cost > 0 else ""
            return {
                "ok": False,
                "toasts": [(f"[锻造材料不足] 需要 Flux {flux_cost}(当前{self.flux}){eye_tip}", 1)],
            }

        self._spend_flux(flux_cost)
        if eye_cost > 0:
            rem_e = have_eye - eye_cost
            if rem_e > 0:
                self.inventory_items["item/crafting/eye"] = rem_e
            else:
                self.inventory_items.pop("item/crafting/eye", None)

        old_pr = int(self.power_rank)
        old_max_hp = int(self.max_hp)
        if promoting:
            tier += 1
            stars = 0
            t_name, b_pr, b_hp, b_atk, b_cd = RARITY_TIERS[tier]
            w_pr, w_hp, w_atk, w_cd = _SLOT_STAT_WEIGHTS[sk]
            g["rarity_tier"] = tier
            g["rarity_name"] = t_name
            g["forge_stars"] = 0
            g["pr"] = max(int(g.get("pr", 0) * 1.25), int(round(b_pr * w_pr)))
            g["hp"] = max(int(g.get("hp", 0) * 1.25), int(round(b_hp * w_hp)))
            g["atk"] = max(int(g.get("atk", 0) * 1.25), int(round(b_atk * w_atk)))
            g["crit_dmg"] = max(int(g.get("crit_dmg", 0) + 3), int(round(b_cd * w_cd)))
        else:
            stars += 1
            g["forge_stars"] = stars
            g["pr"] = max(int(g.get("pr", 0)) + 3, int(round(g.get("pr", 0) * 1.12)))
            g["hp"] = max(int(g.get("hp", 0)) + 20, int(round(g.get("hp", 0) * 1.12)))
            g["atk"] = max(int(g.get("atk", 0)) + 5, int(round(g.get("atk", 0) * 1.12)))
            g["crit_dmg"] = int(g.get("crit_dmg", 0)) + 1

        self.recalc_stats()
        self.hp = min(self.max_hp, self.hp + max(0, self.max_hp - old_max_hp))
        r_short = str(g["rarity_name"]).split()[0]
        star_s = "★" + str(stars) if stars > 0 else "进阶突破!"
        msg_t = f"[锻造成功] {slot_names[sk]}->{r_short}{star_s} (PR {old_pr}->{self.power_rank}, -Flux {flux_cost})"
        return {
            "ok": True,
            "slot": sk,
            "old_pr": old_pr,
            "new_pr": int(self.power_rank),
            "rarity": g["rarity_name"],
            "stars": stars,
            "flux_cost": flux_cost,
            "toasts": [(msg_t, 1)],
        }

    def craft_recipe(self, prefab_hint: str, qty: int = 1) -> dict:
        """Execute a workbench or /craft recipe, charging fair Flux and unlocking items, gear, styles or collections."""
        raw = str(prefab_hint or "").strip().strip("/")
        low = raw.lower()
        q = max(1, min(999, int(qty)))
        active_cols = get_all_client461_collections() if comp40_is_intl() else get_all_cn1044_collections()
        unlocked_set = set(self.unlocked_collections)
        rng = random.SystemRandom()

        shorthand_costs = {
            "mount": 600,
            "wings": 800,
            "costume": 700,
            "ally": 500,
            "pet": 500,
            "style": 250,
            "ring": 450,
            "gembox": 350,
            "chaos": 350,
            "bomb": 100,
        }
        if low in shorthand_costs:
            cost = shorthand_costs[low]
            if int(self.flux) < cost:
                return {
                    "ok": False,
                    "target": low,
                    "qty": 0,
                    "is_collection": False,
                    "stats_changed": False,
                    "xp": 0,
                    "toasts": [(f"[打造材料不足] 需要 Flux {cost} (当前 {self.flux})", 1)],
                }
            if low in ("mount", "wings", "ally", "pet", "costume"):
                if low == "mount":
                    cands = [c for c in active_cols if c.startswith("collections/mount/") and c not in unlocked_set]
                elif low == "wings":
                    cands = [c for c in active_cols if c.startswith("collections/wings/") and c not in unlocked_set]
                elif low in ("ally", "pet"):
                    cands = [c for c in active_cols if c.startswith("collections/pet/") and c not in unlocked_set]
                else:
                    cands = [
                        c for c in active_cols
                        if (not c.startswith("collections/")) and (not c.endswith(".blueprint")) and c not in unlocked_set
                    ]
                if not cands:
                    return {
                        "ok": False, "target": low, "qty": 0, "is_collection": False,
                        "stats_changed": False, "xp": 0,
                        "toasts": [(f"[打造提示] 该分类 ({low}) 已全部解锁!", 1)],
                    }
                pick = rng.choice(cands)
                self._spend_flux(cost)
                old_pr = int(self.power_rank)
                self.unlocked_collections.append(pick)
                self.recalc_stats()
                return {
                    "ok": True,
                    "target": pick,
                    "qty": 1,
                    "is_collection": True,
                    "stats_changed": (int(self.power_rank) != old_pr),
                    "xp": 160,
                    "toasts": [(get_item_loc_name(pick), 1), (f"[打造成功] 消耗 Flux {cost} (专精 Lv.{self.mastery_rank})", 1)],
                }
            if low == "style":
                pool_d = _load_461_equipment_loot_pool()
                have_s = set(self.style_unlocks) | unlocked_set
                all_bps = [
                    bp for plist in pool_d.values() for bp, _, _ in plist
                    if bp not in have_s and (comp40_is_intl() or is_cn1044_valid_prefab(bp))
                ]
                if not all_bps:
                    return {
                        "ok": False, "target": "style", "qty": 0, "is_collection": False,
                        "stats_changed": False, "xp": 0,
                        "toasts": [("[打造提示] 装备样式库已全部解锁!", 1)],
                    }
                bp_pick = rng.choice(all_bps)
                self._spend_flux(cost)
                old_pr = int(self.power_rank)
                self.unlock_equipment_style(bp_pick)
                return {
                    "ok": True,
                    "target": bp_pick,
                    "qty": 1,
                    "is_collection": True,
                    "stats_changed": (int(self.power_rank) != old_pr),
                    "xp": 110,
                    "toasts": [(f"[打造新样式] {bp_pick[:28]} (+2专精点, -Flux {cost})", 1)],
                }
            if low == "ring":
                self._spend_flux(cost)
                r_uid = self.alloc_eid()
                r_roll = roll_equipment_for_world(getattr(self, "world_difficulty", None), "ring", r_uid ^ (self.kills * 37), is_miniboss=True)
                ring_meta = {
                    "uid": 0x500000 + (r_uid & 0xFFFFF),
                    "slot_kind": "ring",
                    "blueprint": "",
                    "loc_name": f"{r_roll['rarity_name']} 戒指",
                    **r_roll,
                }
                eq_ok, pr_d, _ = self.try_equip_gear_item(ring_meta, force=False)
                if not eq_ok:
                    self.inventory_equipment.append(ring_meta)
                    self.inventory_equipment = self.inventory_equipment[-40:]
                    msg_r = f"[戒指打造] 获得 {r_roll['rarity_name']} 戒指 (PR {r_roll['pr']}, 已入包)"
                else:
                    msg_r = f"[戒指打造] 装备 {r_roll['rarity_name']} 戒指 (PR+{pr_d}->PR {self.power_rank})"
                return {
                    "ok": True,
                    "target": "ring",
                    "qty": 1,
                    "is_collection": False,
                    "stats_changed": bool(eq_ok),
                    "xp": 140,
                    "toasts": [(msg_r, 1)],
                }
            if low in ("gembox", "chaos"):
                box_pf = (
                    "item/lootbox/chaoschest_notrade"
                    if _is_active_item_valid("item/lootbox/chaoschest_notrade")
                    else ("item/lootbox/chaoschest" if _is_active_item_valid("item/lootbox/chaoschest") else "item/bomb")
                )
                self._spend_flux(cost)
                self.inventory_items[box_pf] = self.inventory_items.get(box_pf, 0) + 1
                return {
                    "ok": True,
                    "target": box_pf,
                    "qty": 1,
                    "is_collection": False,
                    "stats_changed": False,
                    "xp": 100,
                    "toasts": [(get_item_loc_name(box_pf), 1)],
                }
            # low == "bomb"
            self._spend_flux(cost)
            self.inventory_items["item/bomb"] = self.inventory_items.get("item/bomb", 0) + 10
            return {
                "ok": True,
                "target": "item/bomb",
                "qty": 10,
                "is_collection": False,
                "stats_changed": False,
                "xp": 60,
                "toasts": [(get_item_loc_name("item/bomb"), 10)],
            }

        target = raw[len("recipe_"):].replace("_", "/") if raw.startswith("recipe_") else raw
        active_cols_set = set(active_cols)
        is_col = target.startswith("collections/") or (not target.startswith("item/") and target in active_cols_set)
        if not target or (not is_col and not _is_active_item_valid(target)):
            target = "item/bomb"
            is_col = False
        cost_n = 350 if is_col else min(1500, 60 * min(20, q))
        if int(self.flux) < cost_n:
            return {
                "ok": False,
                "target": target,
                "qty": 0,
                "is_collection": False,
                "stats_changed": False,
                "xp": 0,
                "toasts": [(f"[制作材料不足] 需要 Flux {cost_n} (当前 {self.flux})", 1)],
            }
        self._spend_flux(cost_n)
        old_pr_n = int(self.power_rank)
        if is_col:
            if target not in self.unlocked_collections:
                self.unlocked_collections.append(target)
                self.recalc_stats()
        else:
            self.inventory_items[target] = self.inventory_items.get(target, 0) + q
        toasts = [(get_item_loc_name(target), q if not is_col else 1)]
        return {
            "ok": True,
            "target": target,
            "qty": q,
            "is_collection": is_col,
            "stats_changed": (int(self.power_rank) != old_pr_n),
            "xp": 85 * min(5, q),
            "toasts": toasts,
        }

    def collect_respawn_msgs(self, now: float) -> list[tuple[LiveEntity, bytes]]:
        """Emit spawn frames for any mobs revived cleanly inside step_ai."""
        out = []
        for ent in self.active_entities.values():
            if ent.kind == "mob" and ent.alive and getattr(ent, "_pending_respawn_msg", False):
                ent._pending_respawn_msg = False
                out.append((ent, self._spawn_msg_for_entity(ent)))
        return out

    def _make_equipment_drop_entry(
        self,
        x: float,
        ground_y: float,
        z: float,
        lp_eid: int,
        *,
        vx: float = 0.0,
        vy: float = 7.2,
        vz: float = 0.0,
        slot_kind_override: str | None = None,
        is_boss: bool = False,
        is_miniboss: bool = False,
        rarity_boost: int = 0,
    ) -> dict:
        """Create and register one authentic 3D equipment ground loot drop (`prefab_id=46`, `CID=63`)."""
        drop_eid = self.alloc_eid()
        pool = _load_461_equipment_loot_pool()
        sk = slot_kind_override or ("weapon", "hat", "face")[(self.kills + drop_eid) % 3]
        if sk == "weapon":
            cat = CLASS_WEAPON_LOOT_CAT.get(int(self.active_class_id), "weapon_pistol")
            gear_tag = "Gear Weapon " + cat.split("_")[-1].capitalize()
        elif sk == "hat":
            cat = "hat"
            gear_tag = "Gear Hat"
        else:
            cat = "face"
            sk = "face"
            gear_tag = "Gear Face"
        choices = pool.get(cat) or pool.get("hat") or [("equipment_hat_chicken_001.blueprint", "$prefabs_loot_Hat_8_14_name", "$prefabs_loot_Hat_8_14_desc")]
        bp, loc_name, loc_desc = choices[drop_eid % len(choices)]
        item_blob = build_equipment_item_blob(sk, bp, loc_name, loc_desc, gear_tag=gear_tag, uid_int=0)
        spawn_y = float(ground_y) + 0.35
        land_x = float(x) + float(vx) * 0.55
        land_z = float(z) + float(vz) * 0.55
        spawn_msg = build_ground_equipment_drop_spawn_msg(
            drop_eid, lp_eid, item_blob, x, spawn_y, z, vx=vx, vy=vy, vz=vz
        )
        lent = LiveEntity(
            drop_eid, "loot", bp, ("loot", drop_eid),
            land_x, float(ground_y), land_z, {}, max_hp=1, ground_y=float(ground_y),
        )
        self.active_entities[drop_eid] = lent
        rolled = roll_equipment_for_world(
            getattr(self, "world_difficulty", None),
            sk,
            drop_eid ^ (self.kills * 97),
            is_boss=is_boss,
            is_miniboss=is_miniboss,
            rarity_boost=rarity_boost,
        )
        equip_meta = {
            "uid": 0x500000 + (drop_eid & 0xFFFFF),
            "slot_kind": sk,
            "blueprint": bp,
            "loc_name": loc_name,
            "loc_desc": loc_desc,
            "gear_tag": gear_tag,
            **rolled,
        }
        drop_rec = {
            "eid": drop_eid,
            "is_equipment": True,
            "is_chest": False,
            "flux": 0,
            "glim": 0,
            "xp": 0,
            "item_prefab": loc_name,
            "bag_item_key": "",
            "bag_qty": 1,
            "name": bp,
            "equip_meta": equip_meta,
            "x": land_x,
            "y": float(ground_y),
            "z": land_z,
            "spawn_pos": (float(x), spawn_y, float(z)),
            "settle_at": time.time() + 0.55,
            "settled": False,
            "spawn_msg": spawn_msg,
        }
        self.loot_drops[drop_eid] = drop_rec
        return drop_rec

    def step_loot_drops(self, now: float) -> list[tuple[int, bytes]]:
        """Send official CID=23 velocity-zero settle delta once dropped gear finishes bouncing."""
        out: list[tuple[int, bytes]] = []
        for eid, d in list(self.loot_drops.items()):
            if not d.get("is_equipment") or d.get("settled"):
                continue
            if now >= float(d.get("settle_at", 0.0)):
                d["settled"] = True
                out.append((0x0C814638, build_loot_settle_cid23_delta(eid)))
        return out

    def ensure_hub_cornerstones(self, terrain_gen) -> list[tuple[LiveEntity, bytes]]:
        """Populate grounded Cornerstone plots around the Sanctuary Hub matching exact captured poses."""
        out: list[tuple[LiveEntity, bytes]] = []
        for chunk_x, def_y, chunk_z, facing in HUB_LIVE_CORNERSTONE_PLOTS:
            cs_x = int(chunk_x) + 8
            cs_z = int(chunk_z) + 8
            cs_key = ("hub_cornerstone", cs_x, cs_z)
            if cs_key in self.spawned_cells:
                continue
            self.spawned_cells.add(cs_key)
            cs_y = int(def_y)
            if terrain_gen is not None and hasattr(terrain_gen, "height_at"):
                try:
                    gy, _, _ = terrain_gen.height_at(cs_x, cs_z)
                    if 76 <= int(gy) <= 120:
                        cs_y = int(gy)
                except Exception:
                    pass
            is_mine = bool(
                self.claimed_cornerstone
                and self.claimed_cornerstone.get("cx") == cs_x
                and self.claimed_cornerstone.get("cz") == cs_z
            )
            cs_eid = int(self.claimed_cornerstone["eid"]) if (is_mine and self.claimed_cornerstone.get("eid")) else self.alloc_eid()
            own_eid = int(self.claimed_cornerstone.get("owner_eid", 0)) if is_mine else 0
            own_name = self.player_name if is_mine else ""
            px, py, pz, _ = _cornerstone_sign_pose(chunk_x, cs_y, chunk_z, facing)
            cs_ent = LiveEntity(
                cs_eid, "cornerstone", "cornerstone", cs_key,
                px, py, pz,
                {"facing": int(facing)}, max_hp=999999, ground_y=py, biome="hub_outer",
            )
            cs_ent.home_x = float(cs_x)
            cs_ent.home_y = float(cs_y)
            cs_ent.home_z = float(cs_z)
            self.active_entities[cs_eid] = cs_ent
            out.append((
                cs_ent,
                build_cornerstone_spawn_msg(
                    cs_eid, cs_x, cs_y, cs_z,
                    owner_eid=own_eid, owner_name=own_name, facing=facing,
                ),
            ))
        return out

    def ensure_hub_cn1044_portals(self, terrain_gen) -> list[tuple[LiveEntity, bytes]]:
        """Spawn CN 1.0.1044 native grounded portals across all worlds on the Hub plaza."""
        out: list[tuple[LiveEntity, bytes]] = []
        has_surf = hasattr(terrain_gen, "surface_info_at")
        for px_f, pz_f, prefab_path, _dest_port in CN1044_HUB_PORTAL_SPECS:
            key = ("hub_portal", prefab_path)
            if key in self.spawned_cells:
                continue
            self.spawned_cells.add(key)
            if not is_cn1044_valid_prefab(prefab_path):
                continue
            ix, iz = int(math.floor(px_f)), int(math.floor(pz_f))
            py_f = 86.0
            if has_surf:
                try:
                    si = terrain_gen.surface_info_at(ix, iz)
                    gy = int(si.get("y", 85))
                    if 68 <= gy <= 120:
                        py_f = float(gy) + 1.0
                except Exception:
                    pass
            peid = self.alloc_eid()
            yaw = math.atan2(67.5 - px_f, 64.5 - pz_f)
            pkt = build_cn1044_portal_spawn_msg(peid, prefab_path, px_f, py_f, pz_f, yaw=yaw)
            if not pkt:
                continue
            pent = LiveEntity(
                peid, "portal", prefab_path, key,
                px_f, py_f, pz_f, {"dest_port": _dest_port},
                max_hp=999999, ground_y=py_f, biome="hub_outer",
            )
            pent.yaw = yaw
            self.active_entities[peid] = pent
            out.append((pent, pkt))
        return out

    def claim_cornerstone(self, cs_ent: LiveEntity, lp_eid: int) -> dict:
        """Claim a 16x16 cornerstone plot: compute clear/place voxels, official deltas & starter interior fixtures."""
        cs_x = int(round(cs_ent.home_x))
        cs_y = int(round(cs_ent.home_y))
        cs_z = int(round(cs_ent.home_z))
        chunk_x = cs_x - 8
        chunk_z = cs_z - 8
        facing = int((cs_ent.template_dict or {}).get("facing", 0))
        deltas: list[bytes] = []
        clear_voxels: list[tuple[int, int, int, int, int, int]] = []

        old_cs = self.claimed_cornerstone
        if old_cs and (old_cs.get("cx") != cs_x or old_cs.get("cz") != cs_z):
            old_eid = int(old_cs.get("eid", 0))
            old_cx = int(old_cs.get("chunk_x", 0))
            old_y = int(old_cs.get("cy", cs_y))
            old_cz = int(old_cs.get("chunk_z", 0))
            old_facing = int(old_cs.get("facing", 0))
            for rvx, rvy, rvz, *_ in (self.cornerstone_blueprint_voxels or default_cornerstone_house_voxels()):
                if rvy >= 1:
                    clear_voxels.append((old_cx + rvx, old_y + rvy, old_cz + rvz, 0, 0, 0))
            if old_eid and old_eid in self.active_entities:
                deltas.extend(build_cornerstone_claim_deltas(
                    old_eid, 0, "", old_cx, old_y, old_cz, claimed=False, facing=old_facing,
                ))

        rel_vox = sanitize_cornerstone_voxels(self.cornerstone_blueprint_voxels) if self.cornerstone_blueprint_voxels else default_cornerstone_house_voxels()
        self.cornerstone_blueprint_voxels = [[int(a), int(b), int(c), int(d), int(e), int(f)] for (a, b, c, d, e, f) in rel_vox]
        place_voxels = [
            (chunk_x + int(row[0]), cs_y + int(row[1]), chunk_z + int(row[2]), int(row[3]), int(row[4]), int(row[5]) if len(row) > 5 else 0)
            for row in rel_vox
        ]

        self.claimed_cornerstone = {
            "eid": int(cs_ent.eid),
            "cx": cs_x,
            "cy": cs_y,
            "cz": cs_z,
            "chunk_x": chunk_x,
            "chunk_z": chunk_z,
            "facing": facing,
            "owner_eid": int(lp_eid),
        }
        deltas.extend(build_cornerstone_claim_deltas(
            cs_ent.eid, lp_eid, self.player_name, chunk_x, cs_y, chunk_z, claimed=True, facing=facing,
        ))

        old_fixtures = list(self._cornerstone_fixture_eids)
        for feid, _, _, _ in old_fixtures:
            self.active_entities.pop(feid, None)
        self._cornerstone_fixture_eids.clear()

        fixture_spawns: list[tuple[LiveEntity, bytes]] = []
        fixture_specs = [
            ("placeable/chest_personal_basic_interactive", 4.5, 2.0, 10.5),
            ("placeable/crafting/deconstructor_interactive", 11.5, 2.0, 10.5),
            ("placeable/refiller_healthflask_interactive", 4.5, 2.0, 6.5),
            ("placeable/crafting/workbench_biome_permafrost_interactive", 11.5, 2.0, 6.5),
        ]
        if comp40_is_intl():
            fixture_specs.append(("placeable/armorforge_interactive", 8.0, 2.0, 10.5))
        props_by_lbl = {str(p.get("label") or ""): p for p in self.templates.archetypes.get("outpost_props", [])}
        for flbl, fx_rel, fy_rel, fz_rel in fixture_specs:
            prop = props_by_lbl.get(flbl)
            if not prop:
                continue
            feid = self.alloc_eid()
            fx = float(chunk_x) + fx_rel
            fy = float(cs_y) + fy_rel
            fz = float(chunk_z) + fz_rel
            fent = LiveEntity(
                feid, "cornerstone_fixture", flbl, ("cs_fix", cs_ent.eid, flbl),
                fx, fy, fz, prop, max_hp=999999, ground_y=fy,
            )
            self.active_entities[feid] = fent
            self._cornerstone_fixture_eids.append((feid, fx, fy, fz))
            fixture_spawns.append((fent, self._spawn_msg_for_entity(fent)))

        return {
            "claim_deltas": deltas,
            "clear_voxels": clear_voxels,
            "place_voxels": place_voxels,
            "fixture_spawns": fixture_spawns,
            "old_fixtures": old_fixtures,
            "chunk_x": chunk_x,
            "cs_y": cs_y,
            "chunk_z": chunk_z,
        }

    @staticmethod
    def _filter_bag_pool_for_client(raw_pool) -> tuple[str, ...]:
        pool = tuple(raw_pool or ("item/crafting/warpseed",))
        if comp40_is_intl():
            return pool
        filtered = tuple(k for k in pool if _is_active_item_valid(str(k)))
        if filtered:
            return filtered
        cn_fb = tuple(
            k for k in ("item/crafting/radiantshard", "item/crafting/goldensoul", "item/crafting/chaoscore", "item/crafting/ore_common")
            if _is_active_item_valid(k)
        )
        return cn_fb or ("item/crafting/flux",)

    def resolve_mob_kill(self, best: LiveEntity, lp_eid: int = 0, biome_key: str = "highlands") -> dict:
        """Apply authentic Trove loot rules: wild mobs direct-to-bag + ground gear (no chest); bosses spawn dungeon chest."""
        eff_biome = str(getattr(best, "biome", "") or "")
        if not eff_biome and getattr(best, "dungeon_id", ""):
            d_pre = str(best.dungeon_id).split("_")[0]
            if d_pre in BIOME_MOB_PROFILES:
                eff_biome = d_pre
        if eff_biome not in BIOME_MOB_PROFILES:
            eff_biome = biome_key
        prof = BIOME_MOB_PROFILES.get(eff_biome, BIOME_MOB_PROFILES["highlands"])
        is_boss = bool(getattr(best, "is_boss", False))
        bag_pool = self._filter_bag_pool_for_client(prof.get("bag_items"))
        seed_id = best.eid ^ (self.kills * 131)
        bag_key = bag_pool[seed_id % len(bag_pool)]
        bag_qty = (3 + (seed_id % 4)) if is_boss else (1 + (seed_id % 3))
        if "lootbox/" in bag_key:
            bag_qty = 1
        fl_lo, fl_hi = prof.get("flux", (65, 155))
        gl_lo, gl_hi = prof.get("glim", (140, 320))
        cell_s = str(best.cell_key)
        is_miniboss = ("dngminiboss" in cell_s) and not is_boss
        d_tier = int(getattr(best, "dungeon_tier", 1) or 1)
        wd = getattr(self, "world_difficulty", None) or {}
        flux_v = (fl_hi * 2 + (seed_id % 90)) if is_boss else (fl_lo + (seed_id % max(1, fl_hi - fl_lo)))
        glim_v = (gl_hi * 2 + (seed_id % 120)) if is_boss else (gl_lo + (seed_id % max(1, gl_hi - gl_lo)))
        cubits_v = 60 if is_boss else (30 if is_miniboss else 15)
        did_str = str(getattr(best, "dungeon_id", "") or "")
        mb_cleared = 0
        mb_total = 0
        perfect_3star = False
        if is_boss:
            if d_tier >= 3 and did_str:
                mb_total = self.total_miniboss_count(did_str)
                mb_cleared = len(self.dungeon_miniboss_kills.get(did_str, ()))
                perfect_3star = bool(mb_total == 0 or mb_cleared >= mb_total)
                xp_mult = 1.80 if perfect_3star else 1.45
            else:
                xp_mult = 1.0
            xp_v = max(60, int(float(wd.get("xp_boss", 220)) * xp_mult))
        else:
            xp_base_w = max(25, int(wd.get("xp_mob", 55)))
            xp_v = xp_base_w + (seed_id % max(5, xp_base_w // 4))
            if is_miniboss:
                xp_v = int(xp_v * 1.6)
        if is_miniboss:
            flux_v = int(flux_v * 1.5)
            glim_v = int(glim_v * 1.5)
        rw_mult = float(wd.get("reward_mult", 1.0))
        flux_v = max(1, int(flux_v * rw_mult))
        glim_v = max(1, int(glim_v * rw_mult))
        if is_boss and did_str:
            self.cleared_dungeons.add(did_str)
            self.cleared_dungeons_ever.add(did_str)
            self.recalc_stats()

        # Non-equipment currencies & crafting materials always go straight into bag (no chest required)
        self.flux += flux_v
        self.glim += glim_v
        self.cubits += cubits_v
        self.inventory_items["item/crafting/flux"] = self.inventory_items.get("item/crafting/flux", 0) + flux_v
        self.inventory_items[bag_key] = self.inventory_items.get(bag_key, 0) + bag_qty

        direct_keys: list[str] = ["item/crafting/flux", bag_key]
        direct_toasts: list[tuple[str, int]] = [
            (get_item_loc_name("item/crafting/flux"), flux_v),
            (get_item_loc_name(bag_key), bag_qty),
        ]
        if eff_biome == "geode" and is_boss and len(bag_pool) >= 3:
            extra_keys = [k for k in bag_pool if k != bag_key][:2]
            for e_i, ek in enumerate(extra_keys):
                eq_amt = 2 + ((seed_id + e_i) % 3)
                self.inventory_items[ek] = self.inventory_items.get(ek, 0) + eq_amt
                direct_keys.append(ek)
                direct_toasts.append((get_item_loc_name(ek), eq_amt))

        ground_drops: list[dict] = []
        boss_chest: dict | None = None
        miniboss_chest: dict | None = None
        poi_cleared_eid = 0

        if is_boss:
            # ONLY Dungeon Bosses spawn a Dungeon Treasure Chest & clear POI
            is_recipe_dng = did_str in self._recipe_dungeon_ids
            ctpl = self.templates.get_chest_template(eff_biome, tier=d_tier, is_recipe=is_recipe_dng)
            drop_y = float(best.ground_y)
            if ctpl is not None:
                chest_eid = self.alloc_eid()
                cent = LiveEntity(
                    chest_eid, "chest", ctpl["label"], ("bosschest", best.dungeon_id or chest_eid),
                    best.x, drop_y, best.z, ctpl, max_hp=1, ground_y=drop_y,
                    dungeon_id=best.dungeon_id, poi_eid=best.poi_eid, dungeon_tier=d_tier,
                    biome=eff_biome,
                )
                self.active_entities[chest_eid] = cent
                chest_spawn_msg = self._spawn_msg_for_entity(cent)
                c_bag = bag_pool[(seed_id + 1) % len(bag_pool)]
                if d_tier >= 3:
                    eq_cnt = 5 if perfect_3star else 4
                    c_mult = 6 if perfect_3star else 5
                    c_cub = 200 if perfect_3star else 150
                    c_bag_qty = 1 if "lootbox/" in c_bag else (10 if perfect_3star else 8)
                    r_boost = 1
                    c_name = "三星副本·3/3完美巨型宝箱" if perfect_3star else "三星副本巨型宝箱"
                else:
                    eq_cnt = 2
                    c_mult = 3
                    c_cub = 75
                    c_bag_qty = 1 if "lootbox/" in c_bag else 5
                    r_boost = 0
                    c_name = "配方卷轴宝箱" if is_recipe_dng else "普通地牢宝箱"
                boss_chest = {
                    "eid": chest_eid,
                    "is_chest": True,
                    "is_boss_chest": True,
                    "is_miniboss_chest": False,
                    "is_recipe_chest": is_recipe_dng,
                    "is_equipment": False,
                    "dungeon_tier": d_tier,
                    "rarity_boost": r_boost,
                    "perfect_3star": perfect_3star,
                    "flux": fl_hi * c_mult,
                    "glim": gl_hi * c_mult,
                    "cubits": c_cub,
                    "xp": max(35, int(float(wd.get("xp_boss", 220)) * (0.75 if d_tier >= 3 else 0.5))),
                    "item_prefab": get_item_loc_name(c_bag),
                    "bag_item_key": c_bag,
                    "bag_qty": c_bag_qty,
                    "equip_count": eq_cnt,
                    "name": c_name,
                    "dungeon_id": best.dungeon_id,
                    "biome": eff_biome,
                    "x": best.x,
                    "y": drop_y,
                    "z": best.z,
                    "spawn_msg": chest_spawn_msg,
                }
                self.loot_drops[chest_eid] = boss_chest
            poi_cleared_eid = int(getattr(best, "poi_eid", 0) or 0)
        else:
            if is_miniboss and did_str:
                self.dungeon_miniboss_kills.setdefault(did_str, set()).add(best.eid)
                mb_total = max(2, self.total_miniboss_count(did_str))
                mb_cleared = min(mb_total, len(self.dungeon_miniboss_kills.get(did_str, ())))
                ctpl_mb = self.templates.get_chest_template(eff_biome, tier=1, is_recipe=False)
                drop_y_mb = float(best.ground_y)
                if ctpl_mb is not None:
                    chest_eid_mb = self.alloc_eid()
                    cent_mb = LiveEntity(
                        chest_eid_mb, "chest", ctpl_mb["label"], ("mbchest", f"{did_str}_{best.eid}"),
                        best.x, drop_y_mb, best.z, ctpl_mb, max_hp=1, ground_y=drop_y_mb,
                        dungeon_id=did_str, poi_eid=0, dungeon_tier=1,
                        biome=eff_biome,
                    )
                    self.active_entities[chest_eid_mb] = cent_mb
                    c_bag_mb = bag_pool[(seed_id + 2) % len(bag_pool)]
                    miniboss_chest = {
                        "eid": chest_eid_mb,
                        "is_chest": True,
                        "is_boss_chest": False,
                        "is_miniboss_chest": True,
                        "is_recipe_chest": False,
                        "is_equipment": False,
                        "dungeon_tier": 1,
                        "rarity_boost": 0,
                        "perfect_3star": False,
                        "flux": int(fl_hi * 1.5),
                        "glim": int(gl_hi * 1.5),
                        "cubits": 40,
                        "xp": max(30, int(float(wd.get("xp_mob", 55)) * 0.8)),
                        "item_prefab": get_item_loc_name(c_bag_mb),
                        "bag_item_key": c_bag_mb,
                        "bag_qty": 1 if "lootbox/" in c_bag_mb else 3,
                        "equip_count": 1,
                        "name": "三星副Boss翼殿宝箱",
                        "dungeon_id": did_str,
                        "biome": eff_biome,
                        "x": best.x,
                        "y": drop_y_mb,
                        "z": best.z,
                        "spawn_msg": self._spawn_msg_for_entity(cent_mb),
                    }
                    self.loot_drops[chest_eid_mb] = miniboss_chest
            # Wild mobs, minibosses & dungeon guards drop 3D equipment ground item
            should_drop_eq = (
                (self.kills <= 1)
                or (self.kills % 2 == 1)
                or ("elite" in cell_s)
                or ("dngguard" in cell_s)
                or is_miniboss
            )
            if should_drop_eq:
                ang = ((seed_id % 360) * math.pi) / 180.0
                eq_drop = self._make_equipment_drop_entry(
                    best.x, float(best.ground_y), best.z, lp_eid,
                    vx=math.cos(ang) * 3.2, vy=7.2, vz=math.sin(ang) * 3.2,
                    is_miniboss=is_miniboss,
                )
                ground_drops.append(eq_drop)

        return {
            "mob_eid": best.eid,
            "is_boss": is_boss,
            "is_miniboss": is_miniboss,
            "dungeon_tier": d_tier,
            "mb_cleared": mb_cleared,
            "mb_total": mb_total,
            "perfect_3star": perfect_3star,
            "xp": xp_v,
            "flux": flux_v,
            "glim": glim_v,
            "cubits": cubits_v,
            "direct_bag_keys": direct_keys,
            "direct_toasts": direct_toasts,
            "ground_drops": ground_drops,
            "boss_chest": boss_chest,
            "miniboss_chest": miniboss_chest,
            "poi_cleared_eid": poi_cleared_eid,
            "dungeon_id": did_str,
        }

    def open_boss_chest(self, chest_eid: int, lp_eid: int = 0, biome_key: str = "highlands") -> dict | None:
        """Break/open a Dungeon Boss Treasure Chest, crediting rich mats + spawning 2-3 equipment ground drops."""
        lid = int(chest_eid)
        drop = self.loot_drops.pop(lid, None)
        cent = self.active_entities.pop(lid, None)
        if drop is None and cent is None:
            return None
        eff_biome = str((drop or {}).get("biome") or getattr(cent, "biome", "") or biome_key)
        if eff_biome not in BIOME_MOB_PROFILES:
            eff_biome = biome_key
        prof = BIOME_MOB_PROFILES.get(eff_biome, BIOME_MOB_PROFILES["highlands"])
        bag_pool = self._filter_bag_pool_for_client(prof.get("bag_items"))
        cx = float((drop or {}).get("x", getattr(cent, "x", 0.0)))
        cy = float((drop or {}).get("y", getattr(cent, "ground_y", 97.0)))
        cz = float((drop or {}).get("z", getattr(cent, "z", 0.0)))
        flux_v = int((drop or {}).get("flux", 360))
        glim_v = int((drop or {}).get("glim", 420))
        cubits_v = int((drop or {}).get("cubits", 75))
        xp_v = int((drop or {}).get("xp", 110))
        bag_key = str((drop or {}).get("bag_item_key") or bag_pool[0])
        if not comp40_is_intl() and not is_cn1044_valid_prefab(bag_key):
            bag_key = bag_pool[0]
        is_mb_chest = bool((drop or {}).get("is_miniboss_chest"))
        d_tier_c = int((drop or {}).get("dungeon_tier", getattr(cent, "dungeon_tier", 1)) or 1)
        perfect_3 = bool((drop or {}).get("perfect_3star", False))
        r_boost = int((drop or {}).get("rarity_boost", 1 if (not is_mb_chest and d_tier_c >= 3) else 0))
        bag_qty = max(1, int((drop or {}).get("bag_qty", 4)))
        eq_count = max(1, min(5, int((drop or {}).get("equip_count", 1 if is_mb_chest else (4 if d_tier_c >= 3 else 2)))))

        self.flux += flux_v
        self.glim += glim_v
        self.cubits += cubits_v
        self.inventory_items["item/crafting/flux"] = self.inventory_items.get("item/crafting/flux", 0) + flux_v
        self.inventory_items[bag_key] = self.inventory_items.get(bag_key, 0) + bag_qty
        direct_toasts: list[tuple[str, int]] = [
            (get_item_loc_name("item/crafting/flux"), flux_v),
            (get_item_loc_name(bag_key), bag_qty),
        ]
        direct_keys = ["item/crafting/flux", bag_key]
        # Bonus boss reward: Chaos Chest strictly on 3-star final boss chests
        bonus_lootbox = (
            "item/lootbox/chaoschest_notrade"
            if _is_active_item_valid("item/lootbox/chaoschest_notrade")
            else ("item/lootbox/chaoschest" if _is_active_item_valid("item/lootbox/chaoschest") else "")
        )
        if not is_mb_chest and d_tier_c >= 3 and bonus_lootbox and bonus_lootbox != bag_key:
            b_q = 3 if perfect_3 else 2
            self.inventory_items[bonus_lootbox] = self.inventory_items.get(bonus_lootbox, 0) + b_q
            direct_keys.append(bonus_lootbox)
            direct_toasts.append((get_item_loc_name(bonus_lootbox), b_q))
        eye_q = 3 if (not is_mb_chest and d_tier_c >= 3) else (1 if not is_mb_chest else 0)
        if eye_q > 0 and _is_active_item_valid("item/crafting/eye"):
            self.inventory_items["item/crafting/eye"] = self.inventory_items.get("item/crafting/eye", 0) + eye_q
            direct_keys.append("item/crafting/eye")
            direct_toasts.append((get_item_loc_name("item/crafting/eye"), eye_q))
        if bool((drop or {}).get("is_recipe_chest")) or str((drop or {}).get("dungeon_id", "")) in self._recipe_dungeon_ids:
            va2_r = load_intl461_valid_assets()[1] if comp40_is_intl() else load_cn1044_valid_assets()[2]
            rec_pool = sorted(p for p in va2_r if str(p).startswith("item/recipe/"))
            if rec_pool:
                rng_r = random.SystemRandom()
                unlearned = [p for p in rec_pool if p not in self.learned_recipes] or rec_pool
                picks_r = rng_r.sample(unlearned, k=min(2, len(unlearned)))
                for r_pf in picks_r:
                    self.inventory_items[r_pf] = self.inventory_items.get(r_pf, 0) + 1
                    if r_pf not in self.learned_recipes:
                        self.learned_recipes.append(r_pf)
                    direct_keys.append(r_pf)
                    direct_toasts.append((get_item_loc_name(r_pf), 1))

        # Fountain-scatter 1..5 glowing 3D equipment drops around chest
        slot_seq = ("weapon", "hat", "face", "ring", "weapon") if eq_count >= 4 else ("weapon", "hat", "face")
        spawned_drops: list[dict] = []
        for idx in range(eq_count):
            ang = (idx * 2.0 * math.pi / eq_count) + 0.35
            eq_drop = self._make_equipment_drop_entry(
                cx + math.cos(ang) * 0.4,
                cy,
                cz + math.sin(ang) * 0.4,
                lp_eid,
                vx=math.cos(ang) * 4.5,
                vy=8.4,
                vz=math.sin(ang) * 4.5,
                slot_kind_override=slot_seq[idx % len(slot_seq)],
                is_boss=(not is_mb_chest),
                is_miniboss=is_mb_chest,
                rarity_boost=r_boost,
            )
            spawned_drops.append(eq_drop)

        return {
            "chest_eid": lid,
            "x": cx,
            "y": cy,
            "z": cz,
            "flux": flux_v,
            "glim": glim_v,
            "cubits": cubits_v,
            "xp": xp_v,
            "direct_bag_keys": direct_keys,
            "direct_toasts": direct_toasts,
            "ground_drops": spawned_drops,
        }

    def spawn_dungeon_exit_portal(
        self,
        boss_ent: LiveEntity,
        terrain_gen,
        spawn_x: float = 448.5,
        spawn_z: float = -575.5,
    ) -> tuple[LiveEntity, bytes] | None:
        """Spawn authentic `lair_portal_01` beside defeated Boss to teleport player cleanly out of dungeon."""
        if boss_ent is None:
            return None
        did = str(getattr(boss_ent, "dungeon_id", "") or "")
        for e in self.active_entities.values():
            if e.kind == "dungeon_exit_portal" and did and str(getattr(e, "dungeon_id", "")) == did:
                return None

        dng_info = None
        if terrain_gen is not None and hasattr(terrain_gen, "get_dungeon_sites_near"):
            try:
                near = terrain_gen.get_dungeon_sites_near(boss_ent.x, boss_ent.z, radius=72.0)
                if did:
                    dng_info = next((d for d in near if str(d.get("dungeon_id", "")) == did), None)
                if dng_info is None and near:
                    dng_info = min(near, key=lambda d: math.hypot(d["cx"] - boss_ent.x, d["cz"] - boss_ent.z))
            except Exception:
                dng_info = None

        if dng_info is not None:
            dcx, dcz = float(dng_info["cx"]) + 0.5, float(dng_info["cz"]) + 0.5
            ext_dist = float(max(int(dng_info.get("rx", 18)), int(dng_info.get("rz", 18)))) + 10.0
        else:
            dcx, dcz = float(boss_ent.x), float(boss_ent.z)
            ext_dist = 24.0
        ang_out = math.atan2(float(spawn_z) - dcz, float(spawn_x) - dcx)
        ex_x = dcx + math.cos(ang_out) * ext_dist
        ex_z = dcz + math.sin(ang_out) * ext_dist
        ex_y = float(boss_ent.ground_y) + 1.0
        if terrain_gen is not None:
            try:
                sea_e = int(terrain_gen.local_sea_level()) if hasattr(terrain_gen, "local_sea_level") else 80
                spot_e = (
                    terrain_gen.find_walkable_spot(ex_x, ex_z, max_radius=12, min_y=max(4, sea_e + 1), avoid_obstacles=True)
                    if hasattr(terrain_gen, "find_walkable_spot")
                    else None
                )
                if spot_e is not None:
                    ex_x, fy_e, ex_z = float(spot_e[0]), float(spot_e[1]), float(spot_e[2])
                    ex_y = fy_e + 1.2
                else:
                    fy_e, _, _ = terrain_gen.height_at(int(math.floor(ex_x)), int(math.floor(ex_z)))
                    ex_y = float(max(sea_e + 2, fy_e)) + 1.2
            except Exception:
                pass

        px_p = float(boss_ent.x) + 2.4
        pz_p = float(boss_ent.z) + 1.6
        py_p = float(boss_ent.ground_y)
        if terrain_gen is not None and hasattr(terrain_gen, "surface_info_at"):
            try:
                si_p = terrain_gen.surface_info_at(int(math.floor(px_p)), int(math.floor(pz_p)))
                sy_p = float(si_p.get("y", py_p - 1.0)) + 1.0
                if abs(sy_p - py_p) <= 3.0 and sy_p > 4.0:
                    py_p = sy_p
            except Exception:
                pass
        peid = self.alloc_eid()
        yaw_p = math.atan2(boss_ent.x - px_p, boss_ent.z - pz_p)
        pkt = build_dungeon_exit_portal_spawn_msg(peid, px_p, py_p, pz_p, ex_x, ex_y, ex_z, yaw=yaw_p)
        if not pkt:
            return None
        pent = LiveEntity(
            peid,
            "dungeon_exit_portal",
            "lair_portal_01",
            ("dng_exit", did or peid),
            px_p,
            py_p,
            pz_p,
            {"dest_pos": (ex_x, ex_y, ex_z), "dungeon_id": did, "expires_at": time.time() + 240.0},
            max_hp=999999,
            ground_y=py_p,
            dungeon_id=did,
            biome=str(getattr(boss_ent, "biome", "") or ""),
        )
        pent.yaw = yaw_p
        self.active_entities[peid] = pent
        return pent, pkt

    def pop_kill_report(self, mob_eid: int) -> dict | None:
        return self._kill_reports.pop(int(mob_eid), None)

    def find_nearest_chest(self, px: float, pz: float, max_range: float = 10.0) -> LiveEntity | None:
        """Return nearest unbroken Dungeon Treasure Chest within `max_range`."""
        best = None
        best_d = float(max_range)
        for ent in self.active_entities.values():
            if ent.kind != "chest":
                continue
            d = math.hypot(ent.x - px, ent.z - pz)
            if d <= best_d:
                best_d = d
                best = ent
        return best

    def alive_miniboss_count(self, dungeon_id: str) -> int:
        did = str(dungeon_id or "")
        if not did:
            return 0
        return sum(
            1 for e in self.active_entities.values()
            if e.kind == "mob" and e.alive and str(getattr(e, "dungeon_id", "")) == did and "dngminiboss" in str(e.cell_key)
        )

    def total_miniboss_count(self, dungeon_id: str) -> int:
        did = str(dungeon_id or "")
        if not did:
            return 0
        return sum(
            1 for e in self.active_entities.values()
            if e.kind == "mob" and str(getattr(e, "dungeon_id", "")) == did and "dngminiboss" in str(e.cell_key)
        )

    def _apply_damage_to_mob(
        self,
        mob: LiveEntity,
        dmg: int,
        biome_key: str = "highlands",
        lp_eid: int = 0,
    ) -> tuple[bool, int | None]:
        """Apply damage to a living mob entity, applying 3-star Boss seal DR and resolving death/drops."""
        mob._last_shield_alive_mb = 0
        mob._last_shield_dr_pct = 0
        eff_dmg = max(1, int(dmg))
        if mob.is_boss and int(getattr(mob, "dungeon_tier", 1) or 1) >= 3 and getattr(mob, "dungeon_id", ""):
            alive_mb = self.alive_miniboss_count(str(mob.dungeon_id))
            if alive_mb > 0:
                dr_mult = max(0.40, 1.0 - 0.30 * alive_mb)
                eff_dmg = max(1, int(round(eff_dmg * dr_mult)))
                mob._last_shield_alive_mb = alive_mb
                mob._last_shield_dr_pct = int(round((1.0 - dr_mult) * 100))
        mob._last_actual_dmg = eff_dmg
        mob.hp -= eff_dmg
        killed = mob.hp <= 0
        loot_eid = None
        if killed:
            mob.hp = 0
            mob.alive = False
            _dng_reset_sec = float(os.environ.get("TROVE_DUNGEON_RESET_SEC", "900"))
            if getattr(mob, "dungeon_id", "") or mob.is_boss:
                mob.respawn_at = time.time() + _dng_reset_sec
            else:
                mob.respawn_at = time.time() + 45.0
            self.kills += 1
            report = self.resolve_mob_kill(mob, lp_eid=lp_eid, biome_key=biome_key)
            self._kill_reports[mob.eid] = report
            if report.get("boss_chest"):
                loot_eid = int(report["boss_chest"]["eid"])
            elif report.get("miniboss_chest"):
                loot_eid = int(report["miniboss_chest"]["eid"])
            elif report.get("ground_drops"):
                loot_eid = int(report["ground_drops"][0]["eid"])
            else:
                loot_eid = 0
        return killed, loot_eid

    def damage_mobs_in_area(
        self,
        px: float,
        py: float,
        pz: float,
        dmg: int,
        *,
        max_range: float = 24.0,
        aoe_radius: float = 6.0,
        max_targets: int = 4,
        prefer_eid: int = 0,
        aim_dir: tuple[float, float, float] | None = None,
        biome_key: str = "highlands",
        lp_eid: int = 0,
        attack_type: str = "ranged",
        origin_pos: tuple[float, float, float] | None = None,
        target_pos: tuple[float, float, float] | None = None,
        v_lim: float | None = None,
    ) -> list[tuple[LiveEntity, bool, int | None]]:
        """Hit primary & splash mobs using realistic melee cone, 3D ranged ray-capsule, self_aoe, or ground_aoe."""
        atype = str(attack_type or "ranged").lower()
        r_max = max(1.0, float(max_range))
        r_aoe = max(1.0, float(aoe_radius))
        cap = max(1, int(max_targets))

        if v_lim is None:
            if atype == "melee":
                v_tol = 7.0
            elif atype == "self_aoe":
                v_tol = 6.5
            elif atype == "ground_aoe":
                v_tol = 7.5
            else:
                v_tol = 8.0
        else:
            v_tol = float(v_lim)

        # Normalize 2D horizontal & full 3D aim direction
        has_aim = False
        hx, hz = 0.0, 1.0
        ax3, ay3, az3 = 0.0, 0.0, 1.0
        if aim_dir is not None and len(aim_dir) >= 3:
            raw_ax, raw_ay, raw_az = float(aim_dir[0]), float(aim_dir[1]), float(aim_dir[2])
            ahl = math.hypot(raw_ax, raw_az)
            if ahl > 1e-3:
                hx, hz = raw_ax / ahl, raw_az / ahl
                has_aim = True
            n3 = math.sqrt(raw_ax * raw_ax + raw_ay * raw_ay + raw_az * raw_az)
            if n3 > 1e-3:
                ax3, ay3, az3 = raw_ax / n3, raw_ay / n3, raw_az / n3
                has_aim = True

        ox, oy, oz = (
            (float(origin_pos[0]), float(origin_pos[1]), float(origin_pos[2]))
            if origin_pos is not None and len(origin_pos) >= 3
            else (px, py + 1.15, pz)
        )

        primary: LiveEntity | None = None
        splash_center: tuple[float, float, float] | None = None
        extras: list[tuple[float, LiveEntity]] = []

        if atype == "self_aoe":
            cands = []
            for ent in self.active_entities.values():
                if ent.kind != "mob" or not ent.alive or abs(ent.y - py) > v_tol:
                    continue
                d = math.hypot(ent.x - px, ent.z - pz)
                if d <= min(r_aoe, r_max + 2.0):
                    cands.append((d, ent))
            cands.sort(key=lambda item: item[0])
            if not cands:
                return []
            primary = cands[0][1]
            extras = cands[1:]
        elif atype == "ground_aoe":
            if target_pos is not None and len(target_pos) >= 3 and math.hypot(float(target_pos[0]) - px, float(target_pos[2]) - pz) <= r_max + 6.0:
                tx, ty, tz = float(target_pos[0]), float(target_pos[1]), float(target_pos[2])
            else:
                step_d = min(12.0, r_max)
                tx, ty, tz = ox + ax3 * step_d, oy + ay3 * step_d, oz + az3 * step_d
            splash_center = (tx, ty, tz)
            cands = []
            for ent in self.active_entities.values():
                if ent.kind != "mob" or not ent.alive or abs(ent.y - ty) > v_tol:
                    continue
                d = math.hypot(ent.x - tx, ent.z - tz)
                if d <= r_aoe:
                    cands.append((d, ent))
            cands.sort(key=lambda item: item[0])
            if not cands:
                return []
            primary = cands[0][1]
            extras = cands[1:]
        elif atype == "melee":
            if prefer_eid:
                cand = self.active_entities.get(int(prefer_eid))
                if cand and cand.kind == "mob" and cand.alive:
                    cand_v_tol = v_tol + (1.5 if cand.is_boss else 0.0)
                    d_c = math.hypot(cand.x - px, cand.z - pz)
                    if abs(cand.y - py) <= cand_v_tol and d_c <= r_max:
                        if not has_aim or d_c <= 3.6 or (((cand.x - px) / d_c) * hx + ((cand.z - pz) / d_c) * hz) >= -0.15:
                            primary = cand
            if primary is None:
                best_score = float("inf")
                for ent in self.active_entities.values():
                    if ent.kind != "mob" or not ent.alive:
                        continue
                    ent_v_tol = v_tol + (1.5 if ent.is_boss else 0.0)
                    if abs(ent.y - py) > ent_v_tol:
                        continue
                    d = math.hypot(ent.x - px, ent.z - pz)
                    if d > r_max:
                        continue
                    if has_aim and d > 3.6:
                        dot = ((ent.x - px) / d) * hx + ((ent.z - pz) / d) * hz
                        if dot < -0.15:
                            continue
                        score = d - dot * 1.2
                    else:
                        score = d
                    if score < best_score:
                        best_score = score
                        primary = ent
            if primary is None and has_aim:
                close_lim = min(r_max, 4.2)
                best_d = float("inf")
                for ent in self.active_entities.values():
                    if ent.kind != "mob" or not ent.alive:
                        continue
                    ent_v_tol = v_tol + (1.5 if ent.is_boss else 0.0)
                    if abs(ent.y - py) > ent_v_tol:
                        continue
                    d = math.hypot(ent.x - px, ent.z - pz)
                    if d <= close_lim and d < best_d:
                        best_d = d
                        primary = ent
            if primary is None:
                return []
            splash_center = (primary.x, primary.y, primary.z)
        else:
            # Ranged 3D ray-capsule intersection along exact aim ray (fallback prefer_eid only if forward)
            best_score = float("inf")
            for ent in self.active_entities.values():
                if ent.kind != "mob" or not ent.alive:
                    continue
                rx = ent.x - ox
                ry = (ent.y + 0.9) - oy
                rz = ent.z - oz
                t = rx * ax3 + ry * ay3 + rz * az3
                if t < -0.5 or t > r_max:
                    continue
                t_c = max(0.0, t)
                perp_sq = max(0.0, (rx * rx + ry * ry + rz * rz) - t_c * t_c)
                perp = math.sqrt(perp_sq)
                max_perp = min(3.2, 1.8 + 0.06 * t_c)
                if perp <= max_perp:
                    score = t_c + 0.35 * perp
                    if score < best_score:
                        best_score = score
                        primary = ent
            if primary is None and prefer_eid:
                cand = self.active_entities.get(int(prefer_eid))
                if cand and cand.kind == "mob" and cand.alive and abs(cand.y - py) <= v_tol:
                    d_c = math.hypot(cand.x - px, cand.z - pz)
                    if d_c <= r_max and (not has_aim or d_c <= 2.5 or (((cand.x - px) / d_c) * hx + ((cand.z - pz) / d_c) * hz) >= 0.0):
                        primary = cand
            if primary is None:
                return []
            splash_center = (primary.x, primary.y, primary.z)

        if cap > 1 and atype in ("melee", "ranged") and splash_center is not None:
            sx_c, sy_c, sz_c = splash_center
            for ent in self.active_entities.values():
                if ent.eid == primary.eid or ent.kind != "mob" or not ent.alive or abs(ent.y - sy_c) > 6.5:
                    continue
                d_pri = math.hypot(ent.x - sx_c, ent.z - sz_c)
                if d_pri <= r_aoe:
                    extras.append((d_pri, ent))
            extras.sort(key=lambda item: item[0])

        targets: list[tuple[LiveEntity, int]] = [(primary, max(1, int(dmg)))]
        splash_dmg = max(1, int(dmg * 0.85))
        for _, ent in extras[: cap - 1]:
            targets.append((ent, splash_dmg))

        results: list[tuple[LiveEntity, bool, int | None]] = []
        for ent, hit_dmg in targets:
            killed, loot_eid = self._apply_damage_to_mob(ent, hit_dmg, biome_key=biome_key, lp_eid=lp_eid)
            results.append((ent, killed, loot_eid))
        return results

    def damage_nearest_mob(
        self,
        px: float,
        pz: float,
        dmg: int,
        max_range: float = 24.0,
        prefer_eid: int = 0,
        biome_key: str = "highlands",
        lp_eid: int = 0,
    ) -> tuple[LiveEntity | None, bool, int | None]:
        """Hit preferred or nearest living mob within max_range; returns (mob, killed, primary_drop_eid)."""
        best = None
        if prefer_eid:
            cand = self.active_entities.get(int(prefer_eid))
            if cand and cand.kind == "mob" and cand.alive and math.hypot(cand.x - px, cand.z - pz) <= max_range:
                best = cand
        if best is None:
            best_d = max_range
            for ent in self.active_entities.values():
                if ent.kind != "mob" or not ent.alive:
                    continue
                d = math.hypot(ent.x - px, ent.z - pz)
                if d < best_d:
                    best_d = d
                    best = ent
        if best is None:
            return None, False, None
        killed, loot_eid = self._apply_damage_to_mob(best, dmg, biome_key=biome_key, lp_eid=lp_eid)
        return best, killed, loot_eid

    def ensure_ai_players(
        self,
        terrain_gen,
        spawn_x: float,
        spawn_z: float,
        *,
        is_hub_live: bool = False,
        biome_key: str = "highlands",
    ) -> list[tuple[LiveEntity, bytes]]:
        """Spawn procedurally synthesized, randomized 18-class Client461 AI player adventurers (0x0E3E4612)."""
        if self.ai_players_ready or not comp40_is_intl() or os.environ.get("TROVE_ENABLE_AI_PLAYERS", "0") != "1":
            return []
        tpls = list(self.templates.ai_player_templates or ())
        if not tpls:
            return []
        self.ai_players_ready = True
        rng = random.SystemRandom()
        base_tpl = tpls[0]
        pools = _get_ai_appearance_pools()
        costumes_by_cls = pools.get("costumes_by_class") or {}
        hats_pool = list(pools.get("hats") or ())
        faces_pool = list(pools.get("faces") or ())
        wpns_by_cat = pools.get("weapons_by_cat") or {}

        spawns: list[tuple[LiveEntity, bytes]] = []
        if is_hub_live:
            cand_spots = [
                (62.5, 86.1, 60.5), (72.5, 86.1, 66.5), (58.5, 84.1, 78.5), (78.5, 83.1, 52.5),
                (52.5, 84.1, 54.5), (68.5, 84.1, 92.5), (74.5, 84.1, 78.5), (54.5, 84.1, 68.5),
                (82.5, 83.1, 68.5), (60.5, 85.1, 50.5), (48.5, 84.1, 62.5), (76.5, 84.1, 86.5),
                (64.5, 86.1, 52.5), (84.5, 83.1, 58.5), (50.5, 84.1, 74.5), (66.5, 86.1, 76.5),
            ]
            hub_wps = [
                (64.0, 86.1, 64.0), (54.0, 86.1, 62.0), (74.0, 86.1, 62.0),
                (60.0, 84.1, 82.0), (76.0, 83.1, 50.0), (52.0, 84.1, 88.0),
                (82.0, 83.1, 72.0), (48.0, 84.1, 56.0), (70.0, 84.1, 90.0),
                (68.0, 86.1, 52.0), (80.0, 83.1, 60.0), (56.0, 84.1, 76.0),
            ]
            count = rng.randint(8, 12)
            base_spots = rng.sample(cand_spots, min(count, len(cand_spots)))
            spots = [
                (bx + rng.uniform(-1.6, 1.6), by, bz + rng.uniform(-1.6, 1.6))
                for bx, by, bz in base_spots
            ]
        else:
            count = rng.randint(4, 7)
            spots = []
            has_walk = hasattr(terrain_gen, "find_walkable_spot")
            base_ang = rng.uniform(0.0, 2.0 * math.pi)
            for i in range(count):
                ang = base_ang + (i * 2.0 * math.pi / count) + rng.uniform(-0.4, 0.4)
                rad = rng.uniform(8.0, 18.0)
                ax = spawn_x + math.cos(ang) * rad
                az = spawn_z + math.sin(ang) * rad
                spot = terrain_gen.find_walkable_spot(ax, az, max_radius=8, avoid_obstacles=True) if has_walk else None
                if spot is not None:
                    ax, fy, az = spot
                    spots.append((ax, fy + 1.0, az))
                else:
                    gy, _, _ = terrain_gen.height_at(int(math.floor(ax)), int(math.floor(az)))
                    spots.append((ax, float(gy) + 1.0, az))
            hub_wps = []

        all_classes = list(range(18))
        rng.shuffle(all_classes)
        chosen_classes = [all_classes[i % len(all_classes)] for i in range(len(spots))]
        name_pool = _generate_random_ai_names(len(spots), rng)
        now_t = time.time()

        for idx, (cls_id, (ax, ay, az)) in enumerate(zip(chosen_classes, spots)):
            eid = self.alloc_eid()
            dname = name_pool[idx] if idx < len(name_pool) else f"Hero_{rng.randint(100, 999)}"
            c_cands = costumes_by_cls.get(cls_id) or []
            costume = rng.choice(c_cands) if (c_cands and rng.random() < 0.72) else None
            helm_bp = rng.choice(hats_pool) if (hats_pool and rng.random() < 0.70) else ""
            face_bp = rng.choice(faces_pool) if (faces_pool and rng.random() < 0.60) else ""
            wcat = _CLASS_WEAPON_POOL_KEY.get(cls_id, "weapon_melee")
            wcands = wpns_by_cat.get(wcat) or []
            weapon_bp = rng.choice(wcands) if wcands else None

            basic_spec = CLASS_SKILL_VFX_MAP.get(cls_id, {}).get("basic", {})
            is_ranged_ai = (str(basic_spec.get("attack_type") or "melee") == "ranged")
            ent = LiveEntity(eid, "ai_player", dname, ("ai_player", idx), ax, ay, az, base_tpl, max_hp=100000)
            ent.yaw = rng.uniform(0.0, 2.0 * math.pi)
            ent.next_think_t = now_t + rng.uniform(0.2, 0.9)
            init_walk = rng.random() < 0.45
            self.active_entities[eid] = ent
            self._ai_player_state[eid] = {
                "class_id": cls_id,
                "is_ranged": is_ranged_ai,
                "wps": hub_wps,
                "state": "walk" if init_walk else "idle",
                "state_until": now_t + (rng.uniform(3.0, 6.5) if init_walk else rng.uniform(2.5, 6.5)),
                "walk_deadline": now_t + 6.5,
                "target_xz": None,
                "prev_moving": False,
                "next_look_t": now_t + rng.uniform(2.0, 5.0),
                "fixed_y": ay if is_hub_live else None,
            }
            msg = synthesize_ai_player_spawn_msg(
                base_tpl, eid, ax, ay, az, yaw=ent.yaw, display_name=dname,
                class_id=cls_id, costume=costume, helm_bp=helm_bp, face_bp=face_bp, weapon_bp=weapon_bp,
            )
            spawns.append((ent, msg))
        return spawns

    def step_ai_players(
        self,
        now: float,
        px: float,
        pz: float,
        terrain_gen,
        *,
        is_hub_live: bool = False,
        biome_key: str = "highlands",
        lp_eid: int = 0,
    ) -> tuple[list[dict], list[dict]]:
        """Advance AI players with natural idle/walk/combat state transitions (zero repetitive loops)."""
        if not self._ai_player_state:
            return [], []
        moves: list[dict] = []
        hits: list[dict] = []
        rng = random.SystemRandom()
        dt_step = 0.40

        for ent in list(self.active_entities.values()):
            if ent.kind != "ai_player":
                continue
            st = self._ai_player_state.get(ent.eid)
            if not st:
                continue

            prev_moving = bool(st.get("prev_moving", False))
            is_ranged_ai = bool(st.get("is_ranged", False))

            target_mob = None
            if not is_hub_live:
                best_d = 24.0
                for m_ent in self.active_entities.values():
                    if m_ent.kind == "mob" and m_ent.alive:
                        d = math.hypot(m_ent.x - ent.x, m_ent.z - ent.z)
                        if d < best_d:
                            best_d = d
                            target_mob = m_ent

            vx = vz = 0.0
            want_moving = False
            turned = False

            if target_mob is not None:
                dx = target_mob.x - ent.x
                dz = target_mob.z - ent.z
                dist = max(0.1, math.hypot(dx, dz))
                ent.yaw = math.atan2(dx, dz)
                stand_r = 11.0 if is_ranged_ai else 3.6
                if dist > stand_r:
                    spd = 4.2
                    vx = (dx / dist) * spd
                    vz = (dz / dist) * spd
                    want_moving = True
                    st["state"] = "walk"
                else:
                    want_moving = False
                    st["state"] = "idle"
                    if now >= ent.next_attack_t:
                        ent.next_attack_t = now + rng.uniform(1.8, 2.6)
                        dmg = 1200 + (ent.eid % 650)
                        atk_r = 16.0 if is_ranged_ai else 5.5
                        mob, killed, loot_eid = self.damage_nearest_mob(
                            ent.x, ent.z, dmg, max_range=atk_r, prefer_eid=target_mob.eid,
                            biome_key=biome_key, lp_eid=lp_eid,
                        )
                        if mob is not None:
                            rep = self.pop_kill_report(mob.eid) if killed else None
                            hits.append({
                                "ai_eid": ent.eid,
                                "ai_name": ent.label,
                                "mob": mob,
                                "dmg": dmg,
                                "killed": killed,
                                "loot_eid": loot_eid,
                                "drop": self.loot_drops.get(loot_eid) if loot_eid else None,
                                "kill_report": rep,
                            })
            else:
                cur_state = str(st.get("state") or "idle")
                if cur_state == "idle":
                    want_moving = False
                    if now >= float(st.get("next_look_t", 0.0)):
                        st["next_look_t"] = now + rng.uniform(2.5, 5.5)
                        if not is_hub_live and math.hypot(px - ent.x, pz - ent.z) < 22.0 and rng.random() < 0.45:
                            ent.yaw = math.atan2(px - ent.x, pz - ent.z)
                        else:
                            ent.yaw = (ent.yaw + rng.uniform(-1.4, 1.4)) % (2.0 * math.pi)
                        turned = True
                    if now >= float(st.get("state_until", 0.0)):
                        tx_n = tz_n = None
                        if is_hub_live:
                            if st.get("wps") and rng.random() < 0.65:
                                wpt = rng.choice(st["wps"])
                                tx_n = float(wpt[0]) + rng.uniform(-2.2, 2.2)
                                tz_n = float(wpt[2]) + rng.uniform(-2.2, 2.2)
                            else:
                                ang_r = rng.uniform(0.0, 2.0 * math.pi)
                                rad_r = rng.uniform(4.0, 26.0)
                                tx_n = 67.5 + math.cos(ang_r) * rad_r
                                tz_n = 64.5 + math.sin(ang_r) * rad_r
                        else:
                            d_p = math.hypot(px - ent.x, pz - ent.z)
                            if d_p > 36.0:
                                ang_p = math.atan2(pz - ent.z, px - ent.x) + rng.uniform(-0.5, 0.5)
                                rad_p = rng.uniform(10.0, 20.0)
                                cand_x = ent.x + math.cos(ang_p) * rad_p
                                cand_z = ent.z + math.sin(ang_p) * rad_p
                            else:
                                ang_r = rng.uniform(0.0, 2.0 * math.pi)
                                rad_r = rng.uniform(6.0, 18.0)
                                cand_x = ent.x + math.cos(ang_r) * rad_r
                                cand_z = ent.z + math.sin(ang_r) * rad_r
                            if hasattr(terrain_gen, "surface_info_at"):
                                si_c = terrain_gen.surface_info_at(int(math.floor(cand_x)), int(math.floor(cand_z)))
                                if si_c.get("walkable", True):
                                    tx_n, tz_n = cand_x, cand_z
                            else:
                                tx_n, tz_n = cand_x, cand_z
                        if tx_n is not None and tz_n is not None:
                            st["target_xz"] = (tx_n, tz_n)
                            st["state"] = "walk"
                            st["walk_deadline"] = now + rng.uniform(4.5, 7.5)
                        else:
                            st["state_until"] = now + rng.uniform(2.5, 5.5)
                else:
                    tgt = st.get("target_xz")
                    if tgt is None or now >= float(st.get("walk_deadline", 0.0)):
                        st["state"] = "idle"
                        st["target_xz"] = None
                        st["state_until"] = now + rng.uniform(3.5, 9.5)
                        want_moving = False
                    else:
                        dx = float(tgt[0]) - ent.x
                        dz = float(tgt[1]) - ent.z
                        dist = math.hypot(dx, dz)
                        if dist < 1.6:
                            st["state"] = "idle"
                            st["target_xz"] = None
                            st["state_until"] = now + rng.uniform(3.5, 9.5)
                            want_moving = False
                        else:
                            spd = 3.8 + (ent.eid % 4) * 0.15
                            vx = (dx / dist) * spd
                            vz = (dz / dist) * spd
                            ent.yaw = math.atan2(dx, dz)
                            want_moving = True

            nx = ent.x + vx * dt_step
            nz = ent.z + vz * dt_step
            if is_hub_live:
                ny = 86.1 if math.hypot(nx - 67.5, nz - 64.5) <= 14.0 else 84.1
            elif hasattr(terrain_gen, "surface_info_at"):
                sinfo = terrain_gen.surface_info_at(int(math.floor(nx)), int(math.floor(nz)))
                if sinfo["walkable"]:
                    ny = float(sinfo["y"]) + 1.0
                else:
                    nx, ny, nz = ent.x, ent.y, ent.z
                    vx = vz = 0.0
                    want_moving = False
                    st["state"] = "idle"
                    st["target_xz"] = None
                    st["state_until"] = now + rng.uniform(3.0, 6.5)
            else:
                gy, _, _ = terrain_gen.height_at(int(math.floor(nx)), int(math.floor(nz)))
                ny = float(gy) + 1.0

            ent.x, ent.y, ent.z = nx, ny, nz
            ent.vx, ent.vy, ent.vz = vx, 0.0, vz
            anim_changed = (want_moving != prev_moving)
            st["prev_moving"] = want_moving
            half = ent.yaw * 0.5
            quat = (0.0, math.sin(half), 0.0, math.cos(half))
            if want_moving or anim_changed or turned:
                moves.append({
                    "eid": ent.eid,
                    "x": nx, "y": ny, "z": nz,
                    "vx": vx, "vy": 0.0, "vz": vz,
                    "yaw": ent.yaw,
                    "quat": quat,
                    "is_moving": want_moving,
                    "anim_changed": anim_changed,
                })
        return moves, hits


def _selftest():
    import world_terrain
    summary = export_templates_from_captures()
    print("Exported templates:", summary)
    store = TemplateStore()
    gen = world_terrain.ProceduralTerrainGenerator()
    mgr = WorldStateManager(store, player_name="selftest_cn")
    for _p in (mgr._save_path(), mgr._profile_path()):
        try:
            os.remove(_p)
        except OSError:
            pass
    px, py, pz = mgr.load_player_pos(gen)
    eid, lp_body = store.build_local_player_msg(px, py, pz)
    assert eid > 0 and len(lp_body) > 100
    svcs = store.build_service_msgs()
    assert len(svcs) == 26
    outpost = mgr.ensure_outpost(gen, gen.spawn_x, gen.spawn_z)
    spawns, despawns = mgr.update_aoi_entities(px, pz, gen)
    assert len(outpost) >= 5 and len(spawns) >= 3
    # Verify roundtrip decode of spawned mob & LocalPlayer
    lp_eid, lp_eb, _ = pc.decode_local_player(lp_body)
    c23 = next(c.data for c in lp_eb.components if c.cid == 23)
    got_pos = struct.unpack_from("<fff", c23, 2)
    assert abs(got_pos[0] - px) < 1e-3 and abs(got_pos[2] - pz) < 1e-3
    sp_dec = pc.decode_entity_spawn(spawns[0][1])
    assert sp_dec["eid"] == spawns[0][0].eid
    # Step AI, Combat, Quest, Flask, Purchase & save persistence
    ai_updates = mgr.step_ai(time.time(), px, pz, gen)
    mob, killed, loot_id = mgr.damage_nearest_mob(spawns[0][0].x if spawns[0][0].kind == "mob" else px,
                                                   spawns[0][0].z if spawns[0][0].kind == "mob" else pz, 999999)
    if mob is not None:
        assert killed and loot_id is not None
    q = mgr.complete_quest("welcome")
    assert q is not None and mgr.complete_quest("welcome") is None
    gained, lvl, up, new_hp = mgr.grant_xp(300)
    assert lvl >= 2 and up
    ok_buy, _ = mgr.try_purchase("TEST_ITEM", "UNLOCKS", 200)
    assert ok_buy
    mgr.save_player_pos(px + 20.0, py + 1.0, pz - 15.0)
    prev_resume = os.environ.pop("TROVE_RESUME_LAST_POS", None)
    try:
        mgr2 = WorldStateManager(store, player_name="selftest_cn")
        px_def, _, pz_def = mgr2.load_player_pos(gen)
        assert abs(px_def - px) < 1e-2 and abs(pz_def - pz) < 1e-2
        assert mgr2.level == lvl and "welcome" in mgr2.completed_quests
        os.environ["TROVE_RESUME_LAST_POS"] = "1"
        mgr3 = WorldStateManager(store, player_name="selftest_cn")
        px2, py2, pz2 = mgr3.load_player_pos(gen)
        assert abs(px2 - (px + 20.0)) < 1e-2 and abs(pz2 - (pz - 15.0)) < 1e-2
    finally:
        if prev_resume is None:
            os.environ.pop("TROVE_RESUME_LAST_POS", None)
        else:
            os.environ["TROVE_RESUME_LAST_POS"] = prev_resume
    # Clean up test save files
    for _p in (mgr._save_path(), mgr._profile_path()):
        try:
            os.remove(_p)
        except OSError:
            pass

    # Verify CN 1.0.1044 StoreCatalogSanitizer, currency CID=83, HandleDealsExpirations, and 1-chest cap
    assert sum(1 for e in mgr.active_entities.values() if e.kind == "chest") <= 1
    cat_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "store_catalog.json")
    raw_cat = json.load(open(cat_path, "r", encoding="utf-8"))
    import rpc_codec
    san = StoreCatalogSanitizer(raw_cat)
    assert len(san.books) == len(raw_cat)
    for bname, rebuilt in san.books.items():
        assert rebuilt[:3] == b"\x03\x00\x0e", f"bad TWN RPC prefix in {bname}: {rebuilt[:6].hex()}"
        r = rpc_codec.parse(rebuilt)
        assert r.ok and r.name == "HandleProductBookResponse" and r.sig == 83, f"bad book {bname}"
        dds = set(re.findall(rb'ui/[^\x00-\x1f"\\]+?\.dds', rebuilt))
        missing = [
            d.decode() for d in dds
            if d.decode().lower() not in san.valid_dds and os.path.basename(d.decode().lower()) not in san.valid_dds
        ]
        assert not missing, f"missing .dds in {bname}: {missing[:3]}"
    pf_rpc = san.get_book_rpc(
        "ProductFilter:ITEM_LOOTBOX_CHAOSCHEST_1,ITEM_LOOTBOX_CHAOSCHEST_10,ITEM_LOOTBOX_CHAOSCHEST_100,",
        rpc_codec,
    )
    assert pf_rpc and b"ITEM_LOOTBOX_CHAOSCHEST_100" in pf_rpc
    exp_body = build_deals_expirations_body(san.deal_ids)
    exp_rpc = rpc_codec.build(0x40185, "HandleDealsExpirations", exp_body, sig=83)
    exp_parsed = rpc_codec.parse(exp_rpc)
    assert exp_parsed.ok and exp_parsed.sig == 83 and b"dailyDeals" in exp_rpc
    c83 = build_store_currency_comp83(9999, 9999)
    assert len(c83) > 4 and c83.endswith(b"\x1e")
    c83_delta = build_store_currency_comp83_delta(9999, 9999)
    assert 4 < len(c83_delta) <= 12 and c83_delta.endswith(b"\x1e")
    c40_tracker = {"keys": list(range(COMP40_INTL_SLOT_BASE if comp40_is_intl() else 0,
                                    (COMP40_INTL_SLOT_BASE if comp40_is_intl() else 0) + 20)),
                   "next_key": (COMP40_INTL_SLOT_BASE if comp40_is_intl() else 0) + 20}
    for cid_chk, prof_chk in CLASS_PROFILES.items():
        if comp40_is_intl():
            _C40_INTL_TRACKER["keys"] = list(
                range(COMP40_INTL_SLOT_BASE, COMP40_INTL_SLOT_BASE + 20))
            _C40_INTL_TRACKER["next_key"] = COMP40_INTL_SLOT_BASE + 20
            c40_tracker["keys"] = list(_C40_INTL_TRACKER["keys"])
            c40_tracker["next_key"] = _C40_INTL_TRACKER["next_key"]
        prev_seg = list(c40_tracker["keys"])
        cls_list = build_class_delta_comps(cid_chk, c40_state=c40_tracker, full_delta=False)
        cls_cids = [c for c, _ in cls_list]
        cls_d = dict(cls_list)
        if comp40_is_intl() and comp40_slot_count(cid_chk) == 0:
            assert 40 not in cls_d, (cid_chk, "empty appearance must not ship cid 40")
            continue
        assert cls_cids.index(41) < cls_cids.index(40)
        if comp40_is_intl():
            # 461 delta mode: CID=10 is 3B delta, CID=41 is minimal `.gsf\x1e` delta
            assert cls_d[10] == build_comp10_active_class(cid_chk) and len(cls_d[10]) <= 4
            assert cls_d[41] == b"\x08" + pc.uleb_enc(len(prof_chk["gsf"])) + prof_chk["gsf"] + b"\x1e"
        else:
            # CN 1044: CID=10 is full 932B, CID=41 keeps retail 40B layout
            assert cls_d[10][:4] == b"\x3e\xa0\x02\x00" and len(cls_d[10]) > 900
            assert b"\x20" + pc.uleb_enc(pc.zz_enc(cid_chk)) + b"\x30\x00" in cls_d[10]
            assert cls_d[41][:2 + len(prof_chk["gsf"])] == (
                b"\x08" + pc.uleb_enc(len(prof_chk["gsf"])) + prof_chk["gsf"]
            )
            assert cls_d[41].endswith(b"\xbe\x05\x2e\x00\x08\x1e")
        # CID=40 checks
        expected_slots = comp40_slot_count(cid_chk)
        if comp40_is_intl():
            c40_split = _split_comp40_intl(cls_d[40])
            assert c40_split and len(c40_split[1]) == expected_slots, (cid_chk, len(c40_split[1]) if c40_split else None, expected_slots)
            assert c40_split[0] == prof_chk["skeleton"]
            assert cls_d[40].endswith(_COMP40_INTL_TAIL) and not cls_d[40].endswith(b"\x00\x1e")
            meta = _comp40_intl_meta(cls_d[40])
            assert meta and meta[0] == expected_slots, (cid_chk, meta)
            assert meta[1] == prev_seg, (cid_chk, "墓碑应等于上一段 key", meta[1][:5], prev_seg[:5])
            if c40_split[1]:
                assert min(c40_split[1]) == max(prev_seg) + 1, (cid_chk, min(c40_split[1]), max(prev_seg))
            if load_class_appearances().get(cid_chk, {}).get("parts"):
                first_key = min(c40_split[1])
                assert _parse_attachment(c40_split[1][first_key])[0]
            # LocalPlayer spawn CID=40 must be FULL format
            c40_sp = build_comp40_spawn(cid_chk)
            assert _split_comp40(c40_sp) is not None, (cid_chk, "spawn CID=40 must be FULL format")
        else:
            c40_split = _split_comp40(cls_d[40])
            assert c40_split and len(c40_split[1]) == expected_slots, (cid_chk, len(c40_split[1]) if c40_split else None, expected_slots)
            assert c40_split[0] == prof_chk["skeleton"]
            assert _parse_attachment(c40_split[1][0])[0]
            assert cls_d[40].endswith(_COMP40_TAIL)
        if comp40_is_intl():
            for gone in (214, 219):
                assert gone not in cls_d, (cid_chk, "461 mode must not send cid", gone)
            assert 110 in cls_d and cls_d[110].startswith(b"\x00") and cls_d[110].endswith(b"\x1e"), (
                cid_chk, "461 mode must send compact CID=110 head/hat delta"
            )
            assert cls_d.get(188) == empty_comp188(), (cid_chk, "461 mode must send empty CID=188")
        else:
            c214_split = _split_comp214(cls_d.get(214, b""))
            assert c214_split and len(c214_split[0]) == _CN1044_MAX_CLASSES and len(c214_split[1]) >= 120, (cid_chk, len(c214_split[1]) if c214_split else None)
            assert prof_chk["skin"].encode("ascii") in cls_d.get(214, b"")
            assert len(_scan_comp110_structs(cls_d.get(110, b""))) == _CN1044_MAX_CLASSES + 1
            assert cls_d.get(188) == build_comp188_class(cid_chk)
        assert len(empty_comp188()) == 29 and empty_comp188().startswith(b"\xbe\x01\xae\x00\x00\x08")
        if prof_chk.get("abilities"):
            assert 202 in cls_d
            assert cls_d[202].startswith(b"\x3e\xae\x3c\x04") and len(cls_d[202]) > 10000, (cid_chk, len(cls_d[202]))
            assert 66 in cls_d and len(cls_d[66]) > 100, (cid_chk, len(cls_d.get(66, b"")))
            if comp40_is_intl():
                sp202 = build_comp202_class_abilities(cid_chk, spawn=True)
                assert sp202.startswith(b"\x3e\xae\x3c\x00\x04"), (cid_chk, sp202[:8].hex())
    assert c40_tracker["next_key"] >= 20 and len(c40_tracker["keys"]) > 0
    if os.environ.get("TROVE_INTL_CLASS_FULLDELTA", "0") == "1":
        caps = load_intl_class_switch_comps()
        assert caps, "intl_class_switch_comps.json 缺失或为空"
        mix = os.environ.get("TROVE_INTL_CLASS_FULLDELTA_MIX", "1") == "1"
        for cid_chk in sorted(caps):
            full = build_class_delta_comps(cid_chk)
            d = dict(full)
            if mix:
                need_cids = (202, 41, 10) if comp40_is_intl() else (202, 41, 10, 129, 229, 40, 110, 188, 214, 219)
                if comp40_is_intl() and comp40_slot_count(cid_chk) > 0:
                    need_cids = need_cids + (40,)
                for need in need_cids:
                    assert need in d, (cid_chk, "missing cid", need, sorted(d))
                if comp40_is_intl():
                    assert d[202].startswith(b"\x3e\xae\x3c\x04"), (cid_chk, d[202][:8].hex())
                    for banned in (129, 188, 214, 219):
                        assert banned not in d, (cid_chk, "must not send cid", banned)
                else:
                    assert d[188] == build_comp188_class(cid_chk)
                assert d[10] == build_comp10_active_class(cid_chk), (cid_chk, d[10].hex())
                blob = b"".join(x for _, x in full)
                for bad in (b"luna_stars", b"prettykitty", b"dunenomad", b"equip_effect_pet"):
                    assert bad not in blob, (cid_chk, "leaked player data", bad)
            else:
                for need in (202, 10, 40, 41, 110, 129, 188, 229, 7):
                    assert need in d, (cid_chk, "missing cid", need, sorted(d))
                assert d[10] == build_comp10_active_class(cid_chk), (cid_chk, d[10].hex())
                assert len(d[188]) > 2000, (cid_chk, len(d[188]))
            body = pc.encode_component_delta(0x99E05, [pc.Component(c, x) for c, x in full])
            eid_rt, comps_rt = pc.decode_component_delta(body)
            assert eid_rt == 0x99E05 and [(c.cid, c.data) for c in comps_rt] == full, (cid_chk, "roundtrip")
        if comp40_is_intl():
            assert build_comp202_class_abilities(12, spawn=True).startswith(b"\x3e\xae\x3c\x00\x04")
        print(f"INTL FULLDELTA SELFTEST PASS: mix={mix} classes={sorted(caps)} "
              f"sizes={ {k: sum(len(d) for _, d in v) for k, v in caps.items()} }")
    # Verify pack expansion & store rewards + bag/collection deltas
    rew_pr = san.extract_product_rewards("DEAL_POWERRANK_06")
    assert rew_pr["items"].get("item/crafting/dragoncoin") == 333, rew_pr
    rew_wk = san.extract_product_rewards("DEAL_WEEKLY_MASTERY_3000_02")
    assert rew_wk["items"].get("item/lootbox/chaoschest_notrade") == 75 and rew_wk["items"].get("item/crafting/chaoscore") == 10, rew_wk
    rew_mt = san.extract_product_rewards("MOUNT_GRIFFON_MECH")
    assert "collections/mount/griffon_mech" in rew_mt["collections"], rew_mt
    rew_pk = san.extract_product_rewards("TROVE_CHLOROMANCER_PACK")
    assert "PLAYERCLASS_CHLOROMANCER" in rew_pk["entitlements"], rew_pk
    bag_deltas = dict(build_bag_item_deltas({
        "item/crafting/dragoncoin": 333,
        "item/lootbox/chaoschest_notrade": 75,
        "item/lootbox/chaoschest_gold_notrade": 2,
    }))
    assert 144 in bag_deltas and 203 in bag_deltas and b"chaoschest_notrade" in bag_deltas[203]
    assert b"\x01\x01" in bag_deltas[203]
    col_unlock = build_collection_unlock_delta(["collections/mount/griffon_mech"])
    assert col_unlock and b"collections/mount/griffon_mech" in col_unlock
    col_eq = build_collection_equip_delta(12, "mount", "collections/mount/dragon_neon_01")
    col_uneq = build_collection_equip_delta(12, "mount", "")
    assert col_eq and b"dragon_neon_01" in col_eq and col_uneq and len(col_uneq) < len(col_eq)
    _, lp_9999 = store.build_local_player_msg(px, py, pz, cubits=9999, credits=9999, class_id=1)
    assert c83 in lp_9999

    # Verify 31KB Adventure WorldConfig biome patching, dynamic CPG bitmask & 18-class 0x0C31A170 VFX spawns
    adv_wcfg_raw = base64.b64decode(store.entry_cfg["world_config_body_b64"])
    for b_chk in ("candoria", "neoncity", "dragonfire", "spires"):
        bw_chk = build_biome_world_config(b_chk, adv_wcfg_raw)
        assert len(bw_chk) > 30000 and pc.decode_primary_message(0x019F2382, bw_chk)[0]
    wsm_vfx = WorldStateManager(store, world_key="selftest_vfx")
    cpg_init = wsm_vfx.build_initial_cpg_msg(448.5, -575.5, chunk_radius=11)
    cpg_entries = pc.decode_chunk_presence_grid(cpg_init)
    assert len(cpg_entries) >= 1 and wsm_vfx.update_cpg_for_pos(448.5, -575.5, chunk_radius=11) is None
    assert wsm_vfx.update_cpg_for_pos(704.5, -575.5, chunk_radius=11) is not None
    trap_pkt = build_ability_vfx_spawn_msg(
        0x209001, "abilities/environment/trap_flamethrower", 450.5, 95.0, -570.5, mode="trap"
    )
    assert pc.decode_entity_spawn(trap_pkt)["eid"] == 0x209001 and b"trap_flamethrower" in trap_pkt
    for cid_vfx in range(18):
        for sk_kind in ("basic", "m2", "skill1", "ult", "dragon"):
            sp_v = get_skill_vfx_spec(cid_vfx, sk_kind)
            vpkt = build_ability_vfx_spawn_msg(
                0x209100 + cid_vfx, str(sp_v["prefab"]), 448.5, 100.0, -575.5,
                vx=float(sp_v["speed"]), vy=0.0, vz=0.0, owner_eid=0x99E05,
                mode=str(sp_v["mode"]), lifetime=float(sp_v["life"]),
            )
            if sp_v.get("skip_vfx"):
                assert vpkt == b"", (cid_vfx, sk_kind, sp_v)
                continue
            dec_v = pc.decode_entity_spawn(vpkt)
            assert dec_v["eid"] == 0x209100 + cid_vfx and not dec_v["entity_blob"].has_header

    # Regression checks: biome configs/specs, CID=137 mount, mob CID=7 MaxHP, POI 3star/clear/link, 7-tuple step_ai, melee fallback
    assert BIOME_WORLD_CONFIG_SPECS["lava_sea"] == ("shadow", "realitytearing")
    assert OFFICIAL_BIOME_WCFG_SPECS["jurassic"]["f0"] == "$Objective_PrimalPreserve"
    assert OFFICIAL_BIOME_WCFG_SPECS["jurassic"]["f11"] == "ff347421"
    assert OFFICIAL_BIOME_WCFG_SPECS["lava_sea"]["f1"] == "biome/adventure2/flood/flood_ocean_lava_01"
    mc137_on = build_comp137_mount("collections/mount/dragon_friend_03", active=True)
    mc137_off = build_comp137_mount("collections/mount/dragon_friend_03", active=False)
    assert mc137_on.startswith(b"\xfe\x02\xae\x01\x01") and b"ability_dodge" not in mc137_on
    assert mc137_off.startswith(b"\xfe\x02\x2e\x03") and b"ability_dodge" not in mc137_off
    assert not _is_flyer_mob("npc/biped_tail_dragon_balewarrior") and _is_flyer_mob("npc/dragon_balefire") and _is_flyer_mob("npc/robot_cannon_flying")
    poi_3s = build_dungeon_poi_spawn_msg(
        0x300001, {"cx": 160, "cy": 96, "cz": 160, "tier": 3, "dungeon_id": "selftest_3s"},
        "npc/trog_dinoboss", boss_eid=0x300002,
    )
    assert b"gameplay/tinyquest/offer_3star" in poi_3s and struct.pack("<Q", 0x300002) in poi_3s
    _, clr_comps = pc.decode_component_delta(build_dungeon_poi_cleared_delta(0x300001, cleared=True))
    assert [c.cid for c in clr_comps] == [96, 97, 192, 212, 191]
    _, lnk_comps = pc.decode_component_delta(build_dungeon_poi_boss_link_delta(0x300001, 0x300099))
    assert lnk_comps[0].cid == 97 and struct.pack("<Q", 0x300099) in lnk_comps[0].data
    dino_tpl = store.get_mob_template("trog_dinoboss")
    assert dino_tpl is not None and (not comp40_is_intl() or dino_tpl.get("label") == "npc/trog_dinoboss")
    boss_test = LiveEntity(
        0x300010, "mob", "npc/trog_dinoboss", ("selftest_boss",), 451.0, 96.0, -575.5,
        dino_tpl, max_hp=190005, ground_y=96.0, is_boss=True, dungeon_id="selftest_dng", biome="jurassic",
    )
    b_pkt = wsm_vfx._spawn_msg_for_entity(boss_test)
    b_c7 = next(c.data for c in pc.decode_entity_spawn(b_pkt)["entity_blob"].components if c.cid == 7)
    assert abs(struct.unpack_from("<f", b_c7, 15)[0] - 190005.0) < 1.0
    wsm_vfx.active_entities[boss_test.eid] = boss_test
    melee_hits = wsm_vfx.damage_mobs_in_area(
        448.5, 95.0, -575.5, 1000, max_range=4.2, aim_dir=(-1.0, 0.0, 0.0), attack_type="melee"
    )
    assert melee_hits and melee_hits[0][0].eid == boss_test.eid
    if ai_updates:
        assert len(ai_updates[0]) == 7

    print(f"WORLD STATE SELFTEST PASS: svcs={len(svcs)}, lp_cids={len(lp_eb.components)}, "
          f"outpost={len(outpost)}, mobs_spawned={len(spawns)}, ai_updates={len(ai_updates)}, "
          f"lvl={lvl}, store_books={len(san.books)}, deals={len(san.deal_ids)}")


if __name__ == "__main__":
    _selftest()
