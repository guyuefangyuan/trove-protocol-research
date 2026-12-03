#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
primary_synth.py — Stage C3/C4 无抓包主通道全动态合成引擎 (No *_primary.raw)

彻底摆脱 world_assets/*_primary.raw 抓包文件回放：
  1. 预门槛握手 (0x0c66af4f / 0x096a7293 / 0x03596f29，自动跳过 1.0.1044 不兼容的 0x02a2ca22)
  2. CN 1.0.1044 同步门槛: 等待客户端完成 0x0f99ae77 / 0x0e7f02ac 后置位 _cn_gate_event
  3. 依据 TemplateStore (JSON 蓝图) + WorldStateManager + ProceduralTerrainGenerator
     实时合成:
       - 0x019f2382 WorldConfig
       - 0x087837a2 ChunkPresenceGrid (动态覆蓋出生扇区)
       - 0x004dba16 WorldTimeSync (实时昼夜推进)
       - 0x08a6c239 ServiceObject × 26 (支持 TROVE_SYNTH_SVC_MASK 按需裁剪)
       - 0x08cb1808 LocalPlayerSpawn (支持持久化存档坐标 + TROVE_SYNTH_LP_CIDS 裁剪)
       - 0x06a9613b SetEffectivePrivilegeLevel
       - 0x0c31a170 前哨站交互设施/NPC + AOI 范围生物/宝箱 (严格贴合实时生成地表高度)
  4. 运行时动态响应 & AI:
       - MovementUpdate -> 刷新 world_terrain AOI + 动态增删 0x0c31a170 / 0x0aa401b5 + 存档
       - 野外怪物定时巡逻/追击 AI (SetVelocity / SetRotationLocal)
       - 交互 (BeginInteraction/EndInteraction)、战斗击杀与掉落拾取、骑乘/滑翔日志
"""
import base64
import copy
import math
import os
import random
import re
import select
import socket
import struct
import sys
import threading
import time
import zlib

import primary_codec as pc
import rpc_codec
import twn_stream
import world_state
import world_terrain

_STORE_LOCK = threading.Lock()
_SHARED_STORE: world_state.TemplateStore | None = None
_SESSION_GEN_LOCK = threading.Lock()
_SESSION_GEN = 0


def get_template_store() -> world_state.TemplateStore:
    global _SHARED_STORE
    if _SHARED_STORE is not None:
        return _SHARED_STORE
    with _STORE_LOCK:
        if _SHARED_STORE is None:
            _SHARED_STORE = world_state.TemplateStore()
        return _SHARED_STORE


def build_game_rpc(sender_eid: int, name: str, arg_block: bytes = b"", sig: int | None = None) -> bytes:
    """Encode 0x06a9613b GameRPC using exact TWN wire types (sig=0 -> 0x21; sig>0 -> 0x23 varint)."""
    flds: list[tuple[int, int, object]] = [
        (0, 3, int(sender_eid)),
        (1, 6, bytes(arg_block)),
        (2, 6, name.encode("ascii")),
    ]
    if sig is not None:
        if int(sig) == 0:
            flds.append((4, 1, None))
        else:
            flds.append((4, 3, int(sig)))
    return pc.encode_twn_fields(flds)


def rewrite_rpc_sender(raw_rpc: bytes, new_sender_eid: int) -> bytes:
    """Rewrite field-0 sender varint in a pre-captured 0x06a9613b RPC (e.g. HandleProductBookResponse)."""
    if len(raw_rpc) < 6 or raw_rpc[0] != 0x03:
        return raw_rpc
    pos = 1
    while pos < len(raw_rpc):
        b = raw_rpc[pos]
        pos += 1
        if (b & 0x80) == 0:
            break
    return b"\x03" + pc.uleb_enc(int(new_sender_eid)) + raw_rpc[pos:]


def build_set_velocity_rpc(eid: int, vx: float, vy: float, vz: float) -> bytes:
    arg = bytes([rpc_codec.TAG_VECTOR3]) + struct.pack("<fff", float(vx), float(vy), float(vz))
    return build_game_rpc(eid, "SetVelocity", arg, sig=23)


def build_set_rotation_rpc(eid: int, qx: float, qy: float, qz: float, qw: float) -> bytes:
    arg = bytes([rpc_codec.TAG_QUAT]) + struct.pack("<ffff", float(qx), float(qy), float(qz), float(qw))
    return build_game_rpc(eid, "SetRotationLocal", arg, sig=23)


def build_set_privilege_rpc(lp_eid: int, args_raw: bytes) -> bytes:
    return build_game_rpc(lp_eid, "SetEffectivePrivilegeLevel", args_raw, sig=None)


def build_set_health_local_rpc(target_eid: int, hp: int) -> bytes:
    return build_game_rpc(target_eid, "SetHealthLocal", rpc_codec.arg_u64(max(0, int(hp))), sig=0)


def build_set_energy_local_rpc(lp_eid: int, energy: int) -> bytes:
    """CN 1.0.1044 SetEnergyLocal (renamed to SetCombatEnergyLocal in newer builds)."""
    if world_state.comp40_is_intl():
        return build_set_combat_energy_local_rpc(lp_eid, energy)
    return build_game_rpc(lp_eid, "SetEnergyLocal", b"\x00" + pc.uleb_enc(pc.zz_enc(max(0, int(energy)))), sig=0)


def build_set_combat_energy_local_rpc(lp_eid: int, energy: int) -> bytes:
    return build_game_rpc(lp_eid, "SetCombatEnergyLocal", b"\x00" + pc.uleb_enc(pc.zz_enc(max(0, int(energy)))), sig=0)


def build_handle_deals_expirations_rpc(lp_eid: int, deal_ids: list[str] | None = None) -> bytes:
    body = world_state.build_deals_expirations_body(list(deal_ids or []))
    return build_game_rpc(lp_eid, "HandleDealsExpirations", body, sig=83)


def build_on_player_resurrect_rpc(lp_eid: int) -> bytes:
    return build_game_rpc(lp_eid, "OnPlayerResurrect", b"", sig=None)


def build_on_player_death_rpc(lp_eid: int) -> bytes:
    return build_game_rpc(lp_eid, "OnPlayerDeath", b"", sig=None)


def build_damage_received_rpc(victim_eid: int, attacker_eid: int, crit: bool = False) -> bytes:
    crit_b = b"\x02" if crit else b"\x00"
    arg = (
        b"\x00\x00"
        + rpc_codec.arg_u64(int(attacker_eid))
        + rpc_codec.arg_u64(int(attacker_eid))
        + b"\x00"
        + crit_b
    )
    return build_game_rpc(victim_eid, "DamageReceived", arg, sig=0)


def build_on_damage_dealt_rpc(lp_eid: int, target_eid: int, dmg: int) -> bytes:
    arg = rpc_codec.arg_u64(int(target_eid)) + rpc_codec.arg_u64(max(1, int(dmg)))
    return build_game_rpc(lp_eid, "OnDamageDealt", arg, sig=0)


def build_queue_combat_text_rpc(lp_eid: int, target_eid: int, dmg: int, crit: bool = False) -> bytes:
    crit_b = b"\x04" if crit else b"\x02"
    arg = (
        rpc_codec.arg_u64(int(lp_eid))
        + rpc_codec.arg_u64(int(target_eid))
        + rpc_codec.arg_u64(max(1, int(dmg)))
        + b"\x00"
        + crit_b
    )
    return build_game_rpc(lp_eid, "QueueCombatText", arg, sig=308)


def build_set_hit_invincibility_rpc(eid: int) -> bytes:
    return build_game_rpc(eid, "SetHitInvincibility", b"\x02\x02", sig=0)


def build_add_external_velocity_rpc(eid: int, vx: float, vy: float, vz: float) -> bytes:
    arg = bytes([rpc_codec.TAG_VECTOR3]) + struct.pack("<fff", float(vx), float(vy), float(vz))
    return build_game_rpc(eid, "AddExternalVelocityLocal", arg, sig=23)


def build_play_dying_effects_rpc(
    mob_eid: int,
    dx: float = 0.0,
    dy: float = 1.0,
    dz: float = 0.0,
    *,
    active: bool = True,
) -> bytes:
    flag_b = b"\x02\x02" if active else b"\x02\x00"
    arg = (
        flag_b
        + bytes([rpc_codec.TAG_VECTOR3])
        + struct.pack("<fff", float(dx), float(dy), float(dz))
        + b"\x0a"
        + struct.pack("<f", 1.0)
        + b"\x0a"
        + struct.pack("<f", 4.0)
    )
    return build_game_rpc(mob_eid, "PlayDyingEffects", arg, sig=32)


def build_grant_experience_rpc(lp_eid: int, xp: int) -> bytes:
    return build_game_rpc(lp_eid, "GrantExperience", b"\x00" + pc.uleb_enc(pc.zz_enc(max(1, int(xp)))), sig=10)


def build_apply_level_up_effects_rpc(lp_eid: int, level: int = 4) -> bytes:
    return build_game_rpc(lp_eid, "ApplyLevelUpEffects", b"\x00" + pc.uleb_enc(pc.zz_enc(max(1, int(level)))) + b"\x02\x00", sig=10)


def build_cooldown_complete_rpc(lp_eid: int, ability_name: str) -> bytes:
    arg = rpc_codec.arg_str(ability_name) + rpc_codec.arg_str("") + rpc_codec.arg_str("")
    return build_game_rpc(lp_eid, "CooldownComplete", arg, sig=137)


def build_detach_part_rpc(eid: int, part_name: str, extra: str = "") -> bytes:
    arg = rpc_codec.arg_str(part_name) + rpc_codec.arg_str(extra)
    return build_game_rpc(eid, "DetachPart", arg, sig=217)


def build_teleport_to_rpc(lp_eid: int, x: float, y: float, z: float, yaw: float = 0.0) -> bytes:
    arg = (
        bytes([rpc_codec.TAG_VECTOR3])
        + struct.pack("<fff", float(x), float(y), float(z))
        + b"\x0a"
        + struct.pack("<f", float(yaw))
    )
    return build_game_rpc(lp_eid, "TeleportTo", arg, sig=None)


def build_on_completed_objective_rpc(lp_eid: int, objective_id: str) -> bytes:
    return build_game_rpc(lp_eid, "OnCompletedObjective", rpc_codec.arg_str(objective_id), sig=285)


def build_quest_rewards_granted_rpc(sender_eid: int, x: float, y: float, z: float) -> bytes:
    arg = bytes([rpc_codec.TAG_VECTOR3]) + struct.pack("<fff", float(x), float(y), float(z))
    return build_game_rpc(sender_eid, "QuestRewardsGranted", arg, sig=96)


def build_on_queued_text_items_rpc(lp_eid: int, entries: list[tuple[str, int]]) -> bytes:
    """Encode multi-item 0x06a9613b OnQueuedText toast matching `adventure_primary.raw [60443]`."""
    clean = [(str(p).strip(), max(1, int(q))) for p, q in (entries or ()) if str(p).strip()]
    if not clean:
        clean = [("$prefabs_item_crafting_flux_item_name", 1)]
    is_intl_qt = world_state.comp40_is_intl()
    inner = bytearray(b"\x3e\xae" + pc.uleb_enc(len(clean)) + b"\x00")
    for idx, (prefab, qty) in enumerate(clean):
        eff_label = prefab if is_intl_qt else world_state.localize_toast_label_cn(prefab)
        pb = eff_label.encode("utf-8")
        inner += (
            pc.uleb_enc((idx << 4) | 4)
            + b"\x00\x00\x18"
            + pc.uleb_enc(len(pb))
            + pb
            + b"\x20"
            + pc.uleb_enc(pc.zz_enc(qty))
            + b"\x34\x00\x00\x00\x00\x40\x00\x58\x00\x60\x00\x1e"
        )
    inner += b"\x08\x1e"
    arg = b"\x08" + pc.uleb_enc(len(inner)) + bytes(inner)
    return build_game_rpc(lp_eid, "OnQueuedText", arg, sig=84)


def build_on_queued_text_item_rpc(lp_eid: int, item_prefab: str, qty: int = 1) -> bytes:
    return build_on_queued_text_items_rpc(lp_eid, [(item_prefab, qty)])


def build_handle_payment_methods_rpc(lp_eid: int) -> bytes:
    return build_game_rpc(lp_eid, "HandlePaymentMethods", b"\x08\x05\x3e\x2e\x00\x08\x1e", sig=83)


def build_on_login_bonus_rpc(lp_eid: int) -> bytes:
    return build_game_rpc(lp_eid, "OnLoginBonus", b"", sig=109)


def build_play_claim_effect_rpc(lp_eid: int) -> bytes:
    return build_game_rpc(lp_eid, "PlayClaimEffect", b"", sig=73)


def _despawn_msg_for_pos(eid: int, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> tuple[int, bytes]:
    cx = (int(math.floor(x)) >> 4) << 4
    cy = (int(math.floor(y)) >> 4) << 4
    cz = (int(math.floor(z)) >> 4) << 4
    return (0x0460DFBC, pc.encode_chunk_entity_despawn(int(eid), cx, cy, cz))


def build_use_item_in_slot_rpc(eid: int, slot: int = 1) -> bytes:
    """Build official [f1676]/[f1685] UseItemInSlot RPC emitted when a mob attacks."""
    return build_game_rpc(eid, "UseItemInSlot", b"\x02" + pc.uleb_enc(max(0, int(slot))), sig=None)


def build_cornerstone_claim_effect_rpc(cs_eid: int) -> bytes:
    return build_game_rpc(cs_eid, "PlayClaimEffect", b"", sig=73)


def build_set_lighting_enabled_rpc(cs_eid: int, enabled: bool) -> bytes:
    return build_game_rpc(cs_eid, "SetLightingEnabled", b"\x02\x02" if enabled else b"\x02\x00", sig=73)


def build_on_class_change_complete_rpc(lp_eid: int) -> bytes:
    # CN 1.0.1044 routes OnClassChangeComplete to CID 10 (PlayerClassComponent, 0x00f1eb20).
    return build_game_rpc(lp_eid, "OnClassChangeComplete", b"", sig=10)


def build_on_fuel_changed_rpc(
    target_eid: int,
    fuel: float = 25.0,
    max_fuel: float = 25.0,
    *,
    fuel_type: int = 3,
) -> bytes:
    arg = (
        bytes([0x02, int(fuel_type) & 0xFF, 0x0A])
        + struct.pack("<f", float(fuel))
        + b"\x0a"
        + struct.pack("<f", float(max_fuel))
    )
    return build_game_rpc(target_eid, "OnFuelChanged", arg, sig=230)


def build_set_client_mounted_rpc(lp_eid: int, mounted: bool, slot: int = 12) -> bytes:
    zz_slot = pc.uleb_enc(pc.zz_enc(max(0, int(slot))))
    arg = b"\x02" + (b"\x02" if mounted else b"\x00") + b"\x00" + zz_slot
    return build_game_rpc(lp_eid, "SetClientMounted", arg, sig=81)


def build_enable_wings_movement_rpc(lp_eid: int, enabled: bool = True) -> bytes:
    name = "EnableWingsMovement" if enabled else "DisableWingsMovement"
    return build_game_rpc(lp_eid, name, b"", sig=294)


def build_confirm_rpc(lp_eid: int, t_sec: float = 0.0) -> bytes:
    arg = bytes([rpc_codec.TAG_DOUBLE]) + struct.pack("<d", float(t_sec))
    return build_game_rpc(lp_eid, "Confirm", arg, sig=28)


def build_begin_jump_rpc(eid: int, jump_id: int) -> bytes:
    return build_game_rpc(eid, "BeginJumpWithId", rpc_codec.arg_u64(jump_id), sig=None)


def build_end_jump_rpc(eid: int, jump_id: int) -> bytes:
    return build_game_rpc(eid, "EndJumpWithId", rpc_codec.arg_u64(jump_id), sig=None)


def build_receive_effect_reset_rpc(lp_eid: int, effect_eid: int | None = None) -> bytes:
    """Build exact 64B S2C ReceiveEffectRPC (sig=129, ResetActivationTime) matching official captures."""
    eff_id = int(lp_eid if effect_eid is None else effect_eid) & 0xFFFFFFFFFFFFFFFF
    arg = (
        b"\x06" + struct.pack("<Q", eff_id)
        + b"\x08\x13ResetActivationTime"
        + b"\x00\x90\x02\x08\x01\x00"
    )
    return build_game_rpc(lp_eid, "ReceiveEffectRPC", arg, sig=129)


def build_ping_rpc(lp_eid: int, t1: float = 0.0, t2: float = 0.0) -> bytes:
    arg = (
        bytes([rpc_codec.TAG_DOUBLE]) + struct.pack("<d", float(t1))
        + bytes([rpc_codec.TAG_DOUBLE]) + struct.pack("<d", float(t2))
    )
    return build_game_rpc(lp_eid, "Ping", arg, sig=84)


def build_finish_ping_rpc(lp_eid: int, t1: float = 0.0, t2: float = 0.0) -> bytes:
    arg = (
        bytes([rpc_codec.TAG_DOUBLE]) + struct.pack("<d", float(t1))
        + bytes([rpc_codec.TAG_DOUBLE]) + struct.pack("<d", float(t2))
    )
    return build_game_rpc(lp_eid, "FinishPing", arg, sig=84)


def build_handle_purchase_update_rpc(lp_eid: int, product_id: str = "", failed: bool = False) -> bytes:
    pb = str(product_id or "").encode("ascii", "ignore")
    inner = bytearray()
    if pb:
        inner += b"\x08" + pc.uleb_enc(len(pb)) + pb
    inner += b"\x20\x01" if failed else b"\x20\x00"
    inner += b"\x1e"
    payload = b"\x08" + pc.uleb_enc(len(inner)) + bytes(inner)
    return build_game_rpc(lp_eid, "HandlePurchaseUpdate", payload, sig=83)


def build_empty_product_book_rpc(lp_eid: int, book_name: str) -> bytes:
    bn = book_name.encode("ascii")
    inner = b"\x08" + pc.uleb_enc(len(bn)) + bn + b"\xbe\x01\x2e\x00\x08\xbe\x02\x2e\x00\x08\x1e"
    arg = b"\x08" + pc.uleb_enc(len(inner)) + inner
    return build_game_rpc(lp_eid, "HandleProductBookResponse", arg, sig=83)


def _parse_svc_mask_env() -> set[str] | set[int] | None:
    raw = os.environ.get("TROVE_SYNTH_SVC_MASK", "").strip()
    if not raw or raw.upper() == "ALL":
        return None
    if raw.upper() == "NONE":
        return set()
    out = set()
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        if tok.isdigit():
            out.add(int(tok))
        else:
            out.add(tok)
    return out


def _parse_lp_cids_env() -> set[int] | None:
    raw = os.environ.get("TROVE_SYNTH_LP_CIDS", "").strip()
    if not raw or raw.upper() == "ALL":
        return None
    out = set()
    for tok in raw.split(","):
        tok = tok.strip()
        if not tok:
            continue
        try:
            out.add(int(tok, 0))
        except ValueError:
            pass
    return out


def _peer_ip(conn) -> str:
    try:
        return conn.getpeername()[0]
    except Exception:
        return "127.0.0.1"


def _extract_movement_pos(rpc) -> tuple[float, float, float] | None:
    if len(rpc.args) >= 1 and rpc.args[0][0] == rpc_codec.TAG_VECTOR3:
        pos = rpc.args[0][1]
        if (all(math.isfinite(v) for v in pos)
                and -20000.0 <= pos[0] <= 20000.0
                and -200.0 <= pos[1] <= 500.0
                and -20000.0 <= pos[2] <= 20000.0):
            return pos
    elif rpc.mode == "compact" and len(rpc.arg_block) >= 12:
        try:
            pos = struct.unpack_from("<fff", rpc.arg_block, 0)
            if (all(math.isfinite(v) for v in pos)
                    and -20000.0 <= pos[0] <= 20000.0
                    and -200.0 <= pos[1] <= 500.0
                    and -20000.0 <= pos[2] <= 20000.0):
                return pos
        except Exception:
            pass
    return None


def _parse_c2s_messages(buf: bytes):
    pos, n = 0, len(buf)
    while pos + 8 <= n:
        sz = struct.unpack_from("<I", buf, pos)[0]
        if sz < 4 or pos + 4 + sz > n:
            break
        mid = struct.unpack_from("<I", buf, pos + 4)[0]
        yield mid, buf[pos + 8:pos + 4 + sz]
        pos += 4 + sz


def parse_item_rpc_aim_or_target(body: bytes) -> tuple[str, dict]:
    """Decode SetProjectileOrigin / SetAimDirectionAndFire / SetPositionTarget from ReceiveItemRPCFromClient."""
    if not body:
        return "", {}
    method = ""
    for cand in ("SetProjectileOrigin", "SetAimDirectionAndFire", "SetAimDirection", "SetPositionTarget"):
        if cand.encode("ascii") in body:
            method = cand
            break
    if not method:
        return "", {}

    sub: bytes | None = None
    try:
        rpc = rpc_codec.parse(body)
        if rpc.ok and rpc.args:
            for t_a, v_a in reversed(rpc.args):
                if t_a == rpc_codec.TAG_STRING and isinstance(v_a, (bytes, bytearray)) and len(v_a) >= 13:
                    sub = bytes(v_a)
                    break
    except Exception:
        sub = None

    if sub is None:
        mb = method.encode("ascii")
        needle = b"\x08" + pc.uleb_enc(len(mb)) + mb + b"\x00"
        idx = body.find(needle)
        if idx >= 0:
            rpc_tail = body.rfind(b"\x16\x18ReceiveItemRPCFromClient")
            end = rpc_tail if rpc_tail > idx else len(body)
            q = idx + len(needle)
            scan_lim = min(end, q + 28)
            while q + 3 < scan_lim:
                if body[q] == 0x06 and q + 9 < end and body[q + 9] == 0x08:
                    slen, spos = pc.uleb_dec(body, q + 10)
                    if 13 <= slen <= end - spos:
                        sub = body[spos:spos + slen]
                        break
                elif body[q] == 0x08:
                    slen, spos = pc.uleb_dec(body, q + 1)
                    if 13 <= slen <= end - spos and body[spos] == 0x0E:
                        sub = body[spos:spos + slen]
                        break
                q += 1

    if not sub:
        return method, {}

    vecs: list[tuple[float, float, float]] = []
    pos = 0
    while pos + 13 <= len(sub):
        if sub[pos] == 0x0E:
            vx, vy, vz = struct.unpack_from("<fff", sub, pos + 1)
            if (
                all(math.isfinite(val) for val in (vx, vy, vz))
                and -25000.0 <= vx <= 25000.0
                and -500.0 <= vy <= 1000.0
                and -25000.0 <= vz <= 25000.0
            ):
                vecs.append((float(vx), float(vy), float(vz)))
            pos += 13
        else:
            break

    out: dict = {}

    def _norm_vec(v: tuple[float, float, float]) -> tuple[float, float, float] | None:
        vx, vy, vz = float(v[0]), float(v[1]), float(v[2])
        n3 = math.sqrt(vx * vx + vy * vy + vz * vz)
        if n3 <= 1e-4:
            return None
        return (vx / n3, vy / n3, vz / n3)

    if method in ("SetAimDirectionAndFire", "SetAimDirection"):
        if vecs:
            nd = _norm_vec(vecs[0])
            if nd is not None:
                out["aim_dir"] = nd
    elif method == "SetProjectileOrigin":
        if vecs:
            out["origin"] = vecs[0]
        if len(vecs) >= 2:
            nd = _norm_vec(vecs[1])
            if nd is not None:
                out["aim_dir"] = nd
    elif method == "SetPositionTarget":
        if vecs:
            out["target_pos"] = vecs[0]
        if len(vecs) >= 2:
            out["origin"] = vecs[1]
            dx = vecs[0][0] - vecs[1][0]
            dy = vecs[0][1] - vecs[1][1]
            dz = vecs[0][2] - vecs[1][2]
            nd = _norm_vec((dx, dy, dz))
            if nd is not None:
                out["aim_dir"] = nd

    return method, out


_STORE_SANITIZER_CACHE: dict[int, tuple] = {}
_STORE_SANITIZER_LOCK = threading.Lock()


def build_cancel_fishing_rpc(lp_eid: int) -> bytes:
    """Build exact 461 S2C `CancelFishing` RPC (sig=257) to end fishing animation cleanly."""
    return build_game_rpc(lp_eid, "CancelFishing", b"", sig=257)


def _get_cached_sanitizer(store_catalog: dict | None):
    key = id(store_catalog) if store_catalog is not None else 0
    with _STORE_SANITIZER_LOCK:
        hit = _STORE_SANITIZER_CACHE.get(key)
        if hit is not None and hit[0] is store_catalog:
            return hit[1]
        san = world_state.StoreCatalogSanitizer(store_catalog)
        _STORE_SANITIZER_CACHE[key] = (store_catalog, san)
        return san


def _resolve_portal_target_port(hint_raw: str) -> int | None:
    """Resolve portal prefab hint / request string to destination world server port."""
    p_hint = str(hint_raw or "").lower()
    if not p_hint:
        return None
    if "portal/hub" in p_hint or "return_interactive" in p_hint:
        return 37012
    if "hub_geode" in p_hint or "biome_rotation_geode" in p_hint or "matchmaker_delve" in p_hint or "adventure2_flood_rank6" in p_hint or "geode" in p_hint or "delve" in p_hint:
        return 37029
    if "flood_lava" in p_hint or "floodlava" in p_hint or "biome_rotation_dragon" in p_hint or "luxion_lands_12" in p_hint or "igneous" in p_hint or "dragon" in p_hint:
        return 37022
    if "adventure2_highlands_rank8" in p_hint or "biome_rotation_tundra" in p_hint or "luxion_lands_05" in p_hint or "permafrost" in p_hint or "tundra" in p_hint or "frost" in p_hint:
        return 37030
    if "pvp_matchmaker" in p_hint or "shadowtower" in p_hint or "everdark" in p_hint or "stlobby" in p_hint or "shadow" in p_hint:
        return 37011
    if "adventure2_magic" in p_hint or "biome_rotation_fae" in p_hint or "luxion_lands_08" in p_hint or "fae" in p_hint:
        return 37025
    if "linked_green" in p_hint or "biome_rotation_candy" in p_hint or "luxion_lands_09" in p_hint or "candy" in p_hint or "candoria" in p_hint:
        return 37023
    if "linked_blue" in p_hint or "biome_rotation_neon" in p_hint or "luxion_lands_10" in p_hint or "neon" in p_hint:
        return 37024
    if "linked_red" in p_hint or "biome_rotation_undead" in p_hint or "luxion_lands_06" in p_hint or "undead" in p_hint or "cursedvale" in p_hint:
        return 37026
    if "linked_yellow" in p_hint or "biome_rotation_frontier" in p_hint or "biome_rotation_steppes" in p_hint or "luxion_lands_07" in p_hint or "desert" in p_hint or "frontier" in p_hint:
        return 37027
    if "dino_interactive" in p_hint or "biome_rotation_dinosaur" in p_hint or "luxion_lands_11" in p_hint or "jurassic" in p_hint or "dinosaur" in p_hint or "jungle" in p_hint:
        return 37031
    if "sky_interactive" in p_hint or "cursed_skylands" in p_hint or "adventure2portal_highlands" in p_hint or "luxion_lands_13" in p_hint or "skylands" in p_hint or "spire" in p_hint:
        return 37028
    if "adventure2_flood" in p_hint or "biome_rotation_isletreasure" in p_hint or "luxion_lands_14" in p_hint or "drowned" in p_hint or "flood" in p_hint or "treasure" in p_hint or "pirate" in p_hint:
        return 37002
    if "adventure2_highlands" in p_hint or "biome_rotation_highlands" in p_hint or "biome_rotation_giantlands" in p_hint or "luxion_lands_15" in p_hint or "highlands" in p_hint or "prime" in p_hint or "giantlands" in p_hint:
        return 37021
    if "clubhq" in p_hint or "club" in p_hint or "skyrealm" in p_hint:
        return 37014
    if "adventure_world_basic" in p_hint or "adventures_interactive" in p_hint or "adventure_hub" in p_hint or "novice" in p_hint or "tutorial" in p_hint or "peaceful" in p_hint or "medieval" in p_hint:
        return 37020
    if "hub" in p_hint:
        return 37012
    if "portal/" in p_hint and not any(k in p_hint for k in ("activenpc", "atlas", "club", "home")):
        return 37020
    return None


def classify_ability_for_class(prefab: str, class_id: int) -> tuple[str, int, int, str] | None:
    """Authoritative 18-class skill classifier using _CLASS_HOTBAR_BINDINGS + known delegates."""
    asc = str(prefab or "")
    low = asc.lower()
    if not low or "item/bomb" in low or "bomb_projectile" in low or "bomb_explosion" in low:
        return None
    if (
        "abilities/dragon/" in low
        or "friend_cannon" in low
        or ("dragon" in low and any(k in low for k in ("cannon", "fireball", "bomb", "breath")))
    ):
        return ("神龙火球", 7600, 15, "dragon")

    m_ab = re.search(r"abilities/[A-Za-z0-9_/\[\].-]+", asc)
    pf_low = m_ab.group(0).lower() if m_ab else low
    cid = int(class_id)

    def _slot_tuple(slot_key: str, p_str: str, cls_ref: int) -> tuple[str, int, int, str]:
        if slot_key == "lmb":
            if cls_ref == 1 or "basic_shoot" in p_str:
                return ("枪械速射", 2100, 0, "basic")
            return ("武器普攻", 2200, 0, "basic")
        if slot_key in ("a18", "a19"):
            if "charge_shot" in p_str:
                return ("蓄力重炮", 3600, 14, "m2")
            if "shadow_flip_effect_shoot" in p_str:
                return ("影遁手里剑", 4200, 0, "m2")
            if "spear_throw" in p_str:
                return ("月影投矛", 3600, 14, "m2")
            return ("武器普攻", 2250, 0, "basic")
        if slot_key == "rmb":
            if cls_ref == 1 or "charge_shot" in p_str:
                return ("蓄力重炮", 3600, 14, "m2")
            if "boomerang" in p_str:
                return ("回旋飞刃", 3600, 14, "m2")
            return ("蓄力战技", 3600, 14, "m2")
        if slot_key == "k1":
            return ("职业技能", 3400, 16, "skill1")
        if slot_key == "k2":
            return ("终极奥义", 4800, 24, "ult")
        return ("武器普攻", 2200, 0, "basic")

    # 1. Active class hotbar bindings exact match
    active_bind = world_state.get_class_hotbar_bindings(cid)
    for skey in ("lmb", "rmb", "k1", "k2", "a18", "a19"):
        ab_val = str(active_bind.get(skey) or "").lower()
        if ab_val and pf_low == ab_val:
            return _slot_tuple(skey, pf_low, cid)

    # 2. All classes hotbar bindings exact match (if bare/cross-class delegate appears)
    for bindings_tbl in (world_state._CLASS_HOTBAR_BINDINGS, world_state._CLASS_HOTBAR_BINDINGS_CN1044):
        for other_cid, obind in bindings_tbl.items():
            for skey in ("lmb", "rmb", "k1", "k2", "a18", "a19"):
                ab_val = str(obind.get(skey) or "").lower()
                if ab_val and pf_low == ab_val:
                    return _slot_tuple(skey, pf_low, other_cid)

    # 3. Active class hotbar boundary-delimited prefix match (longest binding first)
    active_prefixes = sorted(
        (
            (len(ab_val), skey, ab_val)
            for skey in ("lmb", "rmb", "k1", "k2", "a18", "a19")
            for ab_val in (str(active_bind.get(skey) or "").lower(),)
            if ab_val
        ),
        key=lambda item: item[0],
        reverse=True,
    )
    for _, skey, ab_val in active_prefixes:
        if pf_low.startswith(ab_val + "_") or pf_low.startswith(ab_val + "/"):
            return _slot_tuple(skey, pf_low, cid)

    # 3. Delegate / sub-effect disambiguation
    if any(k in pf_low for k in (
        "always_charge", "ultimate", "dragonman", "man_o_war", "eiscromcone",
        "arrowofthegoddess", "random_throw", "shield_heal", "summon_turrets",
        "dinomount", "prismatic_burst", "spawn_random_seedlings", "moon_blessing",
        "mark_for_death", "final_technique", "sacred_", "transform", "iceward",
    )):
        return ("终极奥义", 4800, 24, "ult")
    if cid == 1 and "fast_attack" in pf_low:
        return ("终极奥义", 4800, 24, "ult")
    if cid == 6 and "freezeblast" in pf_low:
        return ("职业技能", 3400, 16, "skill1")
    if "shadow_flip_effect_shoot" in pf_low or "shuriken" in pf_low:
        return ("影遁手里剑", 4200, 0, "m2")
    if "charge_shot" in pf_low:
        return ("蓄力重炮", 3600, 14, "m2")
    if any(k in pf_low for k in (
        "spear_throw", "seeker_minion", "primary_base", "throw_minion", "radiantarrow",
        "shadow_flip", "smash", "blink", "dragon", "swirlwind", "icicledrop",
        "cannon", "boomerang", "active_smash", "seedling", "clever_snare",
        "energy_blast", "nimble_dance", "solar_flare",
    )):
        if "seedling_lasher" in pf_low:
            return ("职业技能", 3400, 16, "skill1")
        if "active_smash" in pf_low:
            return ("蓄力战技", 3600, 14, "m2")
        if "boomerang" in pf_low:
            return ("回旋飞刃", 3600, 14, "m2")
        return ("蓄力战技", 3600, 14, "m2")
    if any(k in pf_low for k in (
        "ghost_form", "stasis_blade", "active_spears", "idol_bomb", "pirate_dummy",
        "singing_crystal", "seedling_lasher", "charge", "blast_jump", "glitterbomb",
        "sugarcrash", "freezeblast", "sun_snare", "lunar_leap", "two_hit_combo", "meat_summon",
        "super_buff", "guiding_light",
    )):
        return ("职业技能", 3400, 16, "skill1")
    if "basic_shoot" in pf_low:
        return ("枪械速射", 2100, 0, "basic") if cid == 1 else ("武器普攻", 2100, 0, "basic")
    if "basic_attack" in pf_low or "basic_melee" in pf_low or "fast_attack_melee" in pf_low:
        return ("武器普攻", 2200, 0, "basic")
    if "abilities/" in pf_low:
        return ("武器普攻", 2200, 0, "basic")
    return None


ONLINE_WORLD_PLAYERS_LOCK = threading.Lock()
# port -> {eid: session_rec}
ONLINE_WORLD_PLAYERS: dict[int, dict[int, dict]] = {}
# Optional callback registered by trove_server_v26: fn(server_port: int, text: str) -> None
WORLD_EVENT_ANNOUNCE_CB = None


def _get_online_players_snapshot(server_port: int) -> list[dict]:
    with ONLINE_WORLD_PLAYERS_LOCK:
        bucket = ONLINE_WORLD_PLAYERS.get(int(server_port), {})
        return [dict(v) for v in bucket.values()]


def _yaw_to_quat_y(yaw: float) -> tuple[float, float, float, float]:
    half = float(yaw) * 0.5
    return (0.0, math.sin(half), 0.0, math.cos(half))


def _patch_lp_body_cid0_name(lp_msg_body: bytes, display_name: str) -> bytes:
    """Rewrite LocalPlayer message's CID=0 name bytes when present, preserving prefix."""
    nm = str(display_name or "").strip()
    if not nm or not lp_msg_body:
        return lp_msg_body
    try:
        v0, p = pc.uleb_dec(lp_msg_body, 0)
        _v1, p = pc.uleb_dec(lp_msg_body, p)
        eb = pc.decode_entity_blob(lp_msg_body[p:])
        changed = False
        for c in eb.components:
            if c.cid == 0:
                c.data = world_state._patch_ai_cid0_name(c.data, nm)
                changed = True
                break
        if changed:
            return lp_msg_body[:p] + pc.encode_entity_blob(eb)
    except Exception:
        pass
    return lp_msg_body


def handle_primary_world_synth(
    conn,
    tag: str,
    dec,
    server_port: int,
    world_entry: dict,
    initial_buf: bytes = b"",
    log_fn=None,
    store_catalog: dict | None = None,
    store_sanitizer=None,
    homeworld_cb=None,
    world_switch_cb=None,
    account_info: dict | None = None,
):
    """Fully synthesized Primary TCP session handler (reads ZERO *_primary.raw files)."""
    global _SESSION_GEN
    with _SESSION_GEN_LOCK:
        _SESSION_GEN += 1
        my_session_gen = _SESSION_GEN

    def log(msg: str):
        if log_fn is not None:
            log_fn(msg)
        else:
            print(msg, flush=True)

    world_key = world_entry.get("name", "hub_live")
    store = get_template_store()
    cfg = store.entry_cfg
    t_mode = str(world_entry.get("terrain_mode") or "raw")
    is_hub_live = (server_port == 37012) and bool(store.hub_live_world)
    is_hybrid_world = (not is_hub_live) and (t_mode == "hybrid_world")

    writer = twn_stream.WorldStreamWriter(conn, log)
    writer.start()
    # 1. Pre-gate handshake immediately (clears client version-check before any heavy terrain/cache work)
    token20 = base64.b64decode(cfg["pcaps_token20_b64"])
    writer.plan_frame(0, twn_stream.build_frame_plain([(0x0C66AF4F, pc.encode_common_ack())]), delay=0.005)
    writer.plan_frame(
        0,
        twn_stream.build_frame_plain([(0x096A7293, pc.encode_protocol_caps(token20, int(cfg["pcaps_flags"])))]),
        delay=0.005,
    )
    writer.plan_frame(
        0,
        twn_stream.build_frame_plain([(0x03596F29, pc.encode_session_seed(int(cfg["seed_val"])))]),
        delay=0.005,
    )

    hub_excluded_chunks: set[tuple[int, int]] = set()
    cap_map: dict | None = None
    aux_val = world_entry.get("aux_path") or world_entry.get("aux")
    if (is_hub_live or is_hybrid_world) and aux_val:
        try:
            if isinstance(aux_val, str):
                aux_list = [p.strip() for p in aux_val.split(";") if p.strip()]
            else:
                aux_list = [str(p).strip() for p in aux_val if p]
            resolved_aux = [
                p if (os.path.isabs(p) or os.path.exists(p)) else os.path.join(world_state.ASSETS_DIR, p)
                for p in aux_list
                if p
            ]
            if resolved_aux:
                _, cap_map = world_terrain.load_captured_chunk_map(resolved_aux)
                if is_hub_live and cap_map:
                    hub_excluded_chunks = set(cap_map.keys())
        except Exception:
            cap_map = None
            hub_excluded_chunks = set()
    biome_key = str(
        world_entry.get("biome")
        or world_terrain.WORLD_BIOME_BY_PORT.get(server_port, "highlands")
    )
    aoi_safe_radius = 55.0 if is_hub_live else 20.0
    aoi_min_y = 4 if (cap_map and not is_hub_live) else (72 if is_hub_live else 90)
    aoi_r_spawn = 96.0 if is_hub_live else 112.0
    aoi_r_despawn = 130.0 if is_hub_live else 156.0
    is_proc_world = (t_mode in ("proc", "hybrid_world")) or (
        not is_hub_live
        and os.environ.get("TROVE_PROC_TERRAIN", "0") == "1"
        and t_mode != "raw"
    )
    default_sp_x, default_sp_z = world_terrain.WORLD_SPAWNS_BY_PORT.get(
        server_port, (world_terrain.DEFAULT_SPAWN_X, world_terrain.DEFAULT_SPAWN_Z)
    )
    default_sp_y = getattr(world_terrain, "WORLD_SPAWN_Y_BY_PORT", {}).get(server_port)
    terrain_gen = world_terrain.get_world_chunk_cache(
        world_key,
        default_sp_x,
        default_sp_z,
        biome=biome_key,
        captured_chunks=cap_map,
    ).generator
    cc_init = getattr(terrain_gen, "_chunk_cache", None)
    if cap_map and not is_hub_live and cc_init is not None:
        aoi_min_y = int(cc_init.captured_sea_threshold()) + 1
    acct_dict = dict(account_info or {})
    acct_id = int(acct_dict.get("account_id") or 1)
    player_display_name = str(acct_dict.get("username") or os.environ.get("TROVE_PLAYER_NAME", "cn_player")).strip() or "cn_player"
    save_player_slug = re.sub(r'[\\/:*?"<>|\s]+', "_", player_display_name) or "cn_player"
    if save_player_slug.lower() == "localplayer" and acct_id == 1:
        save_player_slug = "intl_player" if world_state.comp40_is_intl() else "cn_player"
        player_display_name = save_player_slug
    lp_eid_override = 0x99E05 if acct_id <= 1 else (0x99E05 + acct_id * 0x100)
    mgr = world_state.WorldStateManager(
        store,
        world_key=world_key,
        player_name=save_player_slug,
    )
    if acct_id > 1:
        mgr._next_eid = max(int(getattr(mgr, "_next_eid", 0x900000)), 0x900000 + acct_id * 0x10000)
    mp_registered = [False]
    mp_seen_peers: dict[int, dict] = {}
    _mp_rec_ref: list[dict | None] = [None]

    def _refresh_mp_stats():
        rec = _mp_rec_ref[0]
        if rec is None:
            return
        g_lbls = "/".join(
            f"{s}:T{int(mgr.equipped_gear[s].get('rarity_tier', 0))}★{int(mgr.equipped_gear[s].get('forge_stars', 0))}(PR{int(mgr.equipped_gear[s].get('pr', 0))})"
            for s in ("weapon", "hat", "face", "ring") if s in mgr.equipped_gear
        )
        with ONLINE_WORLD_PLAYERS_LOCK:
            rec["class_id"] = int(mgr.active_class_id)
            rec["level"] = int(mgr.level)
            rec["xp"] = int(mgr.xp)
            rec["xp_next"] = int(mgr.xp_next)
            rec["power_rank"] = int(mgr.power_rank)
            rec["mastery_rank"] = int(getattr(mgr, "mastery_rank", 1))
            rec["styles_count"] = len(getattr(mgr, "style_unlocks", []) or ())
            rec["flux"] = int(mgr.flux)
            rec["glim"] = int(mgr.glim)
            rec["max_hp"] = int(mgr.max_hp)
            rec["attack_power"] = int(mgr.attack_power)
            rec["gear_summary"] = g_lbls

    def _refresh_mp_appearance():
        rec = _mp_rec_ref[0]
        if rec is None:
            return
        cur_cid = int(mgr.active_class_id)
        cur_eq = dict(mgr.equipped_collections.get(str(cur_cid), {}))
        ch, cf, cw = world_state._extract_equipped_styles(cur_eq)
        with ONLINE_WORLD_PLAYERS_LOCK:
            rec["class_id"] = cur_cid
            rec["level"] = int(mgr.level)
            rec["xp"] = int(mgr.xp)
            rec["xp_next"] = int(mgr.xp_next)
            rec["power_rank"] = int(mgr.power_rank)
            rec["max_hp"] = int(mgr.max_hp)
            rec["attack_power"] = int(mgr.attack_power)
            rec["costume"] = cur_eq.get("costume") or ""
            rec["helm_bp"] = "" if mgr.hidden_slots.get("4") else (ch or "")
            rec["face_bp"] = "" if mgr.hidden_slots.get("5") else (cf or "")
            rec["weapon_bp"] = cw or ""
            rec["hide_weapons"] = bool(mgr.hidden_slots.get("0"))
            rec["hide_hat"] = bool(mgr.hidden_slots.get("4"))
            rec["mounted"] = bool(mgr.mounted)
            rec["mount_prefab"] = mgr.mount_prefab or ""
            rec["wings_prefab"] = mgr.wings_prefab or ""
            rec["gliding"] = bool(mgr.gliding)
            rec["app_ver"] = int(rec.get("app_ver", 1)) + 1

    def _refresh_mp_pos(nx: float, ny: float, nz: float, yaw_v: float, *, moving: bool | None = None, vx: float = 0.0, vy: float = 0.0, vz: float = 0.0):
        rec = _mp_rec_ref[0]
        if rec is None:
            return
        with ONLINE_WORLD_PLAYERS_LOCK:
            rec["x"] = float(nx)
            rec["y"] = float(ny)
            rec["z"] = float(nz)
            rec["yaw"] = float(yaw_v)
            rec["vx"] = float(vx)
            rec["vy"] = float(vy)
            rec["vz"] = float(vz)
            if moving is not None:
                rec["is_moving"] = bool(moving)
                if moving:
                    rec["last_move_t"] = time.time()
    w_diff = mgr.set_world_difficulty(server_port, biome_key)
    sanitizer = store_sanitizer or _get_cached_sanitizer(store_catalog)

    cn_gate_ev = threading.Event()
    world_entry["_cn_gate_event"] = cn_gate_ev
    stop_event = threading.Event()

    c2s_seen: list[int] = []
    c2s_count = [0]
    t_conn = time.time()

    had_save = os.path.isfile(mgr._profile_path()) or os.path.isfile(mgr._save_path())
    load_default_y = None if is_proc_world else default_sp_y
    px, py, pz = mgr.load_player_pos(terrain_gen, default_sp_x, default_sp_z, default_y=load_default_y)
    # Relocate legacy out-of-bounds procedural saves (e.g. ~(0,0)) into hybrid captured terrain region
    if is_hybrid_world and cap_map:
        sp_ck = (world_terrain.snap_chunk(px), world_terrain.snap_chunk(pz))
        if sp_ck not in cap_map and math.hypot(px - default_sp_x, pz - default_sp_z) > 640.0:
            px, pz = float(default_sp_x), float(default_sp_z)
            try:
                sinfo_h = terrain_gen.surface_info_at(int(math.floor(px)), int(math.floor(pz)))
                py = float(sinfo_h.get("y", default_sp_y or 100.0)) + 1.5
            except Exception:
                py = float(default_sp_y or 100.0)
    mgr.mounted = False
    mgr.gliding = False
    mgr.mount_slot = None
    mgr.is_dead = False
    mgr.respawn_at = 0.0
    # Publish initial spawn position early so Aux starts streaming around saved/spawn chunk
    peer_ip = _peer_ip(conn)
    if mgr.claimed_cornerstone and mgr.cornerstone_blueprint_voxels:
        cc_saved = mgr.claimed_cornerstone
        cx_sv = int(cc_saved.get("chunk_x", 0))
        cy_sv = int(cc_saved.get("cy", 85))
        cz_sv = int(cc_saved.get("chunk_z", 0))
        saved_vox = world_state.sanitize_cornerstone_voxels(mgr.cornerstone_blueprint_voxels)
        mgr.cornerstone_blueprint_voxels = saved_vox
        cs_place = [
            (cx_sv + int(r[0]), cy_sv + int(r[1]), cz_sv + int(r[2]), int(r[3]), int(r[4]), int(r[5]) if len(r) > 5 else 0)
            for r in saved_vox
        ]
        if cs_place:
            world_terrain.apply_world_voxels(server_port, "", cs_place)
    world_terrain.set_session_spawn(server_port, peer_ip, px, pz)
    aux_ready_ev = world_terrain.begin_primary_world_init(server_port, peer_ip)
    world_terrain.publish_player_position(server_port, peer_ip, px, py, pz)

    cap_desc = f"hybrid_cap={len(cap_map)}" if cap_map else "纯程序化"
    log(
        f"[{tag}] ★ [C3-SYNTH] 启动全动态合成世界 [{world_key}] "
        f"({w_diff['label']} · PR {w_diff['pr']}) @ ({px:.1f}, {py:.1f}, {pz:.1f}) ({cap_desc})"
    )

    state_lock = threading.RLock()
    # 461 的 CID=40 槽 key 由 world_state 的进程级追踪器统一分配（spawn 建首段、
    # 每次切职/换装换新段并墓碑旧段），这里不再自算数量。
    player_state = {
        "x": px,
        "y": py,
        "z": pz,
        "saved_x": px,
        "saved_z": pz,
        "save_dirty": False,
        "lp_eid": 0x99E05,
        "aim_dir": (0.0, 0.0, 1.0),
        "yaw": 0.0,
        "last_rot_t": 0.0,
        "last_env_dmg_t": 0.0,
        "last_refill_t": 0.0,
        "last_recall_t": 0.0,
        "last_portal_switch_t": 0.0,
        "last_skill_cast": {"kind": "", "t": 0.0},
        "last_flushed_aim_cast": {"t": 0.0, "skind": "", "prefab": ""},
    }
    pending_cast = {
        "active": False,
        "t": 0.0,
        "timeout": 0.08,
        "sname": "",
        "bdmg": 0,
        "ecost": 0,
        "skind": "basic",
        "prefab": "",
        "is_bomb": False,
    }
    worldmap_dng_index: dict[str, tuple[int, int, int, int]] = {}
    last_aoi_x, last_aoi_z = px, pz
    gate_timeout = float(os.environ.get("TROVE_SYNTH_GATE_TIMEOUT", "15.0"))

    def teleport_player_clean(
        cur_lp_eid: int,
        tx_t: float,
        ty_t: float,
        tz_t: float,
        *,
        toast_msg: str = "",
        extra_msgs: list[tuple[int, bytes]] | None = None,
        label: str = "Teleport",
    ):
        """Synchronously teleport player + pet + AOI entities + ChunkPresenceGrid with zero falling/stale-chunk bugs."""
        nonlocal last_aoi_x, last_aoi_z
        tx_f, ty_f, tz_f = float(tx_t), float(ty_t), float(tz_t)
        with state_lock:
            mgr.cancel_recall()
            player_state["x"] = tx_f
            player_state["y"] = ty_f
            player_state["z"] = tz_f
            player_state["saved_x"] = tx_f
            player_state["saved_z"] = tz_f
            player_state["save_dirty"] = False
            last_aoi_x, last_aoi_z = tx_f, tz_f
            mgr.save_player_pos(tx_f, ty_f, tz_f)
            pos_snap = {eid_k: (ent_v.x, ent_v.y, ent_v.z) for eid_k, ent_v in mgr.active_entities.items()}
            tp_spawns, tp_despawns = mgr.update_aoi_entities(
                tx_f, tz_f, terrain_gen,
                spawn_x=(default_sp_x if is_hub_live else terrain_gen.spawn_x),
                spawn_z=(default_sp_z if is_hub_live else terrain_gen.spawn_z),
                r_spawn=aoi_r_spawn, r_despawn=aoi_r_despawn,
                safe_radius=aoi_safe_radius, min_ground_y=aoi_min_y, biome_key=biome_key,
                excluded_chunks=hub_excluded_chunks,
            )
            tp_cpg = mgr.update_cpg_for_pos(tx_f, tz_f, chunk_radius=13)
            cur_yaw_t = float(player_state.get("yaw", 0.0))
            pet_tp: list[tuple[int, bytes]] = []
            if mgr.active_pet is not None:
                p_ent = mgr.active_pet
                p_ent.x, p_ent.y, p_ent.z = tx_f + 1.2, ty_f + 0.6, tz_f + 1.2
                pet_tp.append((0x06A9613B, build_teleport_to_rpc(p_ent.eid, p_ent.x, p_ent.y, p_ent.z, p_ent.yaw)))
        world_terrain.publish_player_position(server_port, peer_ip, tx_f, ty_f, tz_f)
        _refresh_mp_pos(tx_f, ty_f, tz_f, cur_yaw_t, moving=False)
        out_tp: list[tuple[int, bytes]] = list(extra_msgs or ())
        if tp_cpg:
            out_tp.append((0x087837A2, tp_cpg))
        out_tp.append((0x06A9613B, build_teleport_to_rpc(cur_lp_eid, tx_f, ty_f, tz_f, cur_yaw_t)))
        out_tp.append((0x06A9613B, build_play_claim_effect_rpc(cur_lp_eid)))
        out_tp.extend(pet_tp)
        for d_eid in tp_despawns:
            out_tp.append(_despawn_msg_for_pos(d_eid, *pos_snap.get(d_eid, (tx_f, ty_f, tz_f))))
        for _, sb in tp_spawns:
            out_tp.append((0x0C31A170, sb))
        if toast_msg:
            out_tp.append((0x06A9613B, build_on_queued_text_items_rpc(cur_lp_eid, [(toast_msg, 1)])))
        writer.inject(out_tp, label=label)

    def _find_rally_dungeon_dest(cur_rx: float, cur_rz: float) -> tuple[tuple[float, float, float] | None, str]:
        """Resolve nearest uncleared Adventure dungeon exterior spot (or fallback combat target)."""
        if is_hub_live or not hasattr(terrain_gen, "get_dungeon_sites_near"):
            return None, ""
        sea_r = terrain_gen.local_sea_level() if hasattr(terrain_gen, "local_sea_level") else 89
        d_all = terrain_gen.get_dungeon_sites_near(cur_rx, cur_rz, radius=900.0)
        cands_u = []
        cands_any = []
        for d_item in d_all:
            dcx, dcz = float(d_item["cx"]) + 0.5, float(d_item["cz"]) + 0.5
            dist_d = math.hypot(dcx - cur_rx, dcz - cur_rz)
            if dist_d < 35.0:
                continue
            did_d = str(d_item.get("dungeon_id") or "")
            rec_d = (dist_d, d_item)
            cands_any.append(rec_d)
            if did_d not in mgr.cleared_dungeons:
                cands_u.append(rec_d)
        pool_r = cands_u or cands_any
        pool_r.sort(key=lambda x: (0 if 45.0 <= x[0] <= 500.0 else 1, x[0]))
        if not pool_r:
            return None, ""
        idx_r = mgr._rally_cursor % len(pool_r)
        mgr._rally_cursor += 1
        _dval, pick_d = pool_r[idx_r]
        dcx, dcz = float(pick_d["cx"]) + 0.5, float(pick_d["cz"]) + 0.5
        ang_r = math.atan2(cur_rz - dcz, cur_rx - dcx)
        off_r = float(max(int(pick_d.get("rx", 16)), int(pick_d.get("rz", 16)))) + 6.0
        lx_r = dcx + math.cos(ang_r) * off_r
        lz_r = dcz + math.sin(ang_r) * off_r
        spot_r = (
            terrain_gen.find_walkable_spot(
                lx_r, lz_r, max_radius=12, min_y=max(4, sea_r + 1), avoid_obstacles=True
            )
            if hasattr(terrain_gen, "find_walkable_spot")
            else None
        )
        if spot_r is not None:
            dest = (float(spot_r[0]), float(spot_r[1]) + 1.0, float(spot_r[2]))
        else:
            fy_r, _, _ = terrain_gen.height_at(int(math.floor(lx_r)), int(math.floor(lz_r)))
            dest = (float(lx_r), float(max(sea_r + 2, fy_r)) + 1.0, float(lz_r))
        desc = f"副本 {pick_d.get('template_id') or pick_d.get('dungeon_id')} (★{pick_d.get('tier', 1)})"
        return dest, desc

    def _run_forge_upgrade(cur_lp_eid: int, slot_kind: str = "", label: str = "ForgeUpgrade", target_eid: int = 0):
        """Execute gear forging under `state_lock` and push live CID=7, bag/currency delta & toast."""
        with state_lock:
            res = mgr.forge_upgrade_slot(slot_kind)
            if res.get("ok"):
                c7_f = world_state.patch_lp_cid7_stats(
                    mgr._get_lp_comp_bytes(7), mgr.player_stats, max_flasks=mgr.max_flask_charges
                )
                hp_now = int(mgr.hp)
                bag_d = mgr.build_session_bag_deltas()
                cub_f, crd_f = mgr.cubits, mgr.credits
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
            else:
                c7_f = b""
                hp_now = int(mgr.hp)
                bag_d = []
                cub_f, crd_f = mgr.cubits, mgr.credits
        if res.get("ok"):
            comps_f = [pc.Component(83, world_state.build_store_currency_comp83_delta(cub_f, crd_f))]
            if c7_f:
                comps_f.append(pc.Component(7, c7_f))
            for cid_b, blob_b in bag_d:
                comps_f.append(pc.Component(cid_b, blob_b))
            f_msgs: list[tuple[int, bytes]] = []
            if target_eid > 0:
                f_msgs.append((0x06A9613B, build_game_rpc(cur_lp_eid, "BeginInteraction", rpc_codec.arg_u64(target_eid))))
            f_msgs.extend([
                (0x0C814638, pc.encode_component_delta(cur_lp_eid, comps_f)),
                (0x06A9613B, build_set_health_local_rpc(cur_lp_eid, hp_now)),
                (0x06A9613B, build_play_claim_effect_rpc(cur_lp_eid)),
                (0x06A9613B, build_on_queued_text_items_rpc(cur_lp_eid, res["toasts"])),
            ])
            if target_eid > 0:
                f_msgs.append((0x06A9613B, build_game_rpc(cur_lp_eid, "EndInteraction", b"")))
            writer.inject(f_msgs, label=label)
            _refresh_mp_stats()
            log(f"[{tag}] [Forge] ⚒ {res['toasts'][0][0]}")
        else:
            err_msgs: list[tuple[int, bytes]] = []
            if target_eid > 0:
                err_msgs.append((0x06A9613B, build_game_rpc(cur_lp_eid, "BeginInteraction", rpc_codec.arg_u64(target_eid))))
            err_msgs.append((0x06A9613B, build_on_queued_text_items_rpc(cur_lp_eid, res["toasts"])))
            if target_eid > 0:
                err_msgs.append((0x06A9613B, build_game_rpc(cur_lp_eid, "EndInteraction", b"")))
            writer.inject(err_msgs, label="ForgeInsufficient")
            log(f"[{tag}] [Forge] {res['toasts'][0][0]}")

    def _run_craft_recipe(cur_lp_eid: int, hint: str, qty: int = 1, label: str = "BeginCrafting"):
        """Execute workbench / chat crafting under `state_lock` and push live deltas + XP."""
        with state_lock:
            prior_cols = list(mgr.unlocked_collections)
            res = mgr.craft_recipe(hint, qty=qty)
            if not res.get("ok", True):
                err_toasts = list(res.get("toasts") or ())
            else:
                err_toasts = []
                b_dels = mgr.build_session_bag_deltas()
                col_d = (
                    world_state.build_collection_unlock_delta([res["target"]], existing_collections=prior_cols)
                    if res.get("is_collection") else b""
                )
                c7_c = (
                    world_state.patch_lp_cid7_stats(mgr._get_lp_comp_bytes(7), mgr.player_stats, max_flasks=mgr.max_flask_charges)
                    if res.get("stats_changed") else b""
                )
                hp_c = int(mgr.hp)
                cub_c, crd_c = mgr.cubits, mgr.credits
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
        if err_toasts:
            writer.inject([(0x06A9613B, build_on_queued_text_items_rpc(cur_lp_eid, err_toasts))], label="CraftInsufficient")
            log(f"[{tag}] [Craft] {err_toasts[0][0]}")
            return
        comps_c = [pc.Component(83, world_state.build_store_currency_comp83_delta(cub_c, crd_c))]
        for cid_b, blob_b in b_dels:
            comps_c.append(pc.Component(cid_b, blob_b))
        if col_d:
            comps_c.append(pc.Component(222, col_d))
        if c7_c:
            comps_c.append(pc.Component(7, c7_c))
        msgs_c: list[tuple[int, bytes]] = [
            (0x0C814638, pc.encode_component_delta(cur_lp_eid, comps_c)),
            (0x06A9613B, build_play_claim_effect_rpc(cur_lp_eid)),
            (0x06A9613B, build_on_queued_text_items_rpc(cur_lp_eid, res["toasts"])),
        ]
        if c7_c:
            msgs_c.append((0x06A9613B, build_set_health_local_rpc(cur_lp_eid, hp_c)))
        writer.inject(msgs_c, label=label)
        if int(res.get("xp", 0)) > 0:
            emit_grant_xp(int(res["xp"]), cur_lp_eid)
        _refresh_mp_stats()
        log(f"[{tag}] [Craft] 🔨 制作完成 -> {res['target']} ×{res['qty']}")

    def execute_homeworld_recall(cur_lp_eid: int):
        """Return to Hub world (or Hub plaza spawn if already on Hub)."""
        now_hr = time.time()
        with state_lock:
            if (now_hr - float(player_state.get("last_recall_t", 0.0))) < 2.5:
                return
            player_state["last_recall_t"] = now_hr
        if is_hub_live or server_port == 37012:
            tx_h, ty_h, tz_h = float(default_sp_x), 86.5, float(default_sp_z)
            pet_tp_h: list[tuple[int, bytes]] = []
            with state_lock:
                mgr.cancel_recall()
                f_old_hr = mgr.cancel_fishing()
                was_mnt_hr = bool(mgr.mounted or mgr.gliding)
                if was_mnt_hr:
                    mgr.mounted = False
                    mgr.gliding = False
                    mgr.mount_slot = None
                cur_yaw_hr = float(player_state.get("yaw", 0.0))
                player_state["x"] = tx_h
                player_state["y"] = ty_h
                player_state["z"] = tz_h
                player_state["saved_x"] = tx_h
                player_state["saved_z"] = tz_h
                player_state["save_dirty"] = False
                mgr.save_player_pos(tx_h, ty_h, tz_h)
                if mgr.active_pet is not None:
                    pr_h = mgr.active_pet
                    pr_h.x, pr_h.y, pr_h.z = tx_h + 1.2, ty_h + 0.6, tz_h + 1.2
                    pet_tp_h.append((0x06A9613B, build_teleport_to_rpc(pr_h.eid, pr_h.x, pr_h.y, pr_h.z, pr_h.yaw)))
            world_terrain.publish_player_position(server_port, peer_ip, tx_h, ty_h, tz_h)
            r_msgs: list[tuple[int, bytes]] = [
                (0x06A9613B, build_teleport_to_rpc(cur_lp_eid, tx_h, ty_h, tz_h, cur_yaw_hr)),
                (0x06A9613B, build_play_claim_effect_rpc(cur_lp_eid)),
                (0x06A9613B, build_cooldown_complete_rpc(cur_lp_eid, "ability_homeworld")),
                (0x06A9613B, build_game_rpc(cur_lp_eid, "EndInteraction", b"")),
            ]
            if was_mnt_hr:
                r_msgs.insert(0, (0x0C814638, pc.encode_component_delta(
                    cur_lp_eid, [pc.Component(81, world_state.build_comp81_mounted(False))]
                )))
            r_msgs.extend(pet_tp_h)
            r_msgs.extend(_fishing_cancel_msgs(cur_lp_eid, f_old_hr))
            writer.inject(r_msgs, label="RecallHubSpawn")
            log(f"[{tag}] [Recall] ★ 已传送回主城广场出生点 ({tx_h:.1f}, {ty_h:.1f}, {tz_h:.1f})")
            return
        if homeworld_cb is not None:
            with state_lock:
                mgr.cancel_recall()
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                player_state["save_dirty"] = False
            writer.inject([
                (0x06A9613B, build_play_claim_effect_rpc(cur_lp_eid)),
                (0x06A9613B, build_cooldown_complete_rpc(cur_lp_eid, "ability_homeworld")),
            ], label="RecallHomeworldFX")
            log(f"[{tag}] [Recall] ★ 触发 H 键回城 -> 传送回主城 (:37012)")
            homeworld_cb()

    def world_sim_thread():
        try:
            # Wait for client Game+0x2c=4 entry readiness (0x0f99ae77 / 0x0e7f02ac) unless --no-gate
            t0 = time.time()
            if "--no-gate" not in sys.argv:
                while (
                    not stop_event.is_set()
                    and 0x0F99AE77 not in c2s_seen
                    and 0x0E7F02AC not in c2s_seen
                    and time.time() - t0 < gate_timeout
                ):
                    time.sleep(0.02)
            timed_out_gate = (
                not stop_event.is_set()
                and "--no-gate" not in sys.argv
                and 0x0F99AE77 not in c2s_seen
                and 0x0E7F02AC not in c2s_seen
            )
            with _SESSION_GEN_LOCK:
                cur_gen_chk = _SESSION_GEN
            if timed_out_gate and (len(c2s_seen) == 0 or cur_gen_chk > my_session_gen):
                log(
                    f"[{tag}] [C3-SYNTH Gate] ✗ 孤儿/过期连接中止 "
                    f"(c2s={len(c2s_seen)}, gen={my_session_gen}/{cur_gen_chk})，跳过陈旧世界下发"
                )
                stop_event.set()
            else:
                log(f"[{tag}] [C3-SYNTH Gate] c2s={len(c2s_seen)} 种 / 等 {time.time() - t0:.2f}s → 下发合成世界状态")
        finally:
            cn_gate_ev.set()

        try:
            if stop_event.is_set():
                return
            time.sleep(0.002)

            # 2. WorldConfig + ChunkPresenceGrid + WorldTimeSync
            hub_wcfg_bytes = (
                base64.b64decode(store.hub_live_world["world_config_body_b64"])
                if store.hub_live_world
                else b""
            )
            wcfg_key = str(
                world_entry.get("key")
                or {
                    37021: "adv_live",
                    37020: "adventure",
                    37025: "adv2_live",
                    37029: "geode",
                    37011: "shadow",
                }.get(server_port, world_key)
            )
            if is_hub_live and hub_wcfg_bytes:
                wcfg_body = hub_wcfg_bytes
                with state_lock:
                    cgrid_body = mgr.build_initial_cpg_msg(px, pz, chunk_radius=13)
            elif is_proc_world:
                adv_wcfg_bytes = base64.b64decode(cfg["world_config_body_b64"])
                w_ztag = str(mgr.world_difficulty.get("zone_level") or "")
                if t_mode == "proc":
                    wcfg_body = world_state.build_world_config_for_generator(
                        terrain_gen, adv_wcfg_bytes, world_title=wcfg_key, zone_level_tag=w_ztag
                    )
                else:
                    cap_wcfg = world_state.get_captured_world_config_20261122(wcfg_key)
                    wcfg_body = cap_wcfg or world_state.build_world_config_for_generator(
                        terrain_gen, adv_wcfg_bytes, world_title=wcfg_key, zone_level_tag=w_ztag
                    )
                with state_lock:
                    cgrid_body = mgr.build_initial_cpg_msg(px, pz, chunk_radius=13)
            else:
                wcfg_body = base64.b64decode(cfg["world_config_body_b64"])
                with state_lock:
                    cgrid_body = mgr.build_initial_cpg_msg(px, pz, chunk_radius=13)
            wt, phase = mgr.current_world_times()
            wsync_body = pc.encode_world_time_sync(
                mgr.world_id, wt, day_len=mgr.day_len, day_phase=phase, flag2=(3, 2)
            )
            writer.plan_frame(0, twn_stream.build_frame_plain([(0x019F2382, wcfg_body)]), delay=0.0)
            writer.plan_frame(
                0,
                twn_stream.build_frame_plain([(0x087837A2, cgrid_body), (0x004DBA16, wsync_body)]),
                delay=0.0,
            )

            # 3. Synthesized Services (supports C2 CROPPING via TROVE_SYNTH_SVC_MASK)
            svc_mask = _parse_svc_mask_env()
            worldmap_c306: bytes | None = None
            if not is_hub_live and is_proc_world and hasattr(terrain_gen, "get_dungeon_sites_near"):
                all_dngs = getattr(terrain_gen, "_cached_worldmap_dngs", None)
                if all_dngs is None:
                    all_dngs = terrain_gen.get_dungeon_sites_near(
                        float(getattr(terrain_gen, "spawn_x", default_sp_x)),
                        float(getattr(terrain_gen, "spawn_z", default_sp_z)),
                        radius=1400.0,
                    )
                    terrain_gen._cached_worldmap_dngs = all_dngs
                eff_dngs = all_dngs
                if cap_map:
                    filtered_dngs = []
                    for d_item in all_dngs:
                        dx_w = int(math.floor(float(d_item.get("cx", d_item.get("x", 0.0)))))
                        dz_w = int(math.floor(float(d_item.get("cz", d_item.get("z", 0.0)))))
                        cx_w, cz_w = (dx_w >> 4) << 4, (dz_w >> 4) << 4
                        if (cx_w, cz_w) in cap_map:
                            if not terrain_gen.surface_info_at(dx_w, dz_w).get("dry", True):
                                continue
                        filtered_dngs.append(d_item)
                    eff_dngs = filtered_dngs
                with state_lock:
                    cleared_wm = set(mgr.cleared_dungeons)
                worldmap_c306, dng_idx_map = world_state.build_worldmap_dungeon_comp306(
                    eff_dngs, cleared_ids=cleared_wm,
                )
                worldmap_dng_index.clear()
                worldmap_dng_index.update(dng_idx_map)
            svc_msgs = store.build_service_msgs(
                svc_mask=svc_mask,
                worldmap_c306=worldmap_c306,
                clear_world_quests=(not is_hub_live and is_proc_world),
            )
            for i in range(0, len(svc_msgs), 13):
                batch = [(0x08A6C239, b) for _, _, b in svc_msgs[i:i + 13]]
                writer.plan_frame(0, twn_stream.build_frame_plain(batch), delay=0.0)

            # 4. Synthesized LocalPlayer + Privilege RPC
            lp_cids = _parse_lp_cids_env()
            with state_lock:
                init_unlocked = list(mgr.unlocked_products)
            lp_eid, lp_body = store.build_local_player_msg(
                px,
                py,
                pz,
                eid_override=lp_eid_override,
                allowed_cids=lp_cids,
                cubits=mgr.cubits,
                credits=mgr.credits,
                class_id=mgr.active_class_id,
                unlocked_products=init_unlocked,
                equipped_collections=mgr.equipped_collections,
                mount_prefab=mgr.mount_prefab,
                wings_prefab=mgr.wings_prefab,
                unlocked_collections=list(mgr.unlocked_collections),
                flask_charges=mgr.flask_charges,
                max_flask_charges=mgr.max_flask_charges,
                world_time=wt,
                bag_slots_203=mgr.bag_slots_203,
                bag_slots_201=mgr.bag_slots_201,
                marketplace_slots=mgr.marketplace_slots,
                hidden_slots=dict(mgr.hidden_slots),
                class_levels=dict(mgr.class_levels),
                class_xp=dict(mgr.class_xp),
                player_stats=dict(mgr.player_stats),
            )
            lp_body = _patch_lp_body_cid0_name(lp_body, player_display_name)
            player_state["lp_eid"] = lp_eid
            priv_rpc = build_set_privilege_rpc(lp_eid, base64.b64decode(cfg["set_priv_rpc_args_b64"]))
            writer.plan_frame(
                0,
                twn_stream.build_frame_plain([(0x08CB1808, lp_body), (0x06A9613B, priv_rpc)]),
                delay=0.0,
            )
            writer.flush_plan(timeout=2.0)
            log(
                f"[{tag}] [C3-SYNTH] 已下发 WorldConfig + Services({len(svc_msgs)}) + "
                f"LocalPlayer(eid=0x{lp_eid:x}, cids={len(lp_cids) if lp_cids else len(store.get_all_lp_cids())})"
            )
        finally:
            aux_ready_ev.set()

        # 5. Grounded Outpost Props + Initial AOI Mobs/Chests + AI Players
        if is_hub_live and store.hub_live_world:
            hub_ents = list(store.hub_live_world.get("entities") or ())
            is_intl_mode = world_state.comp40_is_intl()
            with state_lock:
                mgr.outpost_ready = True
                all_init = []
                for e in hub_ents:
                    he = int(e["eid"])
                    hp_f = str(e.get("prefab") or "")
                    if (not is_intl_mode) and hp_f and (not world_state.is_cn1044_valid_prefab(hp_f)):
                        continue
                    hx = float(e.get("x", px))
                    hy = float(e.get("y", py))
                    hz = float(e.get("z", pz))
                    mgr.active_entities[he] = world_state.LiveEntity(
                        he, "hub", hp_f, ("hub", he), hx, hy, hz, {}, max_hp=999999
                    )
                    all_init.append((he, base64.b64decode(e["body_b64"])))
                hub_cs_spawns = mgr.ensure_hub_cornerstones(terrain_gen)
                hub_portal_spawns = [] if is_intl_mode else mgr.ensure_hub_cn1044_portals(terrain_gen)
                hub_fix_spawns: list[tuple[int, bytes]] = []
                if not is_intl_mode:
                    existing_hub_lbls = {str(getattr(v, "label", "") or "").lower() for v in mgr.active_entities.values()}
                    props_h = {str(p.get("label") or "").lower(): p for p in store.archetypes.get("outpost_props", [])}
                    for fix_lbl, fx_h, fy_h, fz_h in (
                        ("placeable/refiller_healthflask_interactive", 62.5, 86.0, 68.5),
                        ("placeable/friendstone_interactive", 72.5, 86.0, 68.5),
                    ):
                        if any(fix_lbl in el for el in existing_hub_lbls):
                            continue
                        fprop = props_h.get(fix_lbl)
                        if not fprop:
                            continue
                        feid_h = mgr.alloc_eid()
                        fent_h = world_state.LiveEntity(
                            feid_h, "outpost", fix_lbl, ("hub_fix", fix_lbl),
                            fx_h, fy_h, fz_h, fprop, max_hp=999999, ground_y=fy_h,
                        )
                        mgr.active_entities[feid_h] = fent_h
                        hub_fix_spawns.append((feid_h, mgr._spawn_msg_for_entity(fent_h)))
                ai_spawns = mgr.ensure_ai_players(
                    terrain_gen, default_sp_x, default_sp_z, is_hub_live=True, biome_key=biome_key
                )
                pet_spawns, _ = mgr.sync_equipped_pet(px, py, pz, float(player_state.get("yaw", 0.0)))
            combined_ent = (
                all_init
                + hub_fix_spawns
                + [(cs.eid, b) for cs, b in hub_cs_spawns]
                + [(pe.eid, pb) for pe, pb in hub_portal_spawns]
                + pet_spawns
            )
            for i in range(0, len(combined_ent), 20):
                batch = [(0x0C31A170, b) for _, b in combined_ent[i:i + 20]]
                writer.plan_frame(0, twn_stream.build_frame_plain(batch), delay=0.0)
            for i in range(0, len(ai_spawns), 2):
                batch = [(0x0E3E4612, ai_b) for _, ai_b in ai_spawns[i:i + 2]]
                writer.plan_frame(0, twn_stream.build_frame_plain(batch), delay=0.0)
            log(f"[{tag}] [C4-SYNTH] 已生成真主城实体 {len(all_init)} 个 + 主城传送门 {len(hub_portal_spawns)} 个 + 主城地基 {len(hub_cs_spawns)} 个 + AI玩家 {len(ai_spawns)} 名 + 宠物 {len(pet_spawns)} 只")
        else:
            with state_lock:
                outpost_spawns = mgr.ensure_outpost(
                    terrain_gen, terrain_gen.spawn_x, terrain_gen.spawn_z, biome_key=biome_key
                )
                aoi_spawns, _ = mgr.update_aoi_entities(
                    px, pz, terrain_gen, terrain_gen.spawn_x, terrain_gen.spawn_z,
                    r_spawn=aoi_r_spawn, r_despawn=aoi_r_despawn,
                    safe_radius=aoi_safe_radius, min_ground_y=aoi_min_y, biome_key=biome_key,
                )
                ai_spawns = mgr.ensure_ai_players(
                    terrain_gen, terrain_gen.spawn_x, terrain_gen.spawn_z, is_hub_live=False, biome_key=biome_key
                )
                pet_spawns, _ = mgr.sync_equipped_pet(px, py, pz, float(player_state.get("yaw", 0.0)))
            all_init = outpost_spawns + aoi_spawns + pet_spawns
            for i in range(0, len(all_init), 20):
                batch = [(0x0C31A170, b) for _, b in all_init[i:i + 20]]
                writer.plan_frame(0, twn_stream.build_frame_plain(batch), delay=0.0)
            for i in range(0, len(ai_spawns), 2):
                batch = [(0x0E3E4612, ai_b) for _, ai_b in ai_spawns[i:i + 2]]
                writer.plan_frame(0, twn_stream.build_frame_plain(batch), delay=0.0)
            log(
                f"[{tag}] [C4-SYNTH] 已动态生成前哨站设施 {len(outpost_spawns)} 个 + "
                f"生态野怪/宝箱 {len(aoi_spawns)} 个 + AI同伴 {len(ai_spawns)} 名"
            )

        # 6. Post-entry Character / Class / Ability / Input Initialization
        time.sleep(0.02)
        if not stop_event.is_set():
            with state_lock:
                init_hp = mgr.hp
                init_en = mgr.energy
                init_cls_id = int(mgr.active_class_id)
                init_fuel = float(mgr.fuel)
                init_max_fuel = float(mgr.max_fuel)

            # 6.1 解除按键锁定与控制激活 (先发 INITIAL_LP_READY_DELTAS_A，0.01s 后发 CID=19=10001e；CN 另附 INITIAL_LP_READY_DELTAS_B)
            unlock_msgs_a = [
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(cid, data) for cid, data in world_state.INITIAL_LP_READY_DELTAS_A]
                ))
            ]
            writer.inject(unlock_msgs_a, label="InputUnlock")
            time.sleep(0.01)
            ready_b = [(19, bytes.fromhex("10001e"))] if world_state.comp40_is_intl() else list(world_state.INITIAL_LP_READY_DELTAS_B)
            unlock_msgs_b = [
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(cid, data) for cid, data in ready_b]
                ))
            ]
            writer.inject(unlock_msgs_b, label="InputReady")

            # 6.2 职业专属技能与外观 Delta (461 已在 LocalPlayer FULL 携带有初始职业完整组件，跳过以避免多余增量和 CN 未知 RPC)
            if not world_state.comp40_is_intl():
                with state_lock:
                    cls_eq = mgr.equipped_collections.get(str(init_cls_id), {})
                    cls_costume = cls_eq.get("costume")
                    cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(cls_eq)
                    eff_h_init = "" if mgr.hidden_slots.get("4") else cur_helmet
                    eff_f_init = "" if mgr.hidden_slots.get("5") else cur_face
                    cls_comps = world_state.build_class_delta_comps(
                        init_cls_id,
                        unlocked_products=list(mgr.unlocked_products),
                        full_c10=True,
                        include_abilities=True,
                        full_delta=True,
                        equipped_costume=cls_costume,
                        equipped_helmet=eff_h_init,
                        equipped_face=eff_f_init,
                        equipped_weapon=cur_weapon or None,
                        hide_weapons=bool(mgr.hidden_slots.get("0")),
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        equipped_collections=dict(mgr.equipped_collections),
                        mount_prefab=mgr.mount_prefab,
                        wings_prefab=mgr.wings_prefab,
                        build_mode=bool(mgr.mode),
                        active_block_id=int(mgr.active_build_block_id),
                        class_levels=dict(mgr.class_levels),
                        class_xp=dict(mgr.class_xp),
                        player_stats=dict(mgr.player_stats),
                        max_flask_charges=mgr.max_flask_charges,
                    )
                class_msgs = [
                    (0x0C814638, pc.encode_component_delta(
                        lp_eid, [pc.Component(cid, data) for cid, data in cls_comps]
                    )),
                    (0x06A9613B, build_on_class_change_complete_rpc(lp_eid)),
                ]
                writer.inject(class_msgs, label=f"ClassActivate:{init_cls_id}")

            # 6.3 属性与状态同步 (血量/能量/血瓶CID230/商城支付通道/登录奖励/已持久化背包)
            with state_lock:
                wt_init, _ = mgr.current_world_times()
                init_fl = float(mgr.flask_charges)
            init_hp_sync = min(init_hp, mgr.max_hp) if init_hp >= mgr.max_hp else init_hp
            rpg_msgs = [
                (0x06A9613B, build_set_health_local_rpc(lp_eid, init_hp_sync)),
                (0x06A9613B, build_set_energy_local_rpc(lp_eid, init_en)),
                (0x06A9613B, build_on_fuel_changed_rpc(lp_eid, init_fl, init_fl)),
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(230, world_state.build_comp230_flask_delta(init_fl, wt_init))]
                )),
                (0x06A9613B, build_handle_payment_methods_rpc(lp_eid)),
                (0x06A9613B, build_on_login_bonus_rpc(lp_eid)),
            ]
            with state_lock:
                init_bag = mgr.build_session_bag_deltas()
                rec_pr_w = int(w_diff.get("rec_pr", 0))
                cur_pr_w = int(mgr.power_rank)
                cur_lv_w = int(mgr.level)
                cur_atk_w = int(mgr.attack_power)
            if world_state.is_authentic_progression() and (not is_hub_live) and cur_pr_w < rec_pr_w:
                rpg_msgs.append((
                    0x06A9613B,
                    build_on_queued_text_items_rpc(
                        lp_eid,
                        [(f"[战力警告] 推荐战力{rec_pr_w}(当前{cur_pr_w})", 1)],
                    ),
                ))
            if init_bag:
                rpg_msgs.append((
                    0x0C814638,
                    pc.encode_component_delta(lp_eid, [pc.Component(c, b) for c, b in init_bag]),
                ))
            writer.inject(rpg_msgs, label="RPGInit")
            cls_title = world_state.CLASS_PROFILES.get(init_cls_id, {}).get("title", f"Class#{init_cls_id}")
            log(f"[{tag}] [RPG-INIT] ★ 角色就绪: 玩家={player_display_name} (aid={acct_id}, eid=0x{lp_eid:x}) 职业=[{init_cls_id}] {cls_title} Lv.{cur_lv_w} PR={cur_pr_w} HP={init_hp} ATK={cur_atk_w} EN={init_en}")
            with state_lock:
                _init_eq = dict(mgr.equipped_collections.get(str(mgr.active_class_id), {}))
                _init_h, _init_f, _init_w = world_state._extract_equipped_styles(_init_eq)
                _gear_lbls = "/".join(
                    f"{s}:T{int(mgr.equipped_gear[s].get('rarity_tier', 0))}★{int(mgr.equipped_gear[s].get('forge_stars', 0))}(PR{int(mgr.equipped_gear[s].get('pr', 0))})"
                    for s in ("weapon", "hat", "face", "ring") if s in mgr.equipped_gear
                )
                _mp_rec = {
                    "eid": int(lp_eid),
                    "account_id": acct_id,
                    "username": player_display_name,
                    "writer": writer,
                    "x": float(player_state["x"]),
                    "y": float(player_state["y"]),
                    "z": float(player_state["z"]),
                    "vx": 0.0,
                    "vy": 0.0,
                    "vz": 0.0,
                    "yaw": float(player_state.get("yaw", 0.0)),
                    "quat": _yaw_to_quat_y(float(player_state.get("yaw", 0.0))),
                    "is_moving": False,
                    "last_move_t": 0.0,
                    "class_id": int(mgr.active_class_id),
                    "level": int(mgr.level),
                    "xp": int(mgr.xp),
                    "xp_next": int(mgr.xp_next),
                    "power_rank": int(mgr.power_rank),
                    "mastery_rank": int(getattr(mgr, "mastery_rank", 1)),
                    "styles_count": len(getattr(mgr, "style_unlocks", []) or ()),
                    "flux": int(mgr.flux),
                    "glim": int(mgr.glim),
                    "max_hp": int(mgr.max_hp),
                    "attack_power": int(mgr.attack_power),
                    "rec_pr": rec_pr_w,
                    "world_key": world_key,
                    "world_label": str(w_diff.get("label") or world_key),
                    "gear_summary": _gear_lbls,
                    "pending_xp": 0,
                    "pending_tp": None,
                    "pending_reset_lv1": False,
                    "pending_forge": None,
                    "pending_craft": None,
                    "pending_dng_tp": False,
                    "costume": _init_eq.get("costume") or "",
                    "helm_bp": _init_h or "",
                    "face_bp": _init_f or "",
                    "weapon_bp": _init_w or "",
                    "hide_weapons": bool(mgr.hidden_slots.get("0")),
                    "hide_hat": bool(mgr.hidden_slots.get("4")),
                    "mounted": bool(mgr.mounted),
                    "mount_prefab": mgr.mount_prefab or "",
                    "wings_prefab": mgr.wings_prefab or "",
                    "gliding": bool(mgr.gliding),
                    "app_ver": 1,
                }
            _mp_rec_ref[0] = _mp_rec
            with ONLINE_WORLD_PLAYERS_LOCK:
                ONLINE_WORLD_PLAYERS.setdefault(int(server_port), {})[int(lp_eid)] = _mp_rec
            mp_registered[0] = True

        # 7. Live World Simulation Loop (Day/Night Sync + Mob Patrol & Combat AI + Energy Regen + Auto-Save)
        last_time_sync = time.time()
        last_ai_tick = time.time()
        last_mp_tick = time.time()
        last_energy_tick = time.time()
        last_fuel_tick = time.time()
        last_hb_tick = time.time()
        last_save_t = time.time()
        last_aip_tick = time.time()
        last_sim_err_t = 0.0
        while not stop_event.is_set():
            time.sleep(0.03)
            now = time.time()
            try:
                flush_cast = None
                do_timed_respawn = False
                do_recall_complete = False
                recall_cancelled_move = False
                with state_lock:
                    if mgr.is_dead and mgr.respawn_at > 0.0 and now >= mgr.respawn_at:
                        do_timed_respawn = True
                    elif mgr.recall_active:
                        do_recall_complete, recall_cancelled_move = mgr.poll_recall_ready(
                            now, player_state["x"], player_state["y"], player_state["z"]
                        )
                    expired_vfx = mgr.pop_expired_vfx(now)
                    due_delayed_vfx = mgr.pop_due_delayed_vfx(now)
                    fish_ev = mgr.poll_fishing(now, player_state["x"], player_state["y"], player_state["z"])
                    loot_settle_msgs = mgr.step_loot_drops(now)
                    due_bombs = mgr.pop_due_bomb_detonations(now)
                    grapple_vels = mgr.step_grapple_pulls(
                        now, player_state["x"], player_state["y"], player_state["z"]
                    )
                    expired_ganda: list[tuple[int, int, int, int, int, int]] = []
                    if mgr._mount_temp_blocks:
                        due_coords = [k for k, exp_t in mgr._mount_temp_blocks.items() if now >= exp_t]
                        for gk in due_coords:
                            mgr._mount_temp_blocks.pop(gk, None)
                            expired_ganda.append((gk[0], gk[1], gk[2], 0, 0, 15))
                    pet_follow_msgs = mgr.step_pet_follow(
                        now,
                        player_state["x"],
                        player_state["y"],
                        player_state["z"],
                        float(player_state.get("yaw", 0.0)),
                        terrain_gen,
                        build_set_velocity_rpc,
                        build_set_rotation_rpc,
                        build_teleport_to_rpc,
                    )
                    if pending_cast["active"] and (now - pending_cast["t"]) >= pending_cast["timeout"]:
                        flush_cast = dict(pending_cast)
                        pending_cast["active"] = False
                        player_state["last_skill_cast"] = {"kind": flush_cast["skind"], "t": now}
                        player_state["last_flushed_aim_cast"] = {
                            "t": now,
                            "skind": flush_cast["skind"],
                            "prefab": flush_cast.get("prefab", ""),
                        }
                if expired_ganda:
                    world_terrain.apply_world_voxels(server_port, peer_ip, expired_ganda)
                if do_timed_respawn:
                    complete_player_respawn("自动重生")
                elif recall_cancelled_move:
                    log(f"[{tag}] [Recall] ✗ 移动打断，已取消回城引导")
                elif do_recall_complete:
                    execute_homeworld_recall(lp_eid)
                if pet_follow_msgs:
                    writer.inject(pet_follow_msgs, label="PetFollow")
                if grapple_vels:
                    writer.inject(
                        [
                            (0x06A9613B, build_set_velocity_rpc(geid, vx, vy, vz))
                            for geid, vx, vy, vz in grapple_vels
                        ],
                        label="GrapplePull",
                    )
            except Exception as sim_exc_a:
                if now - last_sim_err_t >= 5.0:
                    last_sim_err_t = now
                    log(f"[{tag}] [SimErr] {sim_exc_a!r}")
                expired_vfx = []
                due_delayed_vfx = []
                fish_ev = None
                loot_settle_msgs = []
                flush_cast = None
                due_bombs = []
            if expired_vfx:
                writer.inject(
                    [_despawn_msg_for_pos(veid, vx, vy, vz) for veid, vx, vy, vz in expired_vfx],
                    label=f"VfxDespawn({len(expired_vfx)})",
                )
            if due_delayed_vfx:
                dv_msgs: list[tuple[int, bytes]] = []
                with state_lock:
                    wt_dv, _ = mgr.current_world_times()
                    for dv in due_delayed_vfx:
                        deid = mgr.alloc_eid()
                        dv_b = world_state.build_ability_vfx_spawn_msg(
                            deid, dv["prefab"], dv["x"], dv["y"], dv["z"],
                            yaw=dv["yaw"], owner_eid=dv["owner_eid"], mode=dv["mode"],
                            world_time=wt_dv, lifetime=dv["lifetime"],
                        )
                        if dv_b:
                            dv_msgs.append((0x0C31A170, dv_b))
                            mgr.register_transient_vfx(deid, dv["lifetime"], dv["x"], dv["y"], dv["z"])
                if dv_msgs:
                    writer.inject(dv_msgs, label=f"DelayedVFX({len(dv_msgs)})")
            if fish_ev:
                fev = fish_ev.get("event")
                beid = int(fish_ev.get("bobber_eid") or 0)
                bx_f, by_f, bz_f = float(fish_ev.get("x", 0.0)), float(fish_ev.get("y", 0.0)), float(fish_ev.get("z", 0.0))
                if fev == "bite":
                    f_msgs: list[tuple[int, bytes]] = []
                    with state_lock:
                        wt_f, _ = mgr.current_world_times()
                        spl_eid = mgr.alloc_eid()
                        spl_msg = world_state.build_ability_vfx_spawn_msg(
                            spl_eid, "collections/fishing/basic_bobber_explosion", bx_f, by_f, bz_f,
                            yaw=float(player_state.get("yaw", 0.0)), owner_eid=lp_eid,
                            mode="explosion", world_time=wt_f, lifetime=1.1,
                        )
                        if spl_msg:
                            f_msgs.append((0x0C31A170, spl_msg))
                            mgr.register_transient_vfx(spl_eid, 1.1, bx_f, by_f, bz_f)
                    f_msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                    writer.inject(f_msgs, label="FishingBite")
                    log(f"[{tag}] [Fishing] 🎣 鱼咬钩了！请按 F 收杆 @ ({bx_f:.1f},{by_f:.1f},{bz_f:.1f})")
                elif fev in ("cancel_move", "missed"):
                    c_msgs: list[tuple[int, bytes]] = [(0x06A9613B, build_cancel_fishing_rpc(lp_eid))]
                    if beid:
                        c_msgs.append(_despawn_msg_for_pos(beid, bx_f, by_f, bz_f))
                    writer.inject(c_msgs, label="FishingEnd")
                    log(f"[{tag}] [Fishing] ⏳ 钓鱼中断 ({fev})")
            if loot_settle_msgs:
                writer.inject(loot_settle_msgs, label=f"LootSettle({len(loot_settle_msgs)})")
            if flush_cast:
                if flush_cast.get("is_bomb"):
                    launch_bomb_projectile(lp_eid)
                else:
                    execute_player_attack(
                        flush_cast["sname"],
                        flush_cast["bdmg"],
                        lp_eid,
                        energy_cost=flush_cast["ecost"],
                        skill_kind=flush_cast["skind"],
                        prefab_hint=flush_cast.get("prefab", ""),
                    )
            for b in due_bombs:
                bx, by, bz = b["x"], b["y"], b["z"]
                brad = float(b.get("radius", 3.5))
                bdmg = int(b.get("dmg", 3200))
                exp_pf = str(b.get("explosion_prefab") or "abilities/item/bomb_explosion")
                proj_eid = int(b.get("proj_eid") or 0)
                b_pre: list[tuple[int, bytes]] = []
                if proj_eid:
                    b_pre.append(_despawn_msg_for_pos(proj_eid, bx, by, bz))
                is_b_crit = random.random() < 0.25
                b_final = int(bdmg * (1.75 if is_b_crit else 1.0) * (1.0 + 0.06 * (mgr.level - 1)))
                b_kmap: dict[int, dict] = {}
                b_bsnap = None
                b_any_k = False
                with state_lock:
                    wt_b, _ = mgr.current_world_times()
                    exp_eid = mgr.alloc_eid()
                    b_exp_msg = world_state.build_ability_vfx_spawn_msg(
                        exp_eid, exp_pf, bx, by + 0.4, bz,
                        yaw=float(player_state.get("yaw", 0.0)),
                        owner_eid=lp_eid, mode="explosion",
                        world_time=wt_b, lifetime=0.95, allow_block_damage=True,
                    )
                    if b_exp_msg:
                        mgr.register_transient_vfx(exp_eid, 0.95, bx, by + 0.4, bz)
                        b_pre.append((0x0C31A170, b_exp_msg))
                    b_hits = mgr.damage_mobs_in_area(
                        bx, by, bz, b_final,
                        max_range=brad + 4.5, aoe_radius=max(5.5, brad + 2.0),
                        max_targets=8, biome_key=biome_key, lp_eid=lp_eid,
                        attack_type="ground_aoe", target_pos=(bx, by, bz),
                    )
                    for m_b, k_b, _ in b_hits:
                        if k_b:
                            b_any_k = True
                            b_kmap[m_b.eid] = mgr.pop_kill_report(m_b.eid) or {
                                "is_boss": bool(getattr(m_b, "is_boss", False)),
                                "xp": 110, "flux": 75, "glim": 150,
                                "direct_bag_keys": ["item/crafting/warpseed"],
                                "direct_toasts": [(world_state.get_item_loc_name("item/crafting/flux"), 75)],
                                "ground_drops": [], "boss_chest": None, "poi_cleared_eid": 0,
                            }
                    b_tkills = mgr.kills
                    if b_any_k:
                        b_bsnap = (
                            mgr.cubits,
                            mgr.credits,
                            mgr.build_session_bag_deltas(),
                        )
                broken_ores_b: list[tuple[int, int]] = []
                crater_n = world_terrain.carve_explosion_crater(
                    server_port, peer_ip, terrain_gen, bx, by, bz, radius=brad,
                    spawn_x=default_sp_x if is_hub_live else terrain_gen.spawn_x,
                    spawn_z=default_sp_z if is_hub_live else terrain_gen.spawn_z,
                    safe_radius=aoi_safe_radius if is_hub_live else 12.0,
                    is_hub=is_hub_live,
                    broken_ores_out=broken_ores_b,
                )
                if broken_ores_b:
                    ore_msgs_b = grant_broken_ore_drops(lp_eid, broken_ores_b)
                    if ore_msgs_b:
                        b_pre.extend(ore_msgs_b)
                log(f"[{tag}] [Bomb] 💣 炸弹引爆 @ ({bx:.1f},{by:.1f},{bz:.1f}) r={brad:.1f} -> 破坏体素={crater_n}, 命中={len(b_hits)}")
                if b_hits:
                    _emit_combat_hit_msgs(
                        b_hits, b_final, is_b_crit, lp_eid, bx, bz,
                        b_kmap, b_bsnap, b_tkills,
                        skill_name="炸弹爆炸", pre_msgs=b_pre, label="BombDetonate",
                    )
                elif b_pre:
                    writer.inject(b_pre, label="BombExplodeVFX")
            if now - last_time_sync >= 4.0:
                last_time_sync = now
                wt_now, ph_now = mgr.current_world_times()
                msg_wt = pc.encode_world_time_sync(
                    mgr.world_id, wt_now, day_len=mgr.day_len, day_phase=ph_now, flag2=(3, 2)
                )
                writer.inject([(0x004DBA16, msg_wt)], label="WorldTimeSync")

            if now - last_hb_tick >= 2.5:
                last_hb_tick = now
                with state_lock:
                    wt_hb, _ = mgr.current_world_times()
                hb_msgs = [
                    (0x0C814638, pc.encode_component_delta(
                        lp_eid, [pc.Component(249, world_state.PERIODIC_LP_HEARTBEAT_DELTA_249)]
                    )),
                    (0x06A9613B, build_confirm_rpc(lp_eid, wt_hb)),
                ]
                writer.inject(hb_msgs, label="LPHeartbeat249")

            if now - last_energy_tick >= 0.8:
                last_energy_tick = now
                with state_lock:
                    new_en = mgr.regen_energy(8)
                if new_en is not None:
                    writer.inject([(0x06A9613B, build_set_energy_local_rpc(lp_eid, new_en))], label="EnergyRegen")

            if mp_registered[0] and (now - last_mp_tick >= 0.06):
                last_mp_tick = now
                try:
                    peers_now = _get_online_players_snapshot(server_port)
                    peer_map = {int(p["eid"]): p for p in peers_now if int(p["eid"]) != int(lp_eid)}
                    mp_msgs: list[tuple[int, bytes]] = []
                    for gone_eid in list(mp_seen_peers.keys()):
                        if gone_eid not in peer_map:
                            g = mp_seen_peers.pop(gone_eid)
                            mp_msgs.append(_despawn_msg_for_pos(gone_eid, g["x"], g["y"], g["z"]))
                    base_ai_tpl = None
                    for peid, pinfo in peer_map.items():
                        px_r, py_r, pz_r = float(pinfo["x"]), float(pinfo["y"]), float(pinfo["z"])
                        pyaw_r = float(pinfo["yaw"])
                        p_moving = bool(pinfo["is_moving"]) and ((now - float(pinfo.get("last_move_t", 0.0))) < 0.25)
                        p_vx = float(pinfo["vx"]) if p_moving else 0.0
                        p_vy = float(pinfo["vy"]) if p_moving else 0.0
                        p_vz = float(pinfo["vz"]) if p_moving else 0.0
                        def _make_peer_spawn(pid_i: int, pi_d: dict) -> bytes | None:
                            nonlocal base_ai_tpl
                            if base_ai_tpl is None:
                                tpls_i = list(getattr(store, "ai_player_templates", ()) or ())
                                base_ai_tpl = tpls_i[0] if tpls_i else None
                            if not base_ai_tpl:
                                return None
                            return world_state.build_cn1044_remote_player_spawn_msg(
                                base_ai_tpl,
                                pid_i,
                                float(pi_d["x"]),
                                float(pi_d["y"]),
                                float(pi_d["z"]),
                                yaw=float(pi_d["yaw"]),
                                display_name=pi_d["username"],
                                class_id=int(pi_d["class_id"]),
                                costume=pi_d["costume"] or None,
                                helm_bp=pi_d["helm_bp"],
                                face_bp=pi_d["face_bp"],
                                weapon_bp=pi_d["weapon_bp"] or None,
                                hide_weapons=bool(pi_d["hide_weapons"]),
                                hide_hat=bool(pi_d["hide_hat"]),
                                mounted=bool(pi_d["mounted"]),
                                mount_prefab=pi_d["mount_prefab"],
                                wings_prefab=pi_d["wings_prefab"],
                                gliding=bool(pi_d["gliding"]),
                            )
                        if peid not in mp_seen_peers:
                            s_msg = _make_peer_spawn(peid, pinfo)
                            if s_msg:
                                mp_msgs.append((0x0E3E4612, s_msg))
                                mp_seen_peers[peid] = {
                                    "x": px_r, "y": py_r, "z": pz_r, "yaw": pyaw_r,
                                    "moving": p_moving, "app_ver": int(pinfo["app_ver"]),
                                }
                            continue

                        prev = mp_seen_peers[peid]
                        if int(pinfo["app_ver"]) != int(prev["app_ver"]):
                            prev["app_ver"] = int(pinfo["app_ver"])
                            s_msg = _make_peer_spawn(peid, pinfo)
                            if s_msg:
                                mp_msgs.append(_despawn_msg_for_pos(peid, prev["x"], prev["y"], prev["z"]))
                                mp_msgs.append((0x0E3E4612, s_msg))
                        moved = (
                            abs(px_r - prev["x"]) > 0.03
                            or abs(py_r - prev["y"]) > 0.03
                            or abs(pz_r - prev["z"]) > 0.03
                        )
                        rotated = abs(pyaw_r - prev["yaw"]) > 0.02
                        anim_changed = (p_moving != bool(prev["moving"]))
                        if moved or rotated or anim_changed:
                            c23_p = world_state.build_cid23_transform(px_r, py_r, pz_r, p_vx, p_vy, p_vz, yaw=pyaw_r)
                            mp_msgs.append((0x0C814638, pc.encode_component_delta(peid, [pc.Component(23, c23_p)])))
                            if anim_changed:
                                mp_msgs.append((0x0C814638, world_state.build_mob_cid44_anim_delta(peid, p_moving)))
                            mp_msgs.append((0x06A9613B, build_set_velocity_rpc(peid, p_vx, p_vy, p_vz)))
                            qx_r, qy_r, qz_r, qw_r = _yaw_to_quat_y(pyaw_r)
                            mp_msgs.append((0x06A9613B, build_set_rotation_rpc(peid, qx_r, qy_r, qz_r, qw_r)))
                            prev["x"], prev["y"], prev["z"] = px_r, py_r, pz_r
                            prev["yaw"] = pyaw_r
                            prev["moving"] = p_moving
                    if mp_msgs:
                        writer.inject(mp_msgs, label=f"Multiplayer({len(peer_map)})")
                    # Drain co-op shared XP, /tp, /reset_lv1, /forge, /craft, /dng requests queued for this player
                    p_xp_q = 0
                    p_tp_q = None
                    p_rst_q = False
                    p_forge_q = None
                    p_craft_q = None
                    p_dng_q = False
                    rec_self = _mp_rec_ref[0]
                    if rec_self is not None:
                        with ONLINE_WORLD_PLAYERS_LOCK:
                            p_xp_q = int(rec_self.pop("pending_xp", 0) or 0)
                            rec_self["pending_xp"] = 0
                            p_tp_q = rec_self.pop("pending_tp", None)
                            rec_self["pending_tp"] = None
                            p_rst_q = bool(rec_self.pop("pending_reset_lv1", False))
                            rec_self["pending_reset_lv1"] = False
                            p_forge_q = rec_self.pop("pending_forge", None)
                            rec_self["pending_forge"] = None
                            p_craft_q = rec_self.pop("pending_craft", None)
                            rec_self["pending_craft"] = None
                            p_dng_q = bool(rec_self.pop("pending_dng_tp", False))
                            rec_self["pending_dng_tp"] = False
                    if p_xp_q > 0:
                        emit_grant_xp(p_xp_q, lp_eid)
                    if p_tp_q is not None and len(p_tp_q) >= 3:
                        tx, ty, tz = float(p_tp_q[0]), float(p_tp_q[1]), float(p_tp_q[2])
                        with state_lock:
                            player_state["x"], player_state["y"], player_state["z"] = tx, ty, tz
                            tyaw = float(player_state.get("yaw", 0.0))
                            mgr.cancel_recall()
                        c23_tp = world_state.build_cid23_transform(tx, ty, tz, yaw=tyaw)
                        writer.inject([
                            (0x0C814638, pc.encode_component_delta(lp_eid, [pc.Component(23, c23_tp)])),
                            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
                        ], label="ChatTeleport")
                        world_terrain.publish_player_position(server_port, peer_ip, tx, ty, tz)
                        _refresh_mp_pos(tx, ty, tz, tyaw, moving=False)
                        log(f"[{tag}] [Teleport] ✓ /tp 传送至 ({tx:.1f}, {ty:.1f}, {tz:.1f})")
                    if p_rst_q:
                        with state_lock:
                            cid_rst = int(mgr.active_class_id)
                            mgr.class_levels[str(cid_rst)] = 1
                            mgr.class_xp[str(cid_rst)] = 0
                            mgr.recalc_stats()
                            mgr.hp = mgr.max_hp
                            mgr.energy = mgr.max_energy
                            rst_c10 = world_state.patch_lp_cid10_unlocked(
                                mgr._get_lp_comp_bytes(10), cid_rst, unlocked_products=list(mgr.unlocked_products),
                                class_levels=dict(mgr.class_levels), class_xp=dict(mgr.class_xp),
                            )
                            rst_c7 = world_state.patch_lp_cid7_stats(
                                mgr._get_lp_comp_bytes(7), mgr.player_stats, max_flasks=mgr.max_flask_charges
                            )
                            wt_rst, _ = mgr.current_world_times()
                            rst_c230 = world_state.build_comp230_flask_delta(float(mgr.flask_charges), wt_rst)
                            mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                            rst_hp, rst_en = mgr.hp, mgr.energy
                        writer.inject([
                            (0x0C814638, pc.encode_component_delta(lp_eid, [
                                pc.Component(10, rst_c10), pc.Component(7, rst_c7), pc.Component(230, rst_c230),
                            ])),
                            (0x06A9613B, build_set_health_local_rpc(lp_eid, rst_hp)),
                            (0x06A9613B, build_set_energy_local_rpc(lp_eid, rst_en)),
                        ], label="ResetLv1")
                        _refresh_mp_stats()
                        log(f"[{tag}] [Command] ✓ /reset_lv1 已重置当前职业为 Lv.1 (保留收藏与配方)")
                    if p_forge_q is not None:
                        _run_forge_upgrade(lp_eid, str(p_forge_q), label="ChatForge")
                    if p_craft_q is not None:
                        _run_craft_recipe(lp_eid, str(p_craft_q), qty=1, label="ChatCraft")
                    if p_dng_q:
                        with state_lock:
                            d_dest, d_desc = _find_rally_dungeon_dest(player_state["x"], player_state["z"])
                        if d_dest is not None:
                            teleport_player_clean(
                                lp_eid, d_dest[0], d_dest[1], d_dest[2],
                                toast_msg=f"[地牢传送] {d_desc}",
                                label="ChatDngTeleport",
                            )
                            log(f"[{tag}] [Command] ✓ /dng 传送至 {d_desc} ({d_dest[0]:.1f}, {d_dest[1]:.1f}, {d_dest[2]:.1f})")
                        else:
                            writer.inject([
                                (0x06A9613B, build_on_queued_text_items_rpc(lp_eid, [("[地牢传送] 主城暂无副本，请先进入冒险世界!", 1)]))
                            ], label="ChatDngUnavailable")
                except Exception:
                    pass

            if now - last_ai_tick >= 0.40:
                last_ai_tick = now
                try:
                    last_aip_tick = now
                    mob_attack_vfx_msg = b""
                    with state_lock:
                        cur_x, cur_y, cur_z = player_state["x"], player_state["y"], player_state["z"]
                        ai_moves = mgr.step_ai(now, cur_x, cur_z, terrain_gen, max_updates=12, py=cur_y)
                        respawned = mgr.collect_respawn_msgs(now)
                        mob_hit = mgr.step_mob_combat(
                            now, cur_x, cur_z,
                            spawn_x=default_sp_x, spawn_z=default_sp_z, safe_radius=aoi_safe_radius,
                            py=cur_y,
                        )
                        if mob_hit:
                            att_m = mob_hit[0]
                            is_mob_ranged = len(mob_hit) >= 5 and bool(mob_hit[4])
                            dx_m = cur_x - att_m.x
                            dy_m = (cur_y + 1.0) - (att_m.y + 1.0)
                            dz_m = cur_z - att_m.z
                            dh_m = max(0.1, math.hypot(dx_m, dz_m))
                            ux_m, uz_m = dx_m / dh_m, dz_m / dh_m
                            m_yaw = math.atan2(ux_m, uz_m)
                            if is_mob_ranged:
                                mveid = mgr.alloc_eid()
                                wt_m, _ = mgr.current_world_times()
                                uy_m = max(-0.35, min(0.35, dy_m / dh_m))
                                mspd = 26.0
                                mpx, mpy, mpz = att_m.x + ux_m * 0.9, att_m.y + 1.0, att_m.z + uz_m * 0.9
                                npc_pf = world_state.get_npc_ranged_vfx_prefab(att_m.label)
                                mob_attack_vfx_msg = world_state.build_ability_vfx_spawn_msg(
                                    mveid, npc_pf, mpx, mpy, mpz,
                                    vx=ux_m * mspd, vy=uy_m * mspd, vz=uz_m * mspd,
                                    yaw=m_yaw, owner_eid=att_m.eid,
                                    mode="projectile", world_time=wt_m, lifetime=0.7,
                                )
                                mgr.register_transient_vfx(mveid, 0.7, mpx, mpy, mpz)
                        trap_hit = (
                            mgr.step_traps(now, cur_x, cur_y, cur_z)
                            if not mob_hit
                            else None
                        )
                        affix_events = mgr.step_boss_affixes(
                            now, cur_x, cur_y, cur_z,
                            spawn_x=default_sp_x, spawn_z=default_sp_z, safe_radius=aoi_safe_radius,
                        )
                        affix_hit = next((ev["hit"] for ev in affix_events if ev.get("hit")), None)
                        if (mob_hit and mob_hit[3]) or (trap_hit and trap_hit[3]) or (affix_hit and affix_hit[3]):
                            pass
                        resp_hp, resp_en = 0, 0
                        ai_p_moves, ai_p_hits = mgr.step_ai_players(
                            now, cur_x, cur_z, terrain_gen,
                            is_hub_live=is_hub_live, biome_key=biome_key, lp_eid=lp_eid,
                        )
                        ai_bag_snapshot = None
                        if ai_p_hits and any(h.get("killed") for h in ai_p_hits):
                            ai_bag_snapshot = (
                                mgr.cubits,
                                mgr.credits,
                                mgr.build_session_bag_deltas(),
                            )
                    if affix_events:
                        amsgs = []
                        for ev in affix_events:
                            for vmsg in ev.get("vfx_msgs") or ():
                                amsgs.append((0x0C31A170, vmsg))
                        if amsgs:
                            writer.inject(amsgs, label=f"BossAffixVFX({len(amsgs)})")
                    if respawned:
                        rm = [(0x0C31A170, b) for _, b in respawned]
                        for ent, _ in respawned:
                            rm.append((0x06A9613B, build_set_health_local_rpc(ent.eid, ent.hp)))
                            rev_poi = int(getattr(ent, "_revived_poi_eid", 0) or 0)
                            if rev_poi:
                                ent._revived_poi_eid = 0
                                did_rev = str(getattr(ent, "dungeon_id", "") or "")
                                if did_rev:
                                    with state_lock:
                                        mgr.dungeon_miniboss_kills.pop(did_rev, None)
                                rm.append((0x0C814638, world_state.build_dungeon_poi_cleared_delta(rev_poi, cleared=False)))
                                rm.append((0x0C814638, world_state.build_dungeon_poi_boss_link_delta(rev_poi, ent.eid)))
                                wloc = worldmap_dng_index.get(getattr(ent, "dungeon_id", ""))
                                if wloc:
                                    rm.append((0x0C814638, world_state.build_worldmap_dungeon_clear_delta(*wloc, cleared=False)))
                        writer.inject(rm, label=f"MobRespawn({len(respawned)})")
                    if ai_moves:
                        msgs = []
                        for eid, (mx_a, my_a, mz_a), (vx, vy, vz), (qx, qy, qz, qw), myaw, is_mv, anim_chg in ai_moves:
                            c23_m = world_state.build_cid23_transform(mx_a, my_a, mz_a, vx, vy, vz, yaw=myaw)
                            msgs.append((0x0C814638, pc.encode_component_delta(eid, [pc.Component(23, c23_m)])))
                            if anim_chg:
                                msgs.append((0x0C814638, world_state.build_mob_cid44_anim_delta(eid, is_mv)))
                            msgs.append((0x06A9613B, build_set_velocity_rpc(eid, vx, vy, vz)))
                            msgs.append((0x06A9613B, build_set_rotation_rpc(eid, qx, qy, qz, qw)))
                        writer.inject(msgs, label=f"MobAI({len(ai_moves)})")
                    if ai_p_moves:
                        pmsgs = []
                        for mv in ai_p_moves:
                            aeid = mv["eid"]
                            c23_b = world_state.build_cid23_transform(
                                mv["x"], mv["y"], mv["z"],
                                mv["vx"], mv["vy"], mv["vz"], yaw=mv["yaw"],
                            )
                            pmsgs.append((0x0C814638, pc.encode_component_delta(aeid, [pc.Component(23, c23_b)])))
                            if mv.get("anim_changed"):
                                pmsgs.append((0x0C814638, world_state.build_mob_cid44_anim_delta(aeid, bool(mv.get("is_moving")))))
                            pmsgs.append((0x06A9613B, build_set_velocity_rpc(aeid, mv["vx"], mv["vy"], mv["vz"])))
                            qx, qy, qz, qw = mv["quat"]
                            pmsgs.append((0x06A9613B, build_set_rotation_rpc(aeid, qx, qy, qz, qw)))
                        writer.inject(pmsgs, label=f"AIPlayers({len(ai_p_moves)})")
                    if ai_p_hits:
                        hmsgs = []
                        shared_xp = 0
                        all_toasts: list[tuple[str, int]] = []
                        for h in ai_p_hits:
                            hmob = h["mob"]
                            hmsgs.append((0x06A9613B, build_set_health_local_rpc(hmob.eid, max(0, hmob.hp))))
                            hmsgs.append((0x06A9613B, build_damage_received_rpc(hmob.eid, h["ai_eid"], crit=False)))
                            if h["killed"]:
                                hmsgs.append((0x06A9613B, build_play_dying_effects_rpc(hmob.eid, 0.0, 1.0, 0.0)))
                                hmsgs.append(_despawn_msg_for_pos(hmob.eid, hmob.x, hmob.y, hmob.z))
                                rep = h.get("kill_report") or {}
                                for gd in rep.get("ground_drops") or ():
                                    if gd.get("spawn_msg"):
                                        hmsgs.append((0x0C31A170, gd["spawn_msg"]))
                                mbc = rep.get("miniboss_chest")
                                if mbc and mbc.get("spawn_msg"):
                                    hmsgs.append((0x0C31A170, mbc["spawn_msg"]))
                                bc = rep.get("boss_chest")
                                if bc and bc.get("spawn_msg"):
                                    hmsgs.append((0x0C31A170, bc["spawn_msg"]))
                                    poi_c = int(rep.get("poi_cleared_eid") or 0)
                                    hmsgs.append((0x06A9613B, build_quest_rewards_granted_rpc(poi_c or lp_eid, hmob.x, hmob.ground_y, hmob.z)))
                                    if poi_c:
                                        hmsgs.append((0x0C814638, world_state.build_dungeon_poi_cleared_delta(poi_c, cleared=True)))
                                        wloc = worldmap_dng_index.get(str(rep.get("dungeon_id") or getattr(hmob, "dungeon_id", "")))
                                        if wloc:
                                            hmsgs.append((0x0C814638, world_state.build_worldmap_dungeon_clear_delta(*wloc, cleared=True)))
                                if math.hypot(hmob.x - cur_x, hmob.z - cur_z) <= 45.0:
                                    shared_xp += max(25, int(rep.get("xp", 90) * 0.6))
                                    all_toasts.extend(rep.get("direct_toasts") or ())
                        if ai_bag_snapshot is not None and all_toasts:
                            c_cub, c_crd, bag_d = ai_bag_snapshot
                            comps_d = [pc.Component(83, world_state.build_store_currency_comp83_delta(c_cub, c_crd))]
                            for cid_b, blob_b in bag_d:
                                comps_d.append(pc.Component(cid_b, blob_b))
                            hmsgs.append((0x0C814638, pc.encode_component_delta(lp_eid, comps_d)))
                            hmsgs.append((0x06A9613B, build_on_queued_text_items_rpc(lp_eid, all_toasts)))
                            hmsgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                        if hmsgs:
                            writer.inject(hmsgs, label="AIPlayerCombat")
                        if shared_xp > 0:
                            emit_grant_xp(shared_xp, lp_eid)
                    hazard_hit = mob_hit or trap_hit or affix_hit
                    if hazard_hit:
                        att_ent, mdmg, p_hp, p_died = hazard_hit[:4]
                        cmsgs: list[tuple[int, bytes]] = []
                        if mob_hit and mob_hit is hazard_hit:
                            cmsgs.append((0x06A9613B, build_use_item_in_slot_rpc(att_ent.eid, slot=1)))
                            if world_state.comp40_is_intl():
                                cmsgs.append((0x06A9613B, build_on_damage_dealt_rpc(att_ent.eid, lp_eid, mdmg)))
                            if mob_attack_vfx_msg:
                                cmsgs.append((0x0C31A170, mob_attack_vfx_msg))
                        cmsgs.extend([
                            (0x06A9613B, build_damage_received_rpc(lp_eid, att_ent.eid, crit=False)),
                            (0x06A9613B, build_set_health_local_rpc(lp_eid, p_hp)),
                            (0x06A9613B, build_set_hit_invincibility_rpc(lp_eid)),
                        ])
                        if p_died:
                            with state_lock:
                                mgr.is_dead = True
                                mgr.respawn_at = now + 3.5
                                mgr.death_pos = (cur_x, cur_y, cur_z)
                                mgr.cancel_recall()
                                f_old_died = mgr.cancel_fishing()
                                mgr._pending_grapples.clear()
                                was_mounted_d = bool(mgr.mounted)
                                if was_mounted_d:
                                    mgr.mounted = False
                                    mgr.gliding = False
                                    mgr.mount_slot = None
                            dx_k = cur_x - att_ent.x
                            dz_k = cur_z - att_ent.z
                            dk = max(0.1, math.hypot(dx_k, dz_k))
                            cmsgs.extend(_fishing_cancel_msgs(lp_eid, f_old_died))
                            cmsgs.extend([
                                (0x06A9613B, build_play_dying_effects_rpc(lp_eid, dx_k / dk, 1.0, dz_k / dk)),
                                (0x06A9613B, build_set_velocity_rpc(lp_eid, 0.0, 0.0, 0.0)),
                            ])
                            if world_state.comp40_is_intl():
                                cmsgs.append((0x06A9613B, build_on_player_death_rpc(lp_eid)))
                            if was_mounted_d:
                                cmsgs.append((0x0C814638, pc.encode_component_delta(lp_eid, [pc.Component(81, world_state.build_comp81_mounted(False))])))
                            log(f"[{tag}] [Player] ☠ 玩家被 {att_ent.label} 击倒 -> 播放死亡动画 (3.5s 后重生)")
                        else:
                            with state_lock:
                                was_recall_dmg = mgr.cancel_recall()
                            if was_recall_dmg:
                                log(f"[{tag}] [Recall] ✗ 受到伤害打断，已取消回城引导")
                            dx_k = cur_x - att_ent.x
                            dz_k = cur_z - att_ent.z
                            dk = max(0.1, math.hypot(dx_k, dz_k))
                            cmsgs.append((
                                0x06A9613B,
                                build_add_external_velocity_rpc(lp_eid, (dx_k / dk) * 4.5, 3.0, (dz_k / dk) * 4.5),
                            ))
                            kind_s = "[BossAffix] 💀" if (affix_hit and not mob_hit and not trap_hit) else ("[TrapCombat] 🔥 机关" if (trap_hit and not mob_hit) else "[MobCombat] 🐾")
                            log(f"[{tag}] {kind_s} {att_ent.label} 命中玩家 -{mdmg} HP (剩余 {p_hp}/{mgr.max_hp})")
                        writer.inject(cmsgs, label="TrapHitPlayer" if (trap_hit and not mob_hit) else "MobHitPlayer")
                except Exception as sim_exc_b:
                    if now - last_sim_err_t >= 5.0:
                        last_sim_err_t = now
                        log(f"[{tag}] [SimErrAI] {sim_exc_b!r}")

            if now - last_save_t >= 3.0:
                last_save_t = now
                with state_lock:
                    cx, cy, cz = player_state["x"], player_state["y"], player_state["z"]
                    dist = math.hypot(cx - player_state["saved_x"], cz - player_state["saved_z"])
                    if dist >= 0.5 or player_state.get("save_dirty"):
                        mgr.save_player_pos(cx, cy, cz)
                        player_state["saved_x"] = cx
                        player_state["saved_z"] = cz
                        player_state["save_dirty"] = False

    inter_state = {"target": 0, "t": 0.0, "is_ability": False}
    last_pos_log = 0.0
    last_featured_t = 0.0
    preferred_target = [0]

    def grant_broken_ore_drops(lp_eid: int, broken_ores: list[tuple[int, int]]) -> list[tuple[int, bytes]]:
        """Convert mined/bombed ore voxels `(mat, p2)` into crafting bag items + Chinese toast RPCs."""
        if not broken_ores:
            return []
        rng_o = random.SystemRandom()
        gained: dict[str, int] = {}
        with state_lock:
            for mat_o, p2_o in broken_ores:
                ore_pf = world_terrain.ore_item_for_voxel(int(mat_o), int(p2_o))
                if not ore_pf:
                    continue
                qty_o = rng_o.randint(1, 3)
                mgr.inventory_items[ore_pf] = mgr.inventory_items.get(ore_pf, 0) + qty_o
                gained[ore_pf] = gained.get(ore_pf, 0) + qty_o
            if not gained:
                return []
            c_cub_o, c_crd_o = mgr.cubits, mgr.credits
            bag_d_o = mgr.build_session_bag_deltas()
            mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
        toasts_o = [(world_state.get_item_loc_name(pf_o), q_o) for pf_o, q_o in gained.items()]
        return _build_lp_bag_toast_msgs(lp_eid, c_cub_o, c_crd_o, bag_d_o, toasts_o)

    def emit_quest_reward(quest_id: str, lp_eid: int):
        with state_lock:
            q = mgr.complete_quest(quest_id)
            if not q:
                return
            qx, qy, qz = player_state["x"], player_state["y"], player_state["z"]
            _, new_lvl, leveled_up, new_hp = mgr.grant_xp(q["xp"])
            new_en = mgr.energy
        msgs = [
            (0x06A9613B, build_on_completed_objective_rpc(lp_eid, q["objective"])),
            (0x06A9613B, build_quest_rewards_granted_rpc(lp_eid, qx, qy, qz)),
            (0x06A9613B, build_grant_experience_rpc(lp_eid, q["xp"])),
            (0x06A9613B, build_on_queued_text_item_rpc(lp_eid, q["item_prefab"], q["item_qty"])),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
        ]
        if leveled_up:
            msgs.extend([
                (0x06A9613B, build_apply_level_up_effects_rpc(lp_eid, level=new_lvl)),
                (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp)),
                (0x06A9613B, build_set_energy_local_rpc(lp_eid, new_en)),
            ])
        writer.inject(msgs, label=f"Quest:{quest_id}")
        log(f"[{tag}] [Quest] ✓ 完成任务 [{quest_id}] ({q['objective']}) -> XP+{q['xp']}, Cubits+{q['cubits']}, Flux+{q['flux']}, Glim+{q['glim']}")

    def emit_grant_xp(xp_amount: int, lp_eid: int):
        with state_lock:
            gained, new_lvl, leveled_up, new_hp = mgr.grant_xp(xp_amount)
            new_en = mgr.energy
            cx, cy, cz = player_state["x"], player_state["y"], player_state["z"]
            if gained <= 0:
                return
            cid_now = int(mgr.active_class_id)
            c10_xp = world_state.patch_lp_cid10_unlocked(
                mgr._get_lp_comp_bytes(10),
                cid_now,
                unlocked_products=list(mgr.unlocked_products),
                class_levels=dict(mgr.class_levels),
                class_xp=dict(mgr.class_xp),
            )
            delta_comps = [pc.Component(10, c10_xp)]
            if leveled_up:
                c7_xp = world_state.patch_lp_cid7_stats(
                    mgr._get_lp_comp_bytes(7),
                    mgr.player_stats,
                    max_flasks=mgr.max_flask_charges,
                )
                wt_xp, _ = mgr.current_world_times()
                c230_xp = world_state.build_comp230_flask_delta(float(mgr.flask_charges), wt_xp)
                delta_comps.append(pc.Component(7, c7_xp))
                delta_comps.append(pc.Component(230, c230_xp))
                mgr.save_player_pos(cx, cy, cz)
        msgs = [
            (0x06A9613B, build_grant_experience_rpc(lp_eid, gained)),
            (0x0C814638, pc.encode_component_delta(lp_eid, delta_comps)),
        ]
        if leveled_up:
            msgs.extend([
                (0x06A9613B, build_apply_level_up_effects_rpc(lp_eid, level=new_lvl)),
                (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp)),
                (0x06A9613B, build_set_energy_local_rpc(lp_eid, new_en)),
                (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
            ])
            log(f"[{tag}] [LevelUp] ★ 玩家升级 Lv.{new_lvl}! PR={mgr.power_rank} MaxHP={new_hp} ATK={mgr.attack_power} XP={mgr.xp}/{mgr.xp_next}")
        _refresh_mp_stats()
        writer.inject(msgs, label="GrantXP")

    def _build_lp_bag_toast_msgs(
        lp_eid: int,
        cur_cubits: int,
        cur_credits: int,
        bag_deltas: list[tuple[int, bytes]],
        toasts: list[tuple[str, int]],
    ) -> list[tuple[int, bytes]]:
        out_msgs: list[tuple[int, bytes]] = []
        comp_changes = [
            pc.Component(83, world_state.build_store_currency_comp83_delta(cur_cubits, cur_credits))
        ]
        for cid_b, blob_b in bag_deltas:
            comp_changes.append(pc.Component(cid_b, blob_b))
        out_msgs.append((0x0C814638, pc.encode_component_delta(lp_eid, comp_changes)))
        if toasts:
            out_msgs.append((0x06A9613B, build_on_queued_text_items_rpc(lp_eid, toasts)))
        out_msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
        return out_msgs

    def collect_loot_drop(loot_id: int, lp_eid: int, fallback_item: str = "$prefabs_item_crafting_warpseed_item_name") -> bool:
        lid = int(loot_id)
        if lid <= 0:
            return False
        chest_res = None
        chest_msgs: list[tuple[int, bytes]] = []
        eq_msgs: list[tuple[int, bytes]] = []
        eq_log_name = ""
        with state_lock:
            if lid in mgr._collected_loot_eids:
                return False
            peek_drop = mgr.loot_drops.get(lid)
            peek_ent = mgr.active_entities.get(lid)
            if peek_drop is None and peek_ent is None:
                return False
            mgr._collected_loot_eids.add(lid)
            drop_x = float((peek_drop or {}).get("x", getattr(peek_ent, "x", player_state["x"])))
            drop_y = float((peek_drop or {}).get("y", getattr(peek_ent, "y", player_state["y"])))
            drop_z = float((peek_drop or {}).get("z", getattr(peek_ent, "z", player_state["z"])))
            is_chest_target = bool(
                (peek_drop and peek_drop.get("is_chest"))
                or (peek_ent and peek_ent.kind == "chest")
            )
            if is_chest_target:
                chest_res = mgr.open_boss_chest(lid, lp_eid, biome_key=biome_key)
                if not chest_res:
                    return False
                bag_deltas = mgr.build_session_bag_deltas()
                cur_cubits, cur_credits = mgr.cubits, mgr.credits
                cx, cy, cz = player_state["x"], player_state["y"], player_state["z"]
                mgr.save_player_pos(cx, cy, cz)
                chest_msgs = [
                    (0x06A9613B, build_play_dying_effects_rpc(lid, 0.0, 1.0, 0.0)),
                    _despawn_msg_for_pos(lid, drop_x, drop_y, drop_z),
                ]
                for eq_d in chest_res.get("ground_drops") or ():
                    if eq_d.get("spawn_msg"):
                        chest_msgs.append((0x0C31A170, eq_d["spawn_msg"]))
                chest_msgs.extend(_build_lp_bag_toast_msgs(
                    lp_eid, cur_cubits, cur_credits, bag_deltas, chest_res.get("direct_toasts") or []
                ))
            else:
                drop = mgr.loot_drops.pop(lid, None)
                had_ent = mgr.active_entities.pop(lid, None)
                if drop is None:
                    drop = {
                        "flux": 88, "glim": 210, "xp": 35,
                        "item_prefab": fallback_item,
                        "bag_item_key": "item/crafting/warpseed", "bag_qty": 1,
                        "name": had_ent.label if had_ent else "野外战利品",
                    }

                if drop.get("is_equipment"):
                    eq_meta = dict(drop.get("equip_meta") or {})
                    eq_upgraded = False
                    eq_pr_delta = 0
                    eq_up_c7 = b""
                    eq_col_d = b""
                    eq_new_hp = mgr.hp
                    style_new_bp = ""
                    style_pts = 0
                    if eq_meta:
                        prior_cols_eq = list(mgr.unlocked_collections)
                        is_new_s, style_pts, style_new_bp = mgr.unlock_equipment_style(str(eq_meta.get("blueprint") or ""))
                        if is_new_s and style_new_bp:
                            eq_col_d = world_state.build_collection_unlock_delta(
                                [style_new_bp], existing_collections=prior_cols_eq
                            )
                        eq_upgraded, eq_pr_delta, _ = mgr.try_equip_gear_item(eq_meta, force=False)
                        if not eq_upgraded:
                            mgr.inventory_equipment.append(eq_meta)
                            mgr.inventory_equipment = mgr.inventory_equipment[-40:]
                        if eq_upgraded or is_new_s:
                            eq_up_c7 = world_state.patch_lp_cid7_stats(
                                mgr._get_lp_comp_bytes(7),
                                mgr.player_stats,
                                max_flasks=mgr.max_flask_charges,
                            )
                            eq_new_hp = int(mgr.hp)
                    bag_deltas = mgr.build_session_bag_deltas()
                    cur_cubits, cur_credits = mgr.cubits, mgr.credits
                    cx, cy, cz = player_state["x"], player_state["y"], player_state["z"]
                    mgr.save_player_pos(cx, cy, cz)
                    # Official pickup order: CID=0 claimed-by delta -> LP bag/toast -> 0x0460DFBC chunk despawn
                    eq_msgs.append((0x0C814638, world_state.build_loot_claimed_cid0_delta(lid, lp_eid)))
                    eq_toasts = [(drop.get("item_prefab", fallback_item), 1)]
                    if eq_upgraded and eq_pr_delta > 0:
                        r_short = str(eq_meta.get("rarity_name") or "").split()[0]
                        eq_toasts.append((f"[自动换装提升] {r_short} 战力+{eq_pr_delta}", 1))
                    if style_new_bp:
                        eq_toasts.append((f"[解锁样式] {style_new_bp[:26]} (+{style_pts}专精点)", 1))
                    eq_msgs.extend(_build_lp_bag_toast_msgs(
                        lp_eid, cur_cubits, cur_credits, bag_deltas, eq_toasts
                    ))
                    extra_eq_comps = []
                    if eq_up_c7:
                        extra_eq_comps.append(pc.Component(7, eq_up_c7))
                    if eq_col_d:
                        extra_eq_comps.append(pc.Component(222, eq_col_d))
                    if extra_eq_comps:
                        eq_msgs.append((0x0C814638, pc.encode_component_delta(lp_eid, extra_eq_comps)))
                    if eq_up_c7:
                        eq_msgs.append((0x06A9613B, build_set_health_local_rpc(lp_eid, eq_new_hp)))
                    sp_pos = drop.get("spawn_pos")
                    d_end = _despawn_msg_for_pos(lid, drop_x, drop_y, drop_z)
                    eq_msgs.append(d_end)
                    if sp_pos and len(sp_pos) >= 3:
                        d_sp = _despawn_msg_for_pos(lid, sp_pos[0], sp_pos[1], sp_pos[2])
                        if d_sp != d_end:
                            eq_msgs.append(d_sp)
                    eq_log_name = str(eq_meta.get("blueprint") or drop.get("name") or "equip")
                    if eq_upgraded:
                        eq_log_name += f" [自动穿戴 PR+{eq_pr_delta}->PR={mgr.power_rank}]"
                else:
                    mgr.flux += int(drop.get("flux", 65))
                    mgr.glim += int(drop.get("glim", 140))
                    mgr.cubits += 25
                    bag_key = str(drop.get("bag_item_key") or "").strip()
                    bag_qty = max(1, int(drop.get("bag_qty", 1)))
                    bag_deltas = []
                    if bag_key:
                        mgr.inventory_items[bag_key] = mgr.inventory_items.get(bag_key, 0) + bag_qty
                        bag_deltas = mgr.build_session_bag_deltas()
                    cur_cubits, cur_credits = mgr.cubits, mgr.credits
                    cx, cy, cz = player_state["x"], player_state["y"], player_state["z"]
                    mgr.save_player_pos(cx, cy, cz)

        if chest_res is not None:
            writer.inject(chest_msgs, label="BossChestOpen")
            emit_grant_xp(int(chest_res.get("xp", 110)), lp_eid)
            log(
                f"[{tag}] [DungeonChest] ★ 开启地牢Boss宝箱 0x{lid:x}: "
                f"Flux+{chest_res['flux']} Glim+{chest_res['glim']} Cubits+{chest_res['cubits']} "
                f"爆出装备 x{len(chest_res.get('ground_drops') or ())}"
            )
            return True
        if eq_msgs:
            writer.inject(eq_msgs, label="EquipPickup")
            _refresh_mp_stats()
            log(f"[{tag}] [Loot] ★ 拾取地面装备 0x{lid:x} -> {eq_log_name}")
            return True

        msgs = [
            (0x0C814638, world_state.build_loot_claimed_cid0_delta(lid, lp_eid)),
            _despawn_msg_for_pos(lid, drop_x, drop_y, drop_z),
        ]
        msgs.extend(_build_lp_bag_toast_msgs(
            lp_eid, cur_cubits, cur_credits, bag_deltas, [(drop.get("item_prefab", fallback_item), bag_qty)]
        ))
        writer.inject(msgs, label="LootPickup")
        log(f"[{tag}] [Loot] 拾取 0x{lid:x}: Flux+{drop.get('flux', 0)} Glim+{drop.get('glim', 0)} Cubits+25 bag={bag_key or 'none'} x{bag_qty}")
        return True

    last_shield_toast_t = [0.0]

    def _emit_combat_hit_msgs(
        hits: list[tuple[world_state.LiveEntity, bool, int | None]],
        final_dmg: int,
        is_crit: bool,
        lp_eid: int,
        origin_x: float,
        origin_z: float,
        kill_reports_map: dict[int, dict],
        kill_bag_snapshot,
        total_kills: int,
        *,
        skill_name: str = "攻击",
        pre_msgs: list[tuple[int, bytes]] | None = None,
        detach_rpcs: list[tuple[int, str]] | None = None,
        label: str = "CombatHit",
    ):
        msgs: list[tuple[int, bytes]] = list(pre_msgs or ())
        with state_lock:
            cur_en_val = int(mgr.energy)
        msgs.append((0x06A9613B, build_set_energy_local_rpc(lp_eid, cur_en_val)))
        for de_eid, part_name in (detach_rpcs or ()):
            msgs.append((0x06A9613B, build_detach_part_rpc(de_eid, part_name)))

        all_toasts: list[tuple[str, int]] = []
        total_xp = 0
        any_killed = False
        any_boss_killed = False
        is_intl_combat = world_state.comp40_is_intl()
        for idx_h, (mob, killed, _) in enumerate(hits):
            hit_dmg = final_dmg if idx_h == 0 else max(1, int(final_dmg * 0.85))
            actual_dmg = int(getattr(mob, "_last_actual_dmg", 0) or hit_dmg)
            dx = mob.x - origin_x
            dz = mob.z - origin_z
            dist = max(0.1, math.hypot(dx, dz))
            kb_vx = (dx / dist) * 5.2
            kb_vz = (dz / dist) * 5.2
            hit_msgs = [
                (0x06A9613B, build_set_health_local_rpc(mob.eid, max(0, mob.hp))),
                (0x06A9613B, build_damage_received_rpc(mob.eid, lp_eid, crit=is_crit)),
            ]
            if is_intl_combat:
                hit_msgs.append((0x06A9613B, build_on_damage_dealt_rpc(lp_eid, mob.eid, actual_dmg)))
            hit_msgs.extend([
                (0x06A9613B, build_set_hit_invincibility_rpc(mob.eid)),
                (0x06A9613B, build_queue_combat_text_rpc(lp_eid, mob.eid, actual_dmg, crit=is_crit)),
                (0x06A9613B, build_add_external_velocity_rpc(mob.eid, kb_vx, 2.8, kb_vz)),
            ])
            msgs.extend(hit_msgs)
            rem_mb = int(getattr(mob, "_last_shield_alive_mb", 0) or 0)
            if not killed and rem_mb > 0:
                now_sh = time.time()
                if now_sh - last_shield_toast_t[0] >= 4.0:
                    last_shield_toast_t[0] = now_sh
                    dr_p = int(getattr(mob, "_last_shield_dr_pct", 30) or 30)
                    msgs.append((
                        0x06A9613B,
                        build_on_queued_text_items_rpc(
                            lp_eid,
                            [(f"[三星封印] Boss护盾减伤{dr_p}%! 先击杀剩余{rem_mb}名副Boss破盾", 1)],
                        ),
                    ))
            if killed:
                any_killed = True
                kill_rep = kill_reports_map[mob.eid]
                total_xp += int(kill_rep.get("xp", 110))
                all_toasts.extend(kill_rep.get("direct_toasts") or ())
                msgs.extend([
                    (0x06A9613B, build_play_dying_effects_rpc(mob.eid, dx / dist, 1.0, dz / dist)),
                    _despawn_msg_for_pos(mob.eid, mob.x, mob.y, mob.z),
                ])
                for gd in kill_rep.get("ground_drops") or ():
                    if gd.get("spawn_msg"):
                        msgs.append((0x0C31A170, gd["spawn_msg"]))
                mbc = kill_rep.get("miniboss_chest")
                if mbc and mbc.get("spawn_msg"):
                    msgs.append((0x0C31A170, mbc["spawn_msg"]))
                if kill_rep.get("is_miniboss"):
                    mb_c = int(kill_rep.get("mb_cleared", 1) or 1)
                    mb_t = max(2, int(kill_rep.get("mb_total", 2) or 2))
                    shield_tip = "Boss封印已完全解除!" if mb_c >= mb_t else f"Boss护盾削弱(剩{mb_t - mb_c}名副Boss)"
                    all_toasts.append((f"[三星副本 进度 {mb_c}/3] 副Boss击破! {shield_tip} 翼殿宝箱已出现", 1))
                bc = kill_rep.get("boss_chest")
                if bc and bc.get("spawn_msg"):
                    any_boss_killed = True
                    msgs.append((0x0C31A170, bc["spawn_msg"]))
                    with state_lock:
                        exit_p = mgr.spawn_dungeon_exit_portal(
                            mob, terrain_gen,
                            spawn_x=(default_sp_x if is_hub_live else terrain_gen.spawn_x),
                            spawn_z=(default_sp_z if is_hub_live else terrain_gen.spawn_z),
                        )
                    d_tier_k = int(kill_rep.get("dungeon_tier", getattr(mob, "dungeon_tier", 1)) or 1)
                    perf_k = bool(kill_rep.get("perfect_3star", False))
                    if exit_p is not None and exit_p[1]:
                        msgs.append((0x0C31A170, exit_p[1]))
                        if d_tier_k >= 3:
                            clr_msg = (
                                "[三星副本 3/3 完美通关!] 巨型史诗宝箱与退出传送门已开启(按E离开)"
                                if perf_k
                                else "[三星副本通关] 巨型宝箱与退出传送门已开启(按E离开)"
                            )
                        else:
                            clr_msg = "[普通地牢通关] 宝箱与退出传送门已开启(按E离开)"
                        all_toasts.append((clr_msg, 1))
                    poi_c = int(kill_rep.get("poi_cleared_eid") or 0)
                    msgs.append((0x06A9613B, build_quest_rewards_granted_rpc(poi_c or lp_eid, mob.x, mob.ground_y, mob.z)))
                    msgs.append((0x06A9613B, build_on_completed_objective_rpc(lp_eid, "golden_thread_adventureworld_complete_dungeon")))
                    if poi_c:
                        msgs.append((0x0C814638, world_state.build_dungeon_poi_cleared_delta(poi_c, cleared=True)))
                        wloc = worldmap_dng_index.get(str(kill_rep.get("dungeon_id") or getattr(mob, "dungeon_id", "")))
                        if wloc:
                            msgs.append((0x0C814638, world_state.build_worldmap_dungeon_clear_delta(*wloc, cleared=True)))
                    ann_cb = WORLD_EVENT_ANNOUNCE_CB
                    if callable(ann_cb):
                        try:
                            d_kind_s = ("三星巨型副本(3/3完美通关)" if perf_k else "三星巨型副本") if d_tier_k >= 3 else "普通地牢"
                            ann_cb(
                                int(server_port),
                                f"[世界公告] 冒险者 [{player_display_name}] 在 {w_diff.get('label', biome_key)} 攻克了{d_kind_s} [{mob.label}]!",
                            )
                        except Exception:
                            pass

        if any_killed:
            if kill_bag_snapshot is not None:
                c_cub, c_crd, bag_d = kill_bag_snapshot
                msgs.extend(_build_lp_bag_toast_msgs(lp_eid, c_cub, c_crd, bag_d, all_toasts))
            else:
                msgs.append((0x06A9613B, build_on_queued_text_items_rpc(lp_eid, all_toasts)))
                msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))

        writer.inject(msgs, label="MobKilled" if any_killed else label)
        crit_s = " 【暴击】" if is_crit else ""
        pri_mob = hits[0][0]
        aoe_tag = f" AoE×{len(hits)}" if len(hits) > 1 else ""
        log(f"[{tag}] [Combat] {skill_name}{crit_s}{aoe_tag} -> {pri_mob.label}(0x{pri_mob.eid:x}) dmg={final_dmg} hp={max(0, pri_mob.hp)}/{pri_mob.max_hp}")
        if total_xp > 0:
            emit_grant_xp(total_xp, lp_eid)
            coop_xp = max(1, int(total_xp * 0.75))
            with ONLINE_WORLD_PLAYERS_LOCK:
                w_peers = ONLINE_WORLD_PLAYERS.get(int(server_port), {})
                for p_eid_o, p_rec_o in w_peers.items():
                    if int(p_eid_o) == int(lp_eid):
                        continue
                    if math.hypot(float(p_rec_o.get("x", 0.0)) - float(origin_x), float(p_rec_o.get("z", 0.0)) - float(origin_z)) <= 45.0:
                        p_rec_o["pending_xp"] = int(p_rec_o.get("pending_xp", 0) or 0) + coop_xp
        for mob, killed, _ in hits:
            if not killed:
                continue
            kill_rep = kill_reports_map[mob.eid]
            gd_cnt = len(kill_rep.get("ground_drops") or ())
            if kill_rep.get("is_boss") and kill_rep.get("boss_chest"):
                log(
                    f"[{tag}] [DungeonClear] ★ 击杀地牢Boss {mob.label} ({kill_rep.get('dungeon_id')}) -> "
                    f"直接入包 Flux+{kill_rep.get('flux')} & 掉落Boss宝箱 0x{kill_rep['boss_chest']['eid']:x}!"
                )
            else:
                log(
                    f"[{tag}] [WildLoot] ☠ 击杀 {mob.label} (总击杀 {total_kills}) -> "
                    f"Flux+{kill_rep.get('flux')} & 材料直接入包，地面掉落装备 x{gd_cnt}"
                )
        if any_killed and total_kills >= 1:
            emit_quest_reward("first_kill", lp_eid)
        if any_boss_killed:
            emit_quest_reward("dungeon_clear", lp_eid)

    def execute_player_attack(
        skill_name: str,
        base_dmg: int,
        lp_eid: int,
        max_range: float | None = None,
        prefer_eid: int = 0,
        energy_cost: int = 0,
        skill_kind: str = "basic",
        origin_pos: tuple[float, float, float] | None = None,
        aim_dir_override: tuple[float, float, float] | None = None,
        target_pos: tuple[float, float, float] | None = None,
        prefab_hint: str = "",
    ):
        _skill_mult = {
            "basic": 1.00, "m2": 1.75, "skill1": 1.65,
            "ult": 2.85, "bomb": 1.40, "dragon": 2.40,
        }
        with state_lock:
            eff_atk = max(12, int(mgr.attack_power))
            is_crit = random.random() < float(mgr.crit_hit)
            crit_mult = (1.0 + max(0.5, float(mgr.crit_dmg) / 100.0)) if is_crit else 1.0
        final_dmg = max(12, int(eff_atk * _skill_mult.get(skill_kind, 1.0) * crit_mult * random.uniform(0.92, 1.08)))
        target_hint = int(prefer_eid or preferred_target[0] or 0)
        chest_hit_eid = 0
        hits: list[tuple[world_state.LiveEntity, bool, int | None]] = []
        kill_reports_map: dict[int, dict] = {}
        kill_bag_snapshot = None
        vfx_msg = b""
        extra_vfx_msgs: list[bytes] = []
        dash_vel_msg = b""
        heal_hp_msg = b""
        detach_rpcs: list[tuple[int, str]] = []
        vfx_spec: dict[str, object] = {}
        spent_en = None
        total_kills = 0
        cur_x = cur_y = cur_z = 0.0
        eff_range = 24.0
        eff_attack_type = "ranged"
        crater_pos: tuple[float, float, float] | None = None
        grapple_pull_pos: tuple[float, float, float] | None = None
        cd_prefab = ""
        dismount_delta_comps: list[pc.Component] = []
        now = time.time()
        with state_lock:
            if mgr.is_dead:
                return
            mgr.cancel_recall()
            cur_x, cur_y, cur_z = player_state["x"], player_state["y"], player_state["z"]
            if aim_dir_override is not None and len(aim_dir_override) >= 3:
                aim_dir = (float(aim_dir_override[0]), float(aim_dir_override[1]), float(aim_dir_override[2]))
                hl_ov = math.hypot(aim_dir[0], aim_dir[2])
                cur_yaw = math.atan2(aim_dir[0], aim_dir[2]) if hl_ov > 1e-4 else float(player_state.get("yaw", 0.0))
            else:
                aim_dir = tuple(player_state.get("aim_dir", (0.0, 0.0, 1.0)))
                cur_yaw = float(player_state.get("yaw", 0.0))
            if skill_kind == "basic" and mgr.mounted and mgr.mount_slot != 13 and world_state.is_dragon_mount(mgr.mount_prefab):
                skill_kind = "dragon"
                skill_name = "神龙火球"
                final_dmg = max(12, int(eff_atk * _skill_mult["dragon"] * crit_mult * random.uniform(0.92, 1.08)))
                energy_cost = max(energy_cost, 15)
            elif skill_kind != "dragon" and mgr.mounted and mgr.mount_slot != 13:
                mgr.mounted = False
                mgr.gliding = False
                mgr.mount_slot = None
                mgr.hidden_slots.pop("0", None)
                cur_cls_d = int(mgr.active_class_id)
                cur_eq_d = mgr.equipped_collections.get(str(cur_cls_d), {})
                cur_h_d, cur_f_d, cur_w_d = world_state._extract_equipped_styles(cur_eq_d)
                eff_h_d = "" if mgr.hidden_slots.get("4") else cur_h_d
                eff_f_d = "" if mgr.hidden_slots.get("5") else cur_f_d
                c40_s_d = player_state.get("c40_state")
                dismount_delta_comps = [
                    pc.Component(81, world_state.build_comp81_mounted(False)),
                    pc.Component(66, world_state.build_comp66_hide_slot_delta(0, False)),
                ]
                if not world_state.comp40_is_intl():
                    sync_d = world_state.build_cn1044_appearance_sync_comps(
                        cur_cls_d,
                        weapon_bp=cur_w_d or None,
                        helm_bp=eff_h_d,
                        face_bp=eff_f_d,
                        hide_weapons=bool(mgr.hidden_slots.get("0")),
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        hide_face=bool(mgr.hidden_slots.get("5")),
                        equipped_costume=cur_eq_d.get("costume"),
                        equipped_collections=copy.deepcopy(mgr.equipped_collections),
                        c40_state=c40_s_d,
                        include_214=True,
                        include_219=False,
                    )
                    dismount_delta_comps.extend(pc.Component(c, b) for c, b in sync_d)
                else:
                    c40_dismount, new_k_d, next_k_d = world_state.build_comp40_class_delta(
                        cur_cls_d,
                        weapon_bp=cur_w_d or None,
                        helm_bp=eff_h_d,
                        face_bp=eff_f_d,
                        hide_weapons=bool(mgr.hidden_slots.get("0")),
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        equipped_costume=cur_eq_d.get("costume"),
                    )
                    if c40_s_d is not None:
                        c40_s_d["keys"] = new_k_d
                        c40_s_d["next_key"] = next_k_d
                    dismount_delta_comps.append(pc.Component(40, c40_dismount))
            vfx_spec = world_state.get_skill_vfx_spec(
                mgr.active_class_id, skill_kind,
                mount_prefab=mgr.mount_prefab, prefab_hint=prefab_hint,
            )
            if skill_kind == "dragon":
                cd_prefab = str(vfx_spec.get("ability") or prefab_hint or "abilities/dragon/friend_cannon")
            else:
                cd_prefab = world_state.get_hotbar_ability_prefab(mgr.active_class_id, skill_kind, prefab_hint)
            eff_attack_type = str(
                vfx_spec.get("attack_type")
                or ("ranged" if vfx_spec.get("mode") == "projectile" else "melee")
            )
            eff_range = float(max_range if max_range is not None else vfx_spec.get("range", 24.0))
            if aim_dir_override is None and abs(float(aim_dir[1])) < 1e-3:
                ax2, az2 = float(aim_dir[0]), float(aim_dir[2])
                ah2 = max(1e-4, math.hypot(ax2, az2))
                ux2, uz2 = ax2 / ah2, az2 / ah2
                best_d_p = float("inf")
                best_mob_p = None
                for ent_p in mgr.active_entities.values():
                    if ent_p.kind != "mob" or not ent_p.alive or abs(ent_p.y - cur_y) > 12.0:
                        continue
                    dx_m = ent_p.x - cur_x
                    dz_m = ent_p.z - cur_z
                    d_m = math.hypot(dx_m, dz_m)
                    if 0.2 <= d_m <= eff_range and ((dx_m / d_m) * ux2 + (dz_m / d_m) * uz2) >= 0.55:
                        if d_m < best_d_p:
                            best_d_p = d_m
                            best_mob_p = ent_p
                if best_mob_p is not None:
                    ay_est = max(-0.55, min(0.55, ((best_mob_p.y + 0.8) - (cur_y + 1.15)) / max(1.0, best_d_p)))
                    aim_dir = (ux2, ay_est, uz2)
            spent_en = mgr.consume_energy(energy_cost) if energy_cost > 0 else None
            if target_hint:
                t_cand = mgr.active_entities.get(target_hint)
                if t_cand and t_cand.kind == "chest" and math.hypot(t_cand.x - cur_x, t_cand.z - cur_z) <= min(eff_range, 10.0):
                    chest_hit_eid = t_cand.eid
            if not chest_hit_eid and skill_kind != "dragon":
                hits = mgr.damage_mobs_in_area(
                    cur_x, cur_y, cur_z, final_dmg,
                    max_range=eff_range,
                    aoe_radius=float(vfx_spec["aoe_radius"]),
                    max_targets=int(vfx_spec["max_targets"]),
                    prefer_eid=target_hint,
                    aim_dir=aim_dir,
                    biome_key=biome_key,
                    lp_eid=lp_eid,
                    attack_type=eff_attack_type,
                    origin_pos=origin_pos,
                    target_pos=target_pos,
                )
            if not hits and not chest_hit_eid:
                c_near = mgr.find_nearest_chest(cur_x, cur_z, max_range=min(eff_range, 7.5))
                if c_near is not None:
                    chest_hit_eid = c_near.eid

            if not chest_hit_eid:
                ax, ay, az = float(aim_dir[0]), float(aim_dir[1]), float(aim_dir[2])
                ahlen = max(1e-4, math.hypot(ax, az))
                ux, uz = ax / ahlen, az / ahlen
                uy = ay
                vyaw = cur_yaw
                spx0 = float(origin_pos[0]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_x + ux * 1.1)
                spy0 = float(origin_pos[1]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_y + 1.15)
                spz0 = float(origin_pos[2]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_z + uz * 1.1)
                if eff_attack_type == "ground_aoe" and target_pos is not None and len(target_pos) >= 3:
                    tgt_x, tgt_y, tgt_z = float(target_pos[0]), float(target_pos[1]) + 0.25, float(target_pos[2])
                elif hits:
                    pri = hits[0][0]
                    dx_p = pri.x - spx0
                    dz_p = pri.z - spz0
                    d_p = max(0.1, math.hypot(dx_p, dz_p))
                    ux, uz = dx_p / d_p, dz_p / d_p
                    vyaw = math.atan2(ux, uz)
                    uy = max(-0.45, min(0.45, (pri.y + 0.7 - spy0) / max(1.0, d_p)))
                    tgt_x, tgt_y, tgt_z = pri.x, pri.y + 0.5, pri.z
                else:
                    step_vis = min(8.0, eff_range * 0.65) if eff_attack_type == "ground_aoe" else min(3.5, eff_range * 0.65)
                    tgt_x = cur_x + ux * step_vis
                    tgt_y = cur_y + 0.5
                    tgt_z = cur_z + uz * step_vis

                vfx_eid = mgr.alloc_eid()
                vfx_mode = str(vfx_spec["mode"])
                vfx_life = float(vfx_spec["life"])
                wt_now, _ = mgr.current_world_times()
                skip_srv_vfx = bool(vfx_spec.get("skip_vfx")) or (not str(vfx_spec.get("prefab") or "").strip())
                vfx_msg = b""
                if skip_srv_vfx:
                    pass
                elif vfx_mode == "projectile" and skill_kind == "dragon":
                    spd = float(vfx_spec.get("speed") or 34.0)
                    max_r_d = float(vfx_spec.get("range") or 42.0)
                    dspx0 = float(origin_pos[0]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_x + ux * 1.6)
                    dspy0 = float(origin_pos[1]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_y + 1.8)
                    dspz0 = float(origin_pos[2]) if (origin_pos is not None and len(origin_pos) >= 3) else (cur_z + uz * 1.6)
                    # Raycast along 3D aim against live mobs and solid terrain blocks
                    n3_d = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
                    dux, duy, duz = ux / n3_d, uy / n3_d, uz / n3_d
                    if target_pos is not None and len(target_pos) >= 3:
                        ix, iy, iz = float(target_pos[0]), float(target_pos[1]), float(target_pos[2])
                        hit_dist_d = max(2.0, min(max_r_d, math.sqrt((ix - dspx0) ** 2 + (iy - dspy0) ** 2 + (iz - dspz0) ** 2)))
                    else:
                        hit_dist_d = max_r_d
                        ix = dspx0 + dux * max_r_d
                        iy = max(4.0, dspy0 + duy * max_r_d)
                        iz = dspz0 + duz * max_r_d
                        step_d = 1.5
                        while step_d <= max_r_d:
                            rx = dspx0 + dux * step_d
                            ry = dspy0 + duy * step_d
                            rz = dspz0 + duz * step_d
                            mob_block = False
                            for ent_m in mgr.active_entities.values():
                                if ent_m.kind == "mob" and ent_m.alive and abs(ent_m.y + 0.8 - ry) <= 2.4 and math.hypot(ent_m.x - rx, ent_m.z - rz) <= 2.6:
                                    mob_block = True
                                    break
                            surf_y_d = float(terrain_gen.surface_info_at(int(math.floor(rx)), int(math.floor(rz)))["y"])
                            vox_solid = not world_terrain.is_world_voxel_air(
                                server_port, int(math.floor(rx)), int(math.floor(ry)), int(math.floor(rz)), terrain_gen
                            )
                            if mob_block or vox_solid or ry <= surf_y_d + 0.4:
                                hit_dist_d = step_d
                                ix, iy, iz = rx, max(4.0, ry), rz
                                break
                            step_d += 1.0
                    flight_d = max(0.14, min(1.35, hit_dist_d / spd))
                    vfx_msg = world_state.build_ability_vfx_spawn_msg(
                        vfx_eid, str(vfx_spec["prefab"]), dspx0, dspy0, dspz0,
                        vx=dux * spd, vy=duy * spd, vz=duz * spd,
                        yaw=vyaw, owner_eid=lp_eid, mode="projectile",
                        world_time=wt_now, lifetime=flight_d + 0.18,
                        allow_block_damage=True,
                    )
                    if vfx_msg:
                        mgr.register_transient_vfx(vfx_eid, flight_d + 0.18, dspx0, dspy0, dspz0)
                    mgr.schedule_bomb_detonation(
                        now + flight_d, ix, iy, iz,
                        radius=float(vfx_spec.get("crater_radius") or 3.5),
                        dmg=final_dmg,
                        explosion_prefab=str(vfx_spec.get("impact_prefab") or "abilities/dragon/friend_cannon_explosion"),
                        proj_eid=vfx_eid,
                        owner_eid=lp_eid,
                    )
                    tgt_x, tgt_y, tgt_z = ix, iy, iz
                pf_low = (str(prefab_hint) + " " + str(vfx_spec.get("prefab", ""))).lower()
                is_terrain_bomb_skill = (
                    (int(mgr.active_class_id) == 9 and skill_kind == "skill1")
                    or ("item/bomb" in pf_low)
                )
                allow_vfx_block = bool(is_terrain_bomb_skill or skill_kind == "dragon")
                if skip_srv_vfx or (vfx_mode == "projectile" and skill_kind == "dragon"):
                    pass
                elif vfx_mode == "projectile":
                    spd = float(vfx_spec["speed"] or 34.0)
                    vfx_msg = world_state.build_ability_vfx_spawn_msg(
                        vfx_eid, str(vfx_spec["prefab"]), spx0, spy0, spz0,
                        vx=ux * spd, vy=uy * spd, vz=uz * spd,
                        yaw=vyaw, owner_eid=lp_eid, mode="projectile",
                        world_time=wt_now, lifetime=vfx_life,
                        allow_block_damage=allow_vfx_block,
                    )
                    if vfx_msg:
                        mgr.register_transient_vfx(vfx_eid, vfx_life, spx0, spy0, spz0)
                else:
                    if str(vfx_spec.get("spawn_at") or "") == "self":
                        ex_x, ex_y, ex_z = cur_x, cur_y + 0.5, cur_z
                    else:
                        ex_x, ex_y, ex_z = tgt_x, tgt_y, tgt_z
                    vfx_msg = world_state.build_ability_vfx_spawn_msg(
                        vfx_eid, str(vfx_spec["prefab"]), ex_x, ex_y, ex_z,
                        yaw=vyaw, owner_eid=lp_eid, mode="explosion",
                        world_time=wt_now, lifetime=vfx_life,
                        allow_block_damage=allow_vfx_block,
                    )
                    if vfx_msg:
                        mgr.register_transient_vfx(vfx_eid, vfx_life, ex_x, ex_y, ex_z)

                if is_terrain_bomb_skill:
                    crater_pos = (tgt_x, tgt_y, tgt_z)

                # Lunar Lancer (class_id == 11) M2 grapple spear throw -> hook stops cleanly at anchor and pulls all the way
                is_grapple_pull = (int(mgr.active_class_id) == 11 and skill_kind == "m2") or ("spear_throw" in pf_low)
                if is_grapple_pull:
                    n3_g = math.sqrt(ux * ux + uy * uy + uz * uz) or 1.0
                    gux, guy, guz = ux / n3_g, uy / n3_g, uz / n3_g
                    if hits:
                        pri_g = hits[0][0]
                        gx = float(pri_g.x - gux * 1.2)
                        gz = float(pri_g.z - guz * 1.2)
                        g_surf_y = float(terrain_gen.surface_info_at(int(math.floor(gx)), int(math.floor(gz)))["y"])
                        gy = max(float(pri_g.y) + 0.6, g_surf_y + 1.0)
                    elif target_pos is not None and len(target_pos) >= 3:
                        gx, gy, gz = float(target_pos[0]), float(target_pos[1]) + 0.9, float(target_pos[2])
                        g_surf_y = float(terrain_gen.surface_info_at(int(math.floor(gx)), int(math.floor(gz)))["y"])
                        gy = max(gy, g_surf_y + 0.9)
                    else:
                        gx = cur_x + gux * 26.0
                        gz = cur_z + guz * 26.0
                        g_surf_far = float(terrain_gen.surface_info_at(int(math.floor(gx)), int(math.floor(gz)))["y"])
                        gy = max(g_surf_far + 1.0, min(cur_y + 16.0, cur_y + guy * 26.0))
                        d_step = 2.0
                        while d_step <= 33.0:
                            rx = spx0 + gux * d_step
                            ry = spy0 + guy * d_step
                            rz = spz0 + guz * d_step
                            g_surf_y = float(terrain_gen.surface_info_at(int(math.floor(rx)), int(math.floor(rz)))["y"])
                            hit_block = (ry <= g_surf_y + 0.6) or (
                                not world_terrain.is_world_voxel_air(
                                    server_port, int(math.floor(rx)), int(math.floor(ry)), int(math.floor(rz)), terrain_gen
                                )
                            )
                            if hit_block:
                                back_d = max(1.2, d_step - 0.85)
                                gx = spx0 + gux * back_d
                                gz = spz0 + guz * back_d
                                g_surf_b = float(terrain_gen.surface_info_at(int(math.floor(gx)), int(math.floor(gz)))["y"])
                                gy = max(g_surf_b + 0.9, min(cur_y + 26.0, spy0 + guy * back_d + 0.35))
                                break
                            d_step += 0.5
                    gdx, gdy, gdz = gx - cur_x, gy - cur_y, gz - cur_z
                    g_dist_3d = math.sqrt(gdx * gdx + gdy * gdy + gdz * gdz)
                    if g_dist_3d > 33.0:
                        g_scale = 33.0 / g_dist_3d
                        gx = cur_x + gdx * g_scale
                        gy = cur_y + gdy * g_scale
                        gz = cur_z + gdz * g_scale
                        g_surf_y = float(terrain_gen.surface_info_at(int(math.floor(gx)), int(math.floor(gz)))["y"])
                        gy = max(gy, g_surf_y + 0.9)
                        g_dist_3d = 33.0
                    tgt_x, tgt_y, tgt_z = gx, gy, gz
                    g_spd = 52.0
                    t_flight = max(0.08, min(0.55, g_dist_3d / g_spd))
                    # Re-encode grapple spear projectile with exact flight lifetime so hook stops at anchor instead of flying endlessly
                    gd_eff = max(0.1, math.sqrt((gx - spx0) ** 2 + (gy - spy0) ** 2 + (gz - spz0) ** 2))
                    gvx = ((gx - spx0) / gd_eff) * g_spd
                    gvy = ((gy - spy0) / gd_eff) * g_spd
                    gvz = ((gz - spz0) / gd_eff) * g_spd
                    gyaw = math.atan2(gx - spx0, gz - spz0)
                    vfx_msg = world_state.build_ability_vfx_spawn_msg(
                        vfx_eid, str(vfx_spec["prefab"]), spx0, spy0, spz0,
                        vx=gvx, vy=gvy, vz=gvz, yaw=gyaw, owner_eid=lp_eid,
                        mode="projectile", world_time=wt_now, lifetime=t_flight,
                    )
                    mgr.register_transient_vfx(vfx_eid, t_flight, spx0, spy0, spz0)
                    expl_g = str(vfx_spec.get("impact_prefab") or "abilities/lunarlancer/revamp/spear_throw_grapple_effect_explosion")
                    mgr.schedule_delayed_vfx(now + t_flight, expl_g, gx, gy, gz, gyaw, lp_eid, mode="explosion", lifetime=0.65)
                    t_pull = max(1.0, min(2.4, g_dist_3d / 16.0 + 0.7))
                    mgr.schedule_grapple_pull(
                        now + t_flight,
                        now + t_flight + t_pull,
                        (cur_x, cur_y, cur_z),
                        (gx, gy, gz),
                        cur_yaw,
                        lp_eid,
                    )

                pf_all_low = (str(prefab_hint) + " " + str(vfx_spec.get("prefab", "")) + " " + cd_prefab).lower()
                if "blast_jump" in pf_all_low or "lunar_leap" in pf_all_low:
                    dash_vel_msg = build_add_external_velocity_rpc(lp_eid, ux * 10.5, 13.5, uz * 10.5)
                elif any(k in pf_all_low for k in ("knight/charge", "stasis_blade", "sugarcrash", "trickster/blink", "nimble_dance")):
                    dash_vel_msg = build_add_external_velocity_rpc(lp_eid, ux * 18.0, 2.5, uz * 18.0)

                if (
                    any(k in pf_all_low for k in ("shield_heal", "sugarcrash", "active_spears", "ultimate_song", "chloromancer/seedling"))
                    and "seedling_lasher" not in pf_all_low
                    and mgr.max_hp > 0
                ):
                    heal_amt = max(1, int(mgr.max_hp * 0.25))
                    mgr.hp = min(mgr.max_hp, mgr.hp + heal_amt)
                    heal_hp_msg = build_set_health_local_rpc(lp_eid, mgr.hp)

                # Neon Ninja M2 / shadow_flip_effect_shoot 3-shuriken fan throw
                sh_pf = str(vfx_spec.get("shuriken_prefab") or "")
                if not sh_pf and "shadow_flip_effect_shoot" in pf_all_low:
                    sh_pf = "abilities/neonninja/shadow_flip_effect_bullet_3"
                if world_state.comp40_is_intl() and sh_pf:
                    base_ang = math.atan2(ux, uz)
                    for d_ang in (-0.16, 0.0, 0.16):
                        ang_s = base_ang + d_ang
                        sx_u, sz_u = math.sin(ang_s), math.cos(ang_s)
                        seid = mgr.alloc_eid()
                        spx_s, spy_s, spz_s = cur_x + sx_u * 1.0, cur_y + 1.15, cur_z + sz_u * 1.0
                        extra_vfx_msgs.append(world_state.build_ability_vfx_spawn_msg(
                            seid, sh_pf, spx_s, spy_s, spz_s,
                            vx=sx_u * 38.0, vy=0.0, vz=sz_u * 38.0,
                            yaw=ang_s, owner_eid=lp_eid, mode="projectile",
                            world_time=wt_now, lifetime=0.85,
                        ))
                        mgr.register_transient_vfx(seid, 0.85, spx_s, spy_s, spz_s)

                # Two-stage projectile -> secondary explosion VFX (Client461 captured skills)
                if world_state.comp40_is_intl() and vfx_spec.get("impact_prefab"):
                    imp_eid = mgr.alloc_eid()
                    extra_vfx_msgs.append(world_state.build_ability_vfx_spawn_msg(
                        imp_eid, str(vfx_spec["impact_prefab"]), tgt_x, tgt_y, tgt_z,
                        yaw=vyaw, owner_eid=lp_eid, mode="explosion",
                        world_time=wt_now, lifetime=0.85,
                        allow_block_damage=allow_vfx_block,
                    ))
                    mgr.register_transient_vfx(imp_eid, 0.85, tgt_x, tgt_y, tgt_z)

                # Empowered Gem passive #1: Crit Nova DoT radial bullets (3.5s CD)
                if world_state.comp40_is_intl() and hits and is_crit and (now - mgr.last_gem_nova_t) >= 3.5:
                    mgr.last_gem_nova_t = now
                    pri_m = hits[0][0]
                    for i_n in range(3):
                        ang_n = (i_n * 2.0 * math.pi) / 3.0 + cur_yaw
                        vx_n, vz_n = math.cos(ang_n) * 18.0, math.sin(ang_n) * 18.0
                        neid = mgr.alloc_eid()
                        nx_m, ny_m, nz_m = pri_m.x + math.cos(ang_n) * 0.8, pri_m.y + 0.8, pri_m.z + math.sin(ang_n) * 0.8
                        extra_vfx_msgs.append(world_state.build_ability_vfx_spawn_msg(
                            neid, "abilities/gems/nova_dot_bullet",
                            nx_m, ny_m, nz_m,
                            vx=vx_n, vy=0.0, vz=vz_n, yaw=math.atan2(vx_n, vz_n),
                            owner_eid=lp_eid, mode="projectile", world_time=wt_now, lifetime=0.85,
                        ))
                        mgr.register_transient_vfx(neid, 0.85, nx_m, ny_m, nz_m)

                # Empowered Gem passive #2: Explosive Finale on skill/ult kills (Lv.15+, 6s cooldown; never on basic melee swings)
                first_killed = next((m for m, k_m, _ in hits if k_m), None)
                if (
                    world_state.comp40_is_intl()
                    and first_killed is not None
                    and int(mgr.level) >= 15
                    and skill_kind != "basic"
                    and (now - float(getattr(mgr, "last_gem_expl_t", 0.0))) >= 6.0
                ):
                    mgr.last_gem_expl_t = now
                    geid = mgr.alloc_eid()
                    extra_vfx_msgs.append(world_state.build_ability_vfx_spawn_msg(
                        geid, "abilities/solarion/prismatic_burst_explosion",
                        first_killed.x, first_killed.y + 0.6, first_killed.z,
                        yaw=vyaw, owner_eid=lp_eid, mode="explosion",
                        world_time=wt_now, lifetime=0.85,
                    ))
                    mgr.register_transient_vfx(geid, 0.85, first_killed.x, first_killed.y + 0.6, first_killed.z)
                    splash_gem = max(1, int(final_dmg * 0.35))
                    hit_eids = {m.eid for m, _, _ in hits}
                    gem_targets = [
                        ent for ent in mgr.active_entities.values()
                        if ent.kind == "mob" and ent.alive and ent.eid not in hit_eids
                        and abs(ent.y - first_killed.y) <= 5.5
                        and math.hypot(ent.x - first_killed.x, ent.z - first_killed.z) <= 5.5
                    ][:3]
                    for smob in gem_targets:
                        skl, sle = mgr._apply_damage_to_mob(smob, splash_gem, biome_key=biome_key, lp_eid=lp_eid)
                        hits.append((smob, skl, sle))

            # Pinata God Shadow Titan part-break mechanics (DetachPart RPC on HP thresholds)
            for m, _, _ in hits:
                if "pinatagod" in str(m.label).lower() and m.max_hp > 0:
                    ratio = max(0.0, m.hp / float(m.max_hp))
                    for thr, part_name in ((0.75, "AP_muzzle_L"), (0.50, "AP_muzzle_R"), (0.25, "AP_ring")):
                        if ratio <= thr and part_name not in m.detached_parts:
                            m.detached_parts.add(part_name)
                            detach_rpcs.append((m.eid, part_name))

            any_killed = False
            for m, killed, _ in hits:
                if killed:
                    any_killed = True
                    kill_reports_map[m.eid] = mgr.pop_kill_report(m.eid) or {
                        "is_boss": bool(getattr(m, "is_boss", False)),
                        "xp": 110, "flux": 75, "glim": 150,
                        "direct_bag_keys": ["item/crafting/warpseed"],
                        "direct_toasts": [(world_state.get_item_loc_name("item/crafting/flux"), 75)],
                        "ground_drops": [], "boss_chest": None, "poi_cleared_eid": 0,
                    }
            kill_flask_msgs: list[tuple[int, bytes]] = []
            if any_killed:
                cur_eq_kf = mgr.equipped_collections.get(str(mgr.active_class_id), {})
                cur_flask_kf = str(cur_eq_kf.get("flask") or "collections/flask/vial_deathrecharge")
                low_fkf = cur_flask_kf.lower()
                if "deathrecharge" in low_fkf or "kill" in low_fkf:
                    restored_fl = mgr.restore_flask_charge(1)
                    if restored_fl is not None:
                        old_fl_k, new_fl_k = restored_fl
                        wt_kf, _ = mgr.current_world_times()
                        kill_flask_msgs = [
                            (0x06A9613B, build_on_fuel_changed_rpc(lp_eid, float(old_fl_k), float(new_fl_k))),
                            (0x0C814638, pc.encode_component_delta(
                                lp_eid, [pc.Component(230, world_state.build_comp230_flask_delta(float(new_fl_k), wt_kf))]
                            )),
                            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, "abilities/equipment/flask_restorecharge_effect")),
                        ]
            total_kills = mgr.kills
            if any_killed:
                kill_bag_snapshot = (
                    mgr.cubits,
                    mgr.credits,
                    mgr.build_session_bag_deltas(),
                )
                mgr.save_player_pos(cur_x, cur_y, cur_z)

        if crater_pos is not None:
            broken_ores_cr: list[tuple[int, int]] = []
            world_terrain.carve_explosion_crater(
                server_port, peer_ip, terrain_gen,
                crater_pos[0], crater_pos[1], crater_pos[2], radius=3.0,
                spawn_x=default_sp_x if is_hub_live else terrain_gen.spawn_x,
                spawn_z=default_sp_z if is_hub_live else terrain_gen.spawn_z,
                safe_radius=aoi_safe_radius, is_hub=is_hub_live,
                broken_ores_out=broken_ores_cr,
            )
            if broken_ores_cr:
                ore_msgs_cr = grant_broken_ore_drops(lp_eid, broken_ores_cr)
                if ore_msgs_cr:
                    writer.inject(ore_msgs_cr, label="OreBombDrop")

        if chest_hit_eid:
            if spent_en is not None:
                writer.inject([(0x06A9613B, build_set_energy_local_rpc(lp_eid, spent_en))], label="SpendEnergy")
            collect_loot_drop(chest_hit_eid, lp_eid)
            return

        msgs: list[tuple[int, bytes]] = []
        if dismount_delta_comps:
            msgs.append((0x0C814638, pc.encode_component_delta(lp_eid, dismount_delta_comps)))
        if spent_en is not None:
            msgs.append((0x06A9613B, build_set_energy_local_rpc(lp_eid, spent_en)))
        if heal_hp_msg:
            msgs.append((0x06A9613B, heal_hp_msg))
        if dash_vel_msg:
            msgs.append((0x06A9613B, dash_vel_msg))
        if vfx_msg:
            msgs.append((0x0C31A170, vfx_msg))
        for evmsg in extra_vfx_msgs:
            if evmsg:
                msgs.append((0x0C31A170, evmsg))
        if skill_kind in ("m2", "skill1", "ult", "dragon") and (cd_prefab or vfx_spec.get("prefab")):
            msgs.append((0x06A9613B, build_cooldown_complete_rpc(lp_eid, cd_prefab or str(vfx_spec["prefab"]))))
        if kill_flask_msgs:
            msgs.extend(kill_flask_msgs)

        if not hits:
            if msgs:
                writer.inject(msgs, label="SkillVFX")
            log(f"[{tag}] [Combat] {skill_name} 释放特效 (范围 {eff_range:.1f}m [{eff_attack_type}] 无存活目标)")
            return

        _emit_combat_hit_msgs(
            hits, final_dmg, is_crit, lp_eid, cur_x, cur_z,
            kill_reports_map, kill_bag_snapshot, total_kills,
            skill_name=skill_name, pre_msgs=msgs, detach_rpcs=detach_rpcs,
        )

    def launch_bomb_projectile(
        lp_eid: int,
        origin_pos: tuple[float, float, float] | None = None,
        aim_dir_override: tuple[float, float, float] | None = None,
        target_pos: tuple[float, float, float] | None = None,
    ):
        spec = world_state.BOMB_ITEM_VFX_SPEC
        g_acc = float(spec.get("gravity", -46.0))
        spd = float(spec.get("speed", 26.0))
        rad = float(spec.get("crater_radius", 3.5))
        now = time.time()
        with state_lock:
            if mgr.is_dead:
                return
            mgr.cancel_recall()
            mgr.mounted = False
            mgr.gliding = False
            mgr.mount_slot = None
            cur_x, cur_y, cur_z = player_state["x"], player_state["y"], player_state["z"]
            if aim_dir_override is not None and len(aim_dir_override) >= 3:
                ax, ay, az = float(aim_dir_override[0]), float(aim_dir_override[1]), float(aim_dir_override[2])
            else:
                ax, ay, az = tuple(player_state.get("aim_dir", (0.0, 0.0, 1.0)))
            hl = math.hypot(ax, az)
            if hl > 1e-4:
                ux, uz = ax / hl, az / hl
            else:
                cy = float(player_state.get("yaw", 0.0))
                ux, uz = math.sin(cy), math.cos(cy)
            byaw = math.atan2(ux, uz)
            if origin_pos is not None and len(origin_pos) >= 3:
                ox, oy, oz = float(origin_pos[0]), float(origin_pos[1]), float(origin_pos[2])
            else:
                ox, oy, oz = cur_x + ux * 0.9, cur_y + 1.25, cur_z + uz * 0.9
            if target_pos is not None and len(target_pos) >= 3:
                tx, ty, tz = float(target_pos[0]), float(target_pos[1]), float(target_pos[2])
                hd = max(1.0, min(22.0, math.hypot(tx - ox, tz - oz)))
                ux, uz = (tx - ox) / max(0.1, math.hypot(tx - ox, tz - oz)), (tz - oz) / max(0.1, math.hypot(tx - ox, tz - oz))
                byaw = math.atan2(ux, uz)
                flight_t = max(0.35, min(1.25, hd / max(8.0, spd * 0.72)))
                vx = ux * (hd / flight_t)
                vz = uz * (hd / flight_t)
                vy = ((ty + 0.5) - oy - 0.5 * g_acc * flight_t * flight_t) / flight_t
                lx, ly, lz = tx, ty, tz
            else:
                pitch_u = max(0.26, min(0.65, ay * 0.65 + 0.36))
                hscale = math.sqrt(max(0.1, 1.0 - pitch_u * pitch_u))
                vx = ux * hscale * spd
                vy = pitch_u * spd
                vz = uz * hscale * spd
                flight_t = 1.25
                lx = ox + vx * flight_t
                lz = oz + vz * flight_t
                ly = max(2.2, oy + vy * flight_t + 0.5 * g_acc * flight_t * flight_t)
                cc_b = getattr(terrain_gen, "_chunk_cache", None)
                t_step = 0.04
                while t_step <= 1.50:
                    sx_t = ox + vx * t_step
                    sz_t = oz + vz * t_step
                    sy_t = oy + vy * t_step + 0.5 * g_acc * t_step * t_step
                    if sy_t <= 2.2:
                        flight_t = t_step
                        lx, ly, lz = sx_t, 2.2, sz_t
                        break
                    ix_t, iy_t, iz_t = int(math.floor(sx_t)), int(math.floor(sy_t)), int(math.floor(sz_t))
                    hit_solid = False
                    if cc_b is not None:
                        m_t = cc_b.get_voxel_mat(ix_t, iy_t, iz_t)
                        hit_solid = m_t not in (0, 5, 59, world_terrain.MAT_WATER, world_terrain.MAT_WATER_DEEP)
                    else:
                        hit_solid = not world_terrain.is_world_voxel_air(server_port, ix_t, iy_t, iz_t, terrain_gen)
                    if hit_solid:
                        flight_t = t_step
                        lx, ly, lz = sx_t, max(2.2, sy_t), sz_t
                        break
                    t_step += 0.025
            wt_now, _ = mgr.current_world_times()
            proj_eid = mgr.alloc_eid()
            proj_msg = world_state.build_ability_vfx_spawn_msg(
                proj_eid, str(spec["prefab"]), ox, oy, oz,
                vx=vx, vy=vy, vz=vz, gravity=g_acc,
                yaw=byaw, owner_eid=lp_eid, mode="projectile",
                world_time=wt_now, lifetime=flight_t + 0.25, allow_block_damage=True,
            )
            mgr.register_transient_vfx(proj_eid, flight_t + 0.25, ox, oy, oz)
            mgr.schedule_bomb_detonation(
                now + flight_t, lx, ly, lz,
                radius=rad, dmg=3200,
                explosion_prefab=str(spec["explosion_prefab"]),
                proj_eid=proj_eid, owner_eid=lp_eid,
            )
        writer.inject([(0x0C31A170, proj_msg)], label="BombThrow")
        log(f"[{tag}] [Bomb] 投掷炸弹 @ ({ox:.1f},{oy:.1f},{oz:.1f}) -> 预计落点 ({lx:.1f},{ly:.1f},{lz:.1f}) t={flight_t:.2f}s")

    threading.Thread(target=world_sim_thread, daemon=True).start()

    def complete_player_respawn(reason: str = "自动重生"):
        with state_lock:
            r_eid = int(player_state["lp_eid"])
            old_fl = int(mgr.flask_charges)
            rhp, ren, rfl = mgr.respawn_player()
            wt_rsp, _ = mgr.current_world_times()
            mgr.mounted = False
            mgr.gliding = False
            mgr.mount_slot = None
            mgr.hidden_slots.pop("0", None)
            mgr._pending_grapples.clear()
            mgr.cancel_recall()
            f_old_rsp = mgr.cancel_fishing()
            if not is_proc_world and default_sp_y is not None and os.environ.get("TROVE_PROC_TERRAIN", "1") == "0":
                sx, sy, sz = float(default_sp_x), float(default_sp_y), float(default_sp_z)
            else:
                sx, sz = float(terrain_gen.spawn_x), float(terrain_gen.spawn_z)
                if hasattr(terrain_gen, "outpost_surface_y"):
                    sy = float(terrain_gen.outpost_surface_y(int(math.floor(sx)), int(math.floor(sz)))) + 1.5
                else:
                    sy_g, _, _ = terrain_gen.height_at(int(math.floor(sx)), int(math.floor(sz)))
                    sy = float(sy_g) + 2.0
            player_state["x"], player_state["y"], player_state["z"] = sx, sy, sz
            player_state["respawn_lock_until"] = time.time() + 0.8
            cur_cls_r = int(mgr.active_class_id)
            cur_eq_r = mgr.equipped_collections.get(str(cur_cls_r), {})
            cur_h_r, cur_f_r, cur_w_r = world_state._extract_equipped_styles(cur_eq_r)
            eff_h_r = "" if mgr.hidden_slots.get("4") else cur_h_r
            eff_f_r = "" if mgr.hidden_slots.get("5") else cur_f_r
            c40_s_r = player_state.get("c40_state")
            respawn_app_comps = [
                pc.Component(81, world_state.build_comp81_mounted(False)),
                pc.Component(66, world_state.build_comp66_hide_slot_delta(0, False)),
            ]
            if not world_state.comp40_is_intl():
                sync_r = world_state.build_cn1044_appearance_sync_comps(
                    cur_cls_r,
                    weapon_bp=cur_w_r or None,
                    helm_bp=eff_h_r,
                    face_bp=eff_f_r,
                    hide_weapons=bool(mgr.hidden_slots.get("0")),
                    hide_hat=bool(mgr.hidden_slots.get("4")),
                    hide_face=bool(mgr.hidden_slots.get("5")),
                    equipped_costume=cur_eq_r.get("costume"),
                    equipped_collections=copy.deepcopy(mgr.equipped_collections),
                    c40_state=c40_s_r,
                    include_214=True,
                    include_219=False,
                )
                respawn_app_comps.extend(pc.Component(c, b) for c, b in sync_r)
            else:
                c40_rsp, new_k_r, next_k_r = world_state.build_comp40_class_delta(
                    cur_cls_r,
                    weapon_bp=cur_w_r or None,
                    helm_bp=eff_h_r,
                    face_bp=eff_f_r,
                    hide_weapons=bool(mgr.hidden_slots.get("0")),
                    hide_hat=bool(mgr.hidden_slots.get("4")),
                    equipped_costume=cur_eq_r.get("costume"),
                )
                if c40_s_r is not None:
                    c40_s_r["keys"] = new_k_r
                    c40_s_r["next_key"] = next_k_r
                respawn_app_comps.append(pc.Component(40, c40_rsp))
            _refresh_mp_pos(sx, sy, sz, float(player_state.get("yaw", 0.0)), moving=False)
            _refresh_mp_appearance()
        world_terrain.publish_player_position(server_port, peer_ip, sx, sy, sz)
        inter_state["target"] = 0
        inter_state["is_ability"] = False
        rmsg_list = list(_fishing_cancel_msgs(r_eid, f_old_rsp))
        rmsg_list.extend([
            (0x06A9613B, build_game_rpc(r_eid, "EndInteraction", b"")),
            (0x06A9613B, build_set_velocity_rpc(r_eid, 0.0, 0.0, 0.0)),
            (0x06A9613B, build_teleport_to_rpc(r_eid, sx, sy, sz)),
            (0x06A9613B, build_set_health_local_rpc(r_eid, rhp)),
            (0x06A9613B, build_set_energy_local_rpc(r_eid, ren)),
            (0x06A9613B, build_on_fuel_changed_rpc(r_eid, float(old_fl), float(rfl))),
            (0x0C814638, pc.encode_component_delta(
                r_eid, [pc.Component(230, world_state.build_comp230_flask_delta(float(rfl), wt_rsp))]
            )),
            (0x06A9613B, build_play_dying_effects_rpc(r_eid, 0.0, 1.0, 0.0, active=False)),
            (0x06A9613B, build_on_player_resurrect_rpc(r_eid)),
            (0x06A9613B, build_play_claim_effect_rpc(r_eid)),
            (0x0C814638, pc.encode_component_delta(r_eid, respawn_app_comps)),
        ])
        writer.inject(rmsg_list, label="PlayerRespawn")
        log(f"[{tag}] [Player] ★ {reason} -> ({sx:.1f}, {sy:.1f}, {sz:.1f}) HP={rhp}")

    def start_homeworld_recall(now_ts: float):
        if (not is_hub_live and server_port != 37012) and homeworld_cb is None:
            return
        with state_lock:
            if mgr.is_dead:
                return
            started = mgr.start_recall(
                now_ts, player_state["x"], player_state["y"], player_state["z"], duration=0.6
            )
            r_eid = player_state["lp_eid"]
        if started:
            writer.inject_rpc(build_game_rpc(r_eid, "BeginInteraction", rpc_codec.arg_u64(r_eid)), label="RecallBegin")
            log(f"[{tag}] [Recall] ⏳ 开始回城引导（松开 H 且未移动或长按 0.6 秒即可回城）...")

    def emit_refill_station_full_heal(lp_eid: int, target_eid: int = 0, reason: str = "生命药瓶补给站"):
        with state_lock:
            if mgr.is_dead:
                return
            old_fl = int(mgr.flask_charges)
            mgr.hp = mgr.max_hp
            mgr.energy = mgr.max_energy
            mgr.flask_charges = mgr.max_flask_charges
            mgr.fuel = mgr.max_fuel
            hp_r, en_r, fl_r = mgr.hp, mgr.energy, mgr.flask_charges
            cur_eq = mgr.equipped_collections.get(str(mgr.active_class_id), {})
            cur_flask = cur_eq.get("flask") or "collections/flask/vial_deathrecharge"
            wt_rf, _ = mgr.current_world_times()
        hp_sync = hp_r
        refill_msgs: list[tuple[int, bytes]] = []
        if target_eid:
            refill_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(target_eid))))
        refill_msgs.extend([
            (0x06A9613B, build_set_health_local_rpc(lp_eid, hp_sync)),
            (0x06A9613B, build_set_energy_local_rpc(lp_eid, en_r)),
            (0x06A9613B, build_on_fuel_changed_rpc(lp_eid, float(old_fl), float(fl_r))),
            (0x0C814638, pc.encode_component_delta(
                lp_eid, [pc.Component(230, world_state.build_comp230_flask_delta(float(fl_r), wt_rf))]
            )),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, cur_flask)),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, "abilities/equipment/use_flask_health_40")),
            (0x06A9613B, build_receive_effect_reset_rpc(lp_eid)),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
        ])
        if target_eid:
            refill_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")))
        writer.inject(refill_msgs, label="FlaskRefiller")
        log(f"[{tag}] [Interact] ★ {reason}: HP={hp_r} (sync={hp_sync}) EN={en_r} Flask={fl_r}/{mgr.max_flask_charges}")

    def handle_flask_heal(lp_eid: int):
        with state_lock:
            if mgr.is_dead:
                return
            old_fl = int(mgr.flask_charges)
            ok, new_hp, new_en, rem = mgr.use_flask()
            cur_eq_f = mgr.equipped_collections.get(str(mgr.active_class_id), {})
            cur_flask_f = cur_eq_f.get("flask") or "collections/flask/vial_deathrecharge"
            wt_fl, _ = mgr.current_world_times()
        if not ok:
            writer.inject([
                (0x06A9613B, build_on_fuel_changed_rpc(lp_eid, 0.0, 0.0)),
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(230, world_state.build_comp230_flask_delta(0.0, wt_fl))]
                )),
            ], label="FlaskEmpty")
            log(f"[{tag}] [Flask] 药水已耗尽 (0/{mgr.max_flask_charges})")
            return
        writer.inject([
            (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp)),
            (0x06A9613B, build_set_energy_local_rpc(lp_eid, new_en)),
            (0x06A9613B, build_on_fuel_changed_rpc(lp_eid, float(old_fl), float(rem))),
            (0x0C814638, pc.encode_component_delta(
                lp_eid, [pc.Component(230, world_state.build_comp230_flask_delta(float(rem), wt_fl))]
            )),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, cur_flask_f)),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, "abilities/equipment/use_flask_health_40")),
        ], label="FlaskHeal")
        log(f"[{tag}] [Flask] ♥ 使用药水回复 -> HP={new_hp}/{mgr.max_hp} Energy={new_en} (剩余 {rem}/{mgr.max_flask_charges})")

    def toggle_special_mount(lp_eid: int, slot_num: int, cat_name: str, default_prefab: str, label_zh: str):
        """Toggle boat (slot 14) / magrider (slot 22) / mount (slot 12) cleanly."""
        with state_lock:
            if mgr.is_dead:
                return
            mgr.cancel_recall()
            if mgr.mounted and mgr.mount_slot == slot_num:
                mgr.mounted = False
                mgr.gliding = False
                mgr.mount_slot = None
                cur_pf = default_prefab
                writer.inject([(
                    0x0C814638,
                    pc.encode_component_delta(lp_eid, [
                        pc.Component(81, world_state.build_comp81_mounted(False)),
                        pc.Component(137, world_state.build_comp137_mount(cur_pf, active=False)),
                    ]),
                )], label=f"{cat_name.capitalize()}Off")
                log(f"[{tag}] [Character] 离开{label_zh} -> {cur_pf}")
                return
            f_old_sp = mgr.cancel_fishing()
            cur_cls = str(mgr.active_class_id)
            cur_pf = (
                mgr.equipped_collections.get(cur_cls, {}).get(cat_name)
                or mgr.equipped_collections.get("global", {}).get(cat_name)
                or default_prefab
            )
            mgr.mounted = True
            mgr.gliding = False
            mgr.mount_slot = int(slot_num)
        writer.inject([
            (0x0C814638, pc.encode_component_delta(lp_eid, [
                pc.Component(81, world_state.build_comp81_mounted(True, slot=slot_num)),
                pc.Component(137, world_state.build_comp137_mount(cur_pf, active=True)),
            ])),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, cur_pf)),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
        ] + _fishing_cancel_msgs(lp_eid, f_old_sp), label=f"{cat_name.capitalize()}On")
        log(f"[{tag}] [Character] 激活{label_zh} -> {cur_pf}")

    def handle_fishing_action(lp_eid: int, pole_prefab: str = ""):
        now_f = time.time()
        with state_lock:
            if mgr.is_dead:
                return
            mgr.cancel_recall()
            mgr.mounted = False
            mgr.gliding = False
            mgr.mount_slot = None
            if mgr.fishing_state is not None:
                res = mgr.reel_fishing(now_f)
                bag_snap = (mgr.cubits, mgr.credits, mgr.build_session_bag_deltas()) if res.get("caught") else None
                if res.get("caught"):
                    mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
            else:
                res = None
                cur_x, cur_y, cur_z = player_state["x"], player_state["y"], player_state["z"]
                cyaw = float(player_state.get("yaw", 0.0))
                ax_f, _, az_f = tuple(player_state.get("aim_dir", (math.sin(cyaw), 0.0, math.cos(cyaw))))
                hl_f = math.hypot(ax_f, az_f)
                ux_f, uz_f = (ax_f / hl_f, az_f / hl_f) if hl_f > 1e-4 else (math.sin(cyaw), math.cos(cyaw))
                bx_t, by_t, bz_t = cur_x + ux_f * 7.5, cur_y, cur_z + uz_f * 7.5
                liq_kind = "lava" if biome_key == "dragonfire" else ("chocolate" if biome_key == "candoria" else "water")
                for d_f in range(3, 15):
                    sx_i = int(math.floor(cur_x + ux_f * float(d_f)))
                    sz_i = int(math.floor(cur_z + uz_f * float(d_f)))
                    sinfo = terrain_gen.surface_info_at(sx_i, sz_i)
                    sy_i = float(sinfo.get("y", cur_y))
                    mat_at = int(cc_init.get_voxel_mat(sx_i, int(round(sy_i)), sz_i)) if cc_init is not None else 0
                    is_liq = (not sinfo.get("dry", True)) or mat_at in (world_terrain.MAT_WATER, world_terrain.MAT_WATER_DEEP, 7, 8, 9)
                    if is_liq or d_f == 8:
                        bx_t, bz_t = cur_x + ux_f * float(d_f), cur_z + uz_f * float(d_f)
                        by_t = max(float(terrain_gen.local_sea_level()) if terrain_gen.local_sea_level() > 0 else sy_i, sy_i) + 0.25
                        if is_liq:
                            liq_kind = "lava" if biome_key == "dragonfire" else ("chocolate" if biome_key == "candoria" else "water")
                            break
                pf_pole = pole_prefab or mgr.equipped_collections.get(str(mgr.active_class_id), {}).get("fishing") or "collections/fishing/basic_pole"
                bob_proj = pf_pole.replace("_pole", "_bobber_projectile")
                if not world_state._is_safe_spawnable_vfx_prefab(bob_proj, "projectile"):
                    bob_proj = "collections/fishing/basic_bobber_projectile"
                beid = mgr.alloc_eid()
                wt_f, _ = mgr.current_world_times()
                cast_msg = world_state.build_ability_vfx_spawn_msg(
                    beid, bob_proj, cur_x + ux_f * 0.9, cur_y + 1.4, cur_z + uz_f * 0.9,
                    vx=ux_f * 14.0, vy=4.0, vz=uz_f * 14.0, yaw=cyaw, owner_eid=lp_eid,
                    mode="projectile", world_time=wt_f, lifetime=6.0, gravity=-14.0,
                )
                mgr.start_fishing(now_f, (cur_x, cur_y, cur_z), (bx_t, by_t, bz_t), liq_kind, pf_pole, beid)
                lure_bag = mgr.build_session_bag_deltas()
        if res is not None:
            beid_old = int(res.get("bobber_eid") or 0)
            msgs_r: list[tuple[int, bytes]] = [(0x06A9613B, build_cancel_fishing_rpc(lp_eid))]
            if beid_old:
                msgs_r.append(_despawn_msg_for_pos(beid_old, float(res.get("x", 0.0)), float(res.get("y", 0.0)), float(res.get("z", 0.0))))
            if res.get("caught"):
                if bag_snap is not None:
                    cub_b, crd_b, b_dels = bag_snap
                    comps_r = [pc.Component(83, world_state.build_store_currency_comp83_delta(cub_b, crd_b))]
                    for cid_b, blob_b in b_dels:
                        comps_r.append(pc.Component(cid_b, blob_b))
                    msgs_r.append((0x0C814638, pc.encode_component_delta(lp_eid, comps_r)))
                msgs_r.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                msgs_r.append((0x06A9613B, build_on_queued_text_items_rpc(lp_eid, res["toasts"])))
                msgs_r.append((0x06A9613B, build_cooldown_complete_rpc(lp_eid, str(res.get("pole") or "collections/fishing/basic_pole"))))
                writer.inject(msgs_r, label="FishingCatch")
                emit_grant_xp(int(res.get("xp", 140)), lp_eid)
                log(f"[{tag}] [Fishing] 🐟 钓获奖励 -> item={res['item']} Flux+{res['flux']} Glim+{res['glim']}")
            else:
                writer.inject(msgs_r, label="FishingCancel")
                log(f"[{tag}] [Fishing] 收杆过早，未上钩 ({res.get('reason')})")
            return
        c_msgs: list[tuple[int, bytes]] = []
        if cast_msg:
            c_msgs.append((0x0C31A170, cast_msg))
        if lure_bag:
            c_msgs.append((0x0C814638, pc.encode_component_delta(lp_eid, [pc.Component(c, b) for c, b in lure_bag])))
        c_msgs.append((0x06A9613B, build_cooldown_complete_rpc(lp_eid, pf_pole)))
        writer.inject(c_msgs, label="FishingCast")
        log(f"[{tag}] [Fishing] 🎣 抛竿下钩 -> 落点 ({bx_t:.1f},{by_t:.1f},{bz_t:.1f}) [{liq_kind}]")

    def handle_open_lootbox(lp_eid: int, box_prefab: str = ""):
        with state_lock:
            if mgr.is_dead:
                return
            prior_cols_lb = list(mgr.unlocked_collections)
            res = mgr.open_lootbox(box_prefab)
            if res is None:
                return
            b_dels = mgr.build_session_bag_deltas()
            col_d = (
                world_state.build_collection_unlock_delta([res["collection"]], existing_collections=prior_cols_lb)
                if res.get("collection") else b""
            )
            cub_o, crd_o = mgr.cubits, mgr.credits
            player_state["save_dirty"] = True
        comps_o = [pc.Component(83, world_state.build_store_currency_comp83_delta(cub_o, crd_o))]
        for cid_b, blob_b in b_dels:
            comps_o.append(pc.Component(cid_b, blob_b))
        if col_d:
            comps_o.append(pc.Component(222, col_d))
        msgs_o = [
            (0x0C814638, pc.encode_component_delta(lp_eid, comps_o)),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
            (0x06A9613B, build_on_queued_text_items_rpc(lp_eid, res["toasts"])),
            (0x06A9613B, build_cooldown_complete_rpc(lp_eid, str(res["box"]))),
            (0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")),
        ]
        writer.inject(msgs_o, label="OpenLootbox")
        log(f"[{tag}] [Lootbox] 🎁 开启宝箱 {res['box']} -> Flux+{res['flux']} Glim+{res['glim']} items={res['items']} col={res['collection'] or '-'}")

    def handle_deconstruct(lp_eid: int, rpc_obj, *, deconstruct_all: bool = False):
        slots = [int(v) for t, v in rpc_obj.args if t == rpc_codec.TAG_INT64 and isinstance(v, int)]
        with state_lock:
            prior_cols_d = list(mgr.unlocked_collections)
            res = mgr.deconstruct_items(slots, deconstruct_all=deconstruct_all)
            b_dels = mgr.build_session_bag_deltas()
            col_d_dec = (
                world_state.build_collection_unlock_delta(res["unlocked_styles"], existing_collections=prior_cols_d)
                if res.get("unlocked_styles") else b""
            )
            c7_dec = (
                world_state.patch_lp_cid7_stats(mgr._get_lp_comp_bytes(7), mgr.player_stats, max_flasks=mgr.max_flask_charges)
                if res.get("stats_changed") else b""
            )
            cub_d, crd_d = mgr.cubits, mgr.credits
            mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
        comps_d = [pc.Component(83, world_state.build_store_currency_comp83_delta(cub_d, crd_d))]
        for cid_b, blob_b in b_dels:
            comps_d.append(pc.Component(cid_b, blob_b))
        if col_d_dec:
            comps_d.append(pc.Component(222, col_d_dec))
        if c7_dec:
            comps_d.append(pc.Component(7, c7_dec))
        writer.inject([
            (0x0C814638, pc.encode_component_delta(lp_eid, comps_d)),
            (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
            (0x06A9613B, build_on_queued_text_items_rpc(lp_eid, res["toasts"])),
        ], label="Deconstruct")
        _refresh_mp_stats()
        log(f"[{tag}] [Deconstruct] ♻ 分解物品 ×{res['count']} -> Flux+{res['flux']} Glim+{res['glim']} styles={len(res.get('unlocked_styles') or ())}")

    def handle_begin_crafting(lp_eid: int, rpc_obj, raw_body: bytes):
        strs = [v.decode("ascii", "replace") for t, v in rpc_obj.args if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray))]
        nums = [int(v) for t, v in rpc_obj.args if t == rpc_codec.TAG_INT64 and isinstance(v, int) and v > 0]
        hint = strs[0] if strs else ""
        if not hint:
            ms = re.findall(rb"(?:recipe|item|collections)/[A-Za-z0-9_/]+|recipe_[a-z0-9_]+", raw_body)
            if ms:
                hint = ms[0].decode("ascii", "ignore")
        qty = nums[0] if nums else 1
        _run_craft_recipe(lp_eid, hint, qty=qty, label="BeginCrafting")

    def _fishing_cancel_msgs(lp_eid: int, f_old: dict | None) -> list[tuple[int, bytes]]:
        if not f_old:
            return []
        out: list[tuple[int, bytes]] = [(0x06A9613B, build_cancel_fishing_rpc(lp_eid))]
        beid_old = int(f_old.get("bobber_eid") or 0)
        if beid_old:
            out.append(_despawn_msg_for_pos(beid_old, float(f_old.get("x", 0.0)), float(f_old.get("y", 0.0)), float(f_old.get("z", 0.0))))
        return out

    def classify_skill(asc: str) -> tuple[str, int, int, str] | None:
        return classify_ability_for_class(asc, mgr.active_class_id)

    unhandled_rpc_seen: set[str] = set()

    def _extract_class_id(rpc_obj, raw_body: bytes) -> int | None:
        ab = rpc_obj.arg_block
        for t, v in rpc_obj.args:
            if t == rpc_codec.TAG_INT64 and isinstance(v, int) and v in world_state.CLASS_PROFILES:
                return int(v)
            if isinstance(v, (bytes, bytearray)):
                s = v.decode("ascii", "ignore").lower()
                for cid, prof in world_state.CLASS_PROFILES.items():
                    if prof["key"] in s:
                        return cid
                if len(v) == 1 and v[0] in world_state.CLASS_PROFILES:
                    return int(v[0])
        if len(ab) >= 2 and ab[0] == 0:
            cid_cand = pc.zz_dec(ab[1])
            if cid_cand in world_state.CLASS_PROFILES:
                return cid_cand
        if len(ab) == 1 and ab[0] in world_state.CLASS_PROFILES:
            return int(ab[0])
        low_body = raw_body.decode("ascii", "ignore").lower()
        for cid, prof in world_state.CLASS_PROFILES.items():
            if prof["key"] in low_body:
                return cid
        return None

    def handle_c2s_rpc(rpc, body: bytes):
        nonlocal last_aoi_x, last_aoi_z, last_pos_log, last_featured_t
        now = time.time()
        lp_eid = player_state["lp_eid"]

        if rpc.name == "SetRotationLocal":
            for t_r, v_r in rpc.args:
                if (t_r == rpc_codec.TAG_QUAT or t_r == 18) and isinstance(v_r, tuple) and len(v_r) >= 4:
                    qx, qy, qz, qw = (float(v_r[0]), float(v_r[1]), float(v_r[2]), float(v_r[3]))
                    if all(math.isfinite(val) for val in (qx, qy, qz, qw)):
                        fx = 2.0 * (qx * qz + qw * qy)
                        fz = 1.0 - 2.0 * (qx * qx + qy * qy)
                        fn = math.hypot(fx, fz)
                        if fn > 1e-4:
                            with state_lock:
                                player_state["aim_dir"] = (fx / fn, 0.0, fz / fn)
                                player_state["yaw"] = math.atan2(fx, fz)
                                player_state["last_rot_t"] = now
                                _refresh_mp_pos(
                                    player_state["x"], player_state["y"], player_state["z"],
                                    player_state["yaw"],
                                )
                    break
            return

        if rpc.name == "MovementUpdate":
            pos = _extract_movement_pos(rpc)
            if pos is None:
                return
            mx, my, mz = pos
            q_aim = None
            for t_q, v_q in rpc.args:
                if (t_q == rpc_codec.TAG_QUAT or t_q == 18) and isinstance(v_q, tuple) and len(v_q) >= 4:
                    if all(math.isfinite(val) for val in v_q[:4]):
                        q_aim = (float(v_q[0]), float(v_q[1]), float(v_q[2]), float(v_q[3]))
                    break
            with state_lock:
                dx_mv = mx - player_state["x"]
                dz_mv = mz - player_state["z"]
                d_mv = math.hypot(dx_mv, dz_mv)
                if now < float(player_state.get("respawn_lock_until", 0.0)) and d_mv > 18.0:
                    return
                if q_aim is not None:
                    qx, qy, qz, qw = q_aim
                    fx = 2.0 * (qx * qz + qw * qy)
                    fz = 1.0 - 2.0 * (qx * qx + qy * qy)
                    fn = math.hypot(fx, fz)
                    if fn > 1e-4:
                        player_state["aim_dir"] = (fx / fn, 0.0, fz / fn)
                        player_state["yaw"] = math.atan2(fx, fz)
                        player_state["last_rot_t"] = now
                elif d_mv > 0.20 and float(player_state.get("last_rot_t", 0.0)) == 0.0:
                    player_state["aim_dir"] = (dx_mv / d_mv, 0.0, dz_mv / d_mv)
                    player_state["yaw"] = math.atan2(dx_mv, dz_mv)
                dy_mv = my - player_state["y"]
                dt_mv = max(0.03, min(0.25, now - float(player_state.get("last_mp_mv_t", now - 0.05))))
                player_state["last_mp_mv_t"] = now
                moved_3d = math.hypot(d_mv, dy_mv) > 0.02
                player_state["x"] = mx
                player_state["y"] = my
                player_state["z"] = mz
                _refresh_mp_pos(
                    mx, my, mz, float(player_state.get("yaw", 0.0)),
                    moving=moved_3d,
                    vx=(dx_mv / dt_mv) if moved_3d else 0.0,
                    vy=(dy_mv / dt_mv) if moved_3d else 0.0,
                    vz=(dz_mv / dt_mv) if moved_3d else 0.0,
                )
                env_death_msgs: list[tuple[int, bytes]] = []
                if not mgr.is_dead:
                    if my < 3.5:
                        mgr.hp = 0
                        mgr.is_dead = True
                        mgr.respawn_at = now + 2.5
                        mgr.death_pos = (mx, my, mz)
                        mgr.mounted = False
                        mgr.gliding = False
                        mgr.mount_slot = None
                        mgr.cancel_recall()
                        mgr._pending_grapples.clear()
                        f_old_env = mgr.cancel_fishing()
                        env_death_msgs.extend(_fishing_cancel_msgs(lp_eid, f_old_env))
                        env_death_msgs.extend([
                            (0x06A9613B, build_set_health_local_rpc(lp_eid, 0)),
                            (0x06A9613B, build_play_dying_effects_rpc(lp_eid, 0.0, 1.0, 0.0)),
                            (0x06A9613B, build_set_velocity_rpc(lp_eid, 0.0, 0.0, 0.0)),
                        ])
                        if world_state.comp40_is_intl():
                            env_death_msgs.append((0x06A9613B, build_on_player_death_rpc(lp_eid)))
                        log(f"[{tag}] [Player] ☠ 坠落虚空 @ ({mx:.1f},{my:.1f},{mz:.1f}) -> 2.5s 后自动重生")
                    elif (
                        biome_key in ("dragonfire", "cursedvale")
                        and (now - float(player_state.get("last_env_dmg_t", 0.0))) >= 1.0
                        and terrain_gen.local_sea_level() > 0
                        and my <= float(terrain_gen.local_sea_level()) + 0.15
                        and math.hypot(mx - terrain_gen.spawn_x, mz - terrain_gen.spawn_z) > 22.0
                    ):
                        sinfo_hz = terrain_gen.surface_info_at(int(math.floor(mx)), int(math.floor(mz)))
                        if not sinfo_hz.get("dry", True):
                            player_state["last_env_dmg_t"] = now
                            env_dmg = max(1200, int(mgr.max_hp * 0.14))
                            new_hp_e, died_e = mgr.apply_mob_attack(env_dmg)
                            env_death_msgs.extend([
                                (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp_e)),
                                (0x06A9613B, build_damage_received_rpc(lp_eid, lp_eid, crit=False)),
                            ])
                            if died_e:
                                mgr.is_dead = True
                                mgr.respawn_at = now + 3.0
                                mgr.death_pos = (mx, my, mz)
                                mgr.mounted = False
                                mgr.gliding = False
                                mgr.mount_slot = None
                                mgr.cancel_recall()
                                mgr._pending_grapples.clear()
                                f_old_env = mgr.cancel_fishing()
                                env_death_msgs.extend(_fishing_cancel_msgs(lp_eid, f_old_env))
                                env_death_msgs.extend([
                                    (0x06A9613B, build_play_dying_effects_rpc(lp_eid, 0.0, 1.0, 0.0)),
                                    (0x06A9613B, build_set_velocity_rpc(lp_eid, 0.0, 0.0, 0.0)),
                                ])
                                if world_state.comp40_is_intl():
                                    env_death_msgs.append((0x06A9613B, build_on_player_death_rpc(lp_eid)))
                                log(f"[{tag}] [Player] ☠ 岩浆/酸液灼烧致死 -> 3.0s 后自动重生")
                ganda_voxels: list[tuple[int, int, int, int, int, int]] = []
                if mgr.mounted and (not mgr.gliding) and (mgr.mount_slot != 13) and (not mgr.is_dead) and world_state.is_sky_bridge_mount(mgr.mount_prefab):
                    bx = int(math.floor(mx))
                    by = int(math.floor(my)) - 1
                    bz = int(math.floor(mz))
                    if 4 <= by <= 248:
                        pad_cands = [(bx, by, bz)]
                        exp_at = now + 5.0
                        gk = (bx, by, bz)
                        if gk in mgr._mount_temp_blocks:
                            mgr._mount_temp_blocks[gk] = exp_at
                        elif world_terrain.is_world_voxel_air(server_port, bx, by, bz, terrain_gen):
                            mgr._mount_temp_blocks[gk] = exp_at
                            ganda_voxels.append((bx, by, bz, world_terrain.MAT_COLOR, 0x30FFD700, 0))
                        while len(mgr._mount_temp_blocks) > 80:
                            old_k = min(mgr._mount_temp_blocks, key=lambda k: mgr._mount_temp_blocks[k])
                            mgr._mount_temp_blocks.pop(old_k, None)
                            ganda_voxels.append((old_k[0], old_k[1], old_k[2], 0, 0, 15))
            if env_death_msgs:
                writer.inject(env_death_msgs, label="EnvHazard")
            if ganda_voxels:
                world_terrain.apply_world_voxels(server_port, peer_ip, ganda_voxels)
            world_terrain.publish_player_position(server_port, peer_ip, mx, my, mz)
            refill_trig_eid = 0
            with state_lock:
                if (
                    not mgr.is_dead
                    and (now - float(player_state.get("last_refill_t", 0.0))) >= 2.5
                    and (
                        mgr.hp < mgr.max_hp
                        or mgr.flask_charges < mgr.max_flask_charges
                        or mgr.energy < mgr.max_energy
                    )
                ):
                    for ent_rf in mgr.active_entities.values():
                        if "refiller_healthflask" in str(ent_rf.label or "").lower():
                            if (
                                math.hypot(ent_rf.x - mx, ent_rf.z - mz) <= 3.8
                                and abs(ent_rf.y - my) <= 3.5
                            ):
                                player_state["last_refill_t"] = now
                                refill_trig_eid = int(ent_rf.eid)
                                break
            if refill_trig_eid:
                emit_refill_station_full_heal(lp_eid, target_eid=refill_trig_eid, reason="靠近生命药瓶补给站自动补满")
            if now - last_pos_log >= 2.0:
                last_pos_log = now
                log(f"[{tag}] [Move] 坐标=({mx:.1f}, {my:.1f}, {mz:.1f})")

            if not is_hub_live and math.hypot(mx - terrain_gen.spawn_x, mz - terrain_gen.spawn_z) >= 12.0:
                emit_quest_reward("explore", lp_eid)

            # 自动拾取靠近玩家 3.5m 内的普通战利品（地面装备掉落与地牢宝箱保留供玩家按 E / 敲击拾取）
            nearby_loots: list[int] = []
            with state_lock:
                for lid_k, ld in list(mgr.loot_drops.items()):
                    if ld.get("is_chest") or ld.get("is_equipment"):
                        continue
                    if "x" in ld and "z" in ld and math.hypot(ld["x"] - mx, ld["z"] - mz) <= 3.5:
                        nearby_loots.append(lid_k)
            for lid_k in nearby_loots:
                collect_loot_drop(lid_k, lp_eid)

            if not is_hub_live and math.hypot(mx - last_aoi_x, mz - last_aoi_z) >= 8.0:
                last_aoi_x, last_aoi_z = mx, mz
                with state_lock:
                    ent_pos_snap = {eid_k: (ent_v.x, ent_v.y, ent_v.z) for eid_k, ent_v in mgr.active_entities.items()}
                    spawns, despawns = mgr.update_aoi_entities(
                        mx, mz, terrain_gen,
                        spawn_x=terrain_gen.spawn_x,
                        spawn_z=terrain_gen.spawn_z,
                        r_spawn=aoi_r_spawn, r_despawn=aoi_r_despawn,
                        safe_radius=aoi_safe_radius, min_ground_y=aoi_min_y, biome_key=biome_key,
                        excluded_chunks=hub_excluded_chunks,
                    )
                    cpg_delta = mgr.update_cpg_for_pos(mx, mz, chunk_radius=13)
                if cpg_delta:
                    writer.inject([(0x087837A2, cpg_delta)], label="ChunkPresenceDelta")
                if despawns:
                    writer.inject(
                        [_despawn_msg_for_pos(e, *ent_pos_snap.get(e, (mx, my, mz))) for e in despawns],
                        label=f"AOI-Despawn({len(despawns)})",
                    )
                if spawns:
                    for i in range(0, len(spawns), 5):
                        writer.inject(
                            [(0x0C31A170, b) for _, b in spawns[i:i + 5]],
                            label=f"AOI-Spawn({len(spawns)})",
                        )
                    log(f"[{tag}] [AOI] 动态刷怪 +{len(spawns)} / 卸载 -{len(despawns)} @ ({mx:.0f},{mz:.0f})")
            return

        if rpc.name == "BeginOrQueueInteraction":
            prefab_str = ""
            for t, v in rpc.args:
                if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray)):
                    prefab_str = v.decode("ascii", "replace")
                    break
            target = rpc_codec.extract_target_id(rpc) or 0
            if ("collections/flask" in prefab_str or "use_flask" in prefab_str) and "effect_" not in prefab_str:
                handle_flask_heal(lp_eid)
                return
            if "collections/fishing/" in prefab_str or "item/fishing/pole" in prefab_str:
                handle_fishing_action(lp_eid, prefab_str)
                return
            if "collections/boat/" in prefab_str:
                toggle_special_mount(lp_eid, 14, "boat", prefab_str or "collections/boat/clipper_starter", "船只")
                return
            if "collections/magrider/" in prefab_str:
                toggle_special_mount(lp_eid, 22, "magrider", prefab_str or "collections/magrider/starter", "磁悬浮车")
                return
            if any(k in prefab_str.lower() for k in ("item/lootbox/", "chaoschest", "lunchbox", "dailychest", "delve_cache")):
                handle_open_lootbox(lp_eid, prefab_str)
                return
            if "collections/mount/" in prefab_str:
                with state_lock:
                    if mgr.is_dead:
                        return
                    mgr.cancel_recall()
                    if mgr.mounted and (not mgr.gliding) and (mgr.mount_slot != 13):
                        mgr.mounted = False
                        mgr.gliding = False
                        mgr.mount_slot = None
                        writer.inject([
                            (0x0C814638, pc.encode_component_delta(
                                lp_eid, [pc.Component(81, world_state.build_comp81_mounted(False))]
                            )),
                        ], label="MountToggleOff")
                        log(f"[{tag}] [Character] 取消骑乘 -> {mgr.mount_prefab}")
                        return
                    f_old_mnt = mgr.cancel_fishing()
                    cur_cls = str(player_state.get("active_class_id", mgr.active_class_id))
                    equipped_mount = (
                        mgr.equipped_collections.get(cur_cls, {}).get("mount")
                        or mgr.equipped_collections.get("global", {}).get("mount")
                        or mgr.mount_prefab
                        or prefab_str
                    )
                    mgr.mount_prefab = equipped_mount
                    mgr.mounted = True
                    mgr.gliding = False
                    mgr.mount_slot = 12
                    m_prefab = mgr.mount_prefab
                writer.inject([
                    (0x0C814638, pc.encode_component_delta(
                        lp_eid,
                        [
                            pc.Component(81, world_state.build_comp81_mounted(True)),
                            pc.Component(137, world_state.build_comp137_mount(m_prefab, active=True)),
                        ],
                    )),
                    (0x06A9613B, build_cooldown_complete_rpc(lp_eid, m_prefab)),
                    (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
                ] + _fishing_cancel_msgs(lp_eid, f_old_mnt), label="MountSummon")
                log(f"[{tag}] [Character] 召唤坐骑 -> {m_prefab}")
                return
            if "collections/wings/" in prefab_str:
                with state_lock:
                    if mgr.is_dead:
                        return
                    mgr.cancel_recall()
                    f_old_wg = mgr.cancel_fishing()
                    cur_cls = str(player_state.get("active_class_id", mgr.active_class_id))
                    cur_eq_w = mgr.equipped_collections.get(cur_cls, {})
                    cur_g_w = mgr.equipped_collections.get("global", {})
                    w_pf = (
                        cur_eq_w.get("wings")
                        or cur_g_w.get("wings")
                        or mgr.wings_prefab
                        or prefab_str
                        or "collections/wings/energy"
                    )
                    mgr.wings_prefab = w_pf
                    mgr.mounted = True
                    mgr.mount_slot = 13
                    mgr.gliding = True
                    mgr.fuel = mgr.max_fuel
                    w_fuel, w_max = mgr.fuel, mgr.max_fuel
                writer.inject([
                    (0x0C814638, pc.encode_component_delta(
                        lp_eid,
                        [
                            pc.Component(81, world_state.build_comp81_mounted(True, slot=13)),
                            pc.Component(137, world_state.build_comp137_mount(w_pf, active=True)),
                        ],
                    )),
                    (0x06A9613B, build_cooldown_complete_rpc(lp_eid, w_pf)),
                ] + _fishing_cancel_msgs(lp_eid, f_old_wg), label="WingsActivate")
                log(f"[{tag}] [Wings] 展开滑翔翼 -> {w_pf} fuel={w_fuel}/{w_max}")
                return
            if "ability_dodge" in prefab_str:
                with state_lock:
                    en = mgr.consume_energy(18)
                msgs = [(0x06A9613B, build_cooldown_complete_rpc(lp_eid, "ability_dodge"))]
                if en is not None:
                    msgs.insert(0, (0x06A9613B, build_set_energy_local_rpc(lp_eid, en)))
                writer.inject(msgs, label="Dodge")
                return
            if "ability_homeworld" in prefab_str:
                start_homeworld_recall(now)
                return
            if "item/bomb" in prefab_str.lower():
                prev_cast = None
                with state_lock:
                    if pending_cast["active"]:
                        prev_cast = dict(pending_cast)
                    pending_cast.update({
                        "active": True,
                        "t": now,
                        "timeout": 0.14,
                        "sname": "炸弹",
                        "bdmg": 3200,
                        "ecost": 0,
                        "skind": "bomb",
                        "prefab": prefab_str,
                        "is_bomb": True,
                    })
                inter_state["is_ability"] = True
                if prev_cast is not None:
                    if prev_cast.get("is_bomb"):
                        launch_bomb_projectile(lp_eid)
                    else:
                        execute_player_attack(
                            prev_cast["sname"], prev_cast["bdmg"], lp_eid,
                            energy_cost=prev_cast["ecost"], skill_kind=prev_cast["skind"],
                            prefab_hint=prev_cast.get("prefab", ""),
                        )
                return
            sk = classify_skill(prefab_str)
            if sk is None and not prefab_str and target == 0:
                with state_lock:
                    if mgr.mounted and mgr.mount_slot != 13 and world_state.is_dragon_mount(mgr.mount_prefab):
                        sk = ("神龙火球", 7600, 15, "dragon")
                        prefab_str = str(world_state.get_dragon_cannon_spec(mgr.mount_prefab).get("ability") or "abilities/dragon/friend_cannon")
            if sk is not None:
                inter_state["is_ability"] = True
                sname, bdmg, ecost, skind = sk
                with state_lock:
                    lsc = player_state["last_skill_cast"]
                    if lsc["kind"] == skind and (now - float(lsc["t"])) < 0.08:
                        return
                uses_aim = world_state.ability_uses_client_aim_rpc(prefab_str)
                if uses_aim:
                    bf_comps = world_state.extract_binfab_entity_comps(prefab_str)
                    is_hold_or_windup = (162 in bf_comps) or (318 in bf_comps) or (skind != "basic")
                    prev_cast = None
                    with state_lock:
                        if pending_cast["active"]:
                            prev_cast = dict(pending_cast)
                        pending_cast.update({
                            "active": True,
                            "t": now,
                            "timeout": 0.32 if is_hold_or_windup else 0.10,
                            "sname": sname,
                            "bdmg": bdmg,
                            "ecost": ecost,
                            "skind": skind,
                            "prefab": prefab_str,
                            "is_bomb": False,
                        })
                        player_state["last_flushed_aim_cast"] = {"t": 0.0, "skind": "", "prefab": ""}
                    if prev_cast is not None:
                        if prev_cast.get("is_bomb"):
                            launch_bomb_projectile(lp_eid)
                        else:
                            execute_player_attack(
                                prev_cast["sname"], prev_cast["bdmg"], lp_eid,
                                energy_cost=prev_cast["ecost"], skill_kind=prev_cast["skind"],
                                prefab_hint=prev_cast.get("prefab", ""),
                            )
                    return
                with state_lock:
                    player_state["last_skill_cast"] = {"kind": skind, "t": now}
                execute_player_attack(sname, bdmg, lp_eid, energy_cost=ecost, skill_kind=skind, prefab_hint=prefab_str)
                return
            # Resolve target or fall back to nearest interactable entity when client sends target=0
            with state_lock:
                t_ent = mgr.active_entities.get(int(target)) if target else None
                if t_ent is None and target == 0 and not prefab_str:
                    px_i, pz_i = player_state["x"], player_state["z"]
                    best_d_i = 6.5
                    for ent_i in mgr.active_entities.values():
                        if ent_i.kind in ("outpost", "hub", "portal", "dungeon_exit_portal", "loot", "chest", "cornerstone", "cornerstone_fixture"):
                            d_i = math.hypot(ent_i.x - px_i, ent_i.z - pz_i)
                            if "refiller_healthflask" in str(ent_i.label or "").lower() and d_i <= 6.5:
                                t_ent = ent_i
                                target = int(ent_i.eid)
                                break
                            if d_i <= best_d_i:
                                best_d_i = d_i
                                t_ent = ent_i
                                target = int(ent_i.eid)
                is_live_mob = bool(t_ent and t_ent.kind == "mob" and t_ent.alive)
            if is_live_mob:
                inter_state["is_ability"] = True
                execute_player_attack("目标打击", 2300, lp_eid, prefer_eid=int(target), skill_kind="basic")
                return
            if t_ent and t_ent.kind in ("loot", "chest"):
                inter_state["is_ability"] = False
                inter_state["target"] = 0
                collect_loot_drop(int(target), lp_eid)
                writer.inject_rpc(build_game_rpc(lp_eid, "EndInteraction", b""), label="EndInteraction:Loot")
                return
            p_hint = ((t_ent.label if t_ent else "") + " " + prefab_str).lower()
            if (t_ent and t_ent.kind == "dungeon_exit_portal") or ("lair_portal" in p_hint):
                with state_lock:
                    cur_px_e, cur_py_e, cur_pz_e = player_state["x"], player_state["y"], player_state["z"]
                    td_exit = (t_ent.template_dict or {}) if t_ent else {}
                    dest_pos = td_exit.get("dest_pos")
                if not (isinstance(dest_pos, (tuple, list)) and len(dest_pos) >= 3):
                    # Safe surface outside current dungeon or toward spawn
                    ang_ex = math.atan2(float(terrain_gen.spawn_z) - cur_pz_e, float(terrain_gen.spawn_x) - cur_px_e)
                    ex_x, ex_z = cur_px_e + math.cos(ang_ex) * 28.0, cur_pz_e + math.sin(ang_ex) * 28.0
                    fy_ex, _, _ = terrain_gen.height_at(int(math.floor(ex_x)), int(math.floor(ex_z)))
                    dest_pos = (ex_x, float(fy_ex) + 1.5, ex_z)
                dx_e, dy_e, dz_e = float(dest_pos[0]), float(dest_pos[1]), float(dest_pos[2])
                extra_ex = (
                    [
                        (0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(target))),
                        (0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")),
                    ]
                    if target else []
                )
                inter_state["target"] = 0
                inter_state["is_ability"] = False
                teleport_player_clean(
                    lp_eid, dx_e, dy_e, dz_e,
                    toast_msg="[快捷传送] 已退出地牢回到地表!",
                    extra_msgs=extra_ex,
                    label="DungeonExitPortal",
                )
                log(f"[{tag}] [DungeonExit] ★ 穿过退出传送门 (0x{int(target):x}) -> ({dx_e:.1f}, {dy_e:.1f}, {dz_e:.1f})")
                return
            if "refiller_healthflask" in p_hint:
                emit_refill_station_full_heal(lp_eid, target_eid=target)
                return
            if "armorforge" in p_hint or "forge_" in p_hint:
                inter_state["target"] = 0
                inter_state["is_ability"] = False
                _run_forge_upgrade(lp_eid, "", label="ForgeBenchUpgrade", target_eid=int(target))
                return
            cs_cand = t_ent if (t_ent and t_ent.kind == "cornerstone") else None
            if cs_cand is None and ((t_ent is None and target == 0 and not prefab_str) or "cornerstone" in prefab_str.lower()):
                with state_lock:
                    cur_x_cs, cur_z_cs = player_state["x"], player_state["z"]
                    best_d_cs = 8.5
                    for ent_c in mgr.active_entities.values():
                        if ent_c.kind == "cornerstone":
                            d_c = math.hypot(ent_c.x - cur_x_cs, ent_c.z - cur_z_cs)
                            if d_c <= best_d_cs:
                                best_d_cs = d_c
                                cs_cand = ent_c
            if cs_cand is not None:
                cs_ch_x = int(round(cs_cand.home_x)) - 8
                cs_ch_z = int(round(cs_cand.home_z)) - 8
                with state_lock:
                    last_cs = player_state.setdefault("last_cs_claim", {"eid": 0, "t": 0.0})
                    cur_cs = mgr.claimed_cornerstone
                    already_mine = bool(
                        cur_cs
                        and int(cur_cs.get("chunk_x", -999999)) == cs_ch_x
                        and int(cur_cs.get("chunk_z", -999999)) == cs_ch_z
                    )
                    if already_mine or (last_cs["eid"] == cs_cand.eid and (now - float(last_cs["t"])) < 1.5):
                        should_ack = (now - float(last_cs["t"])) >= 2.0
                        if should_ack:
                            last_cs["eid"] = int(cs_cand.eid)
                            last_cs["t"] = now
                        res_cs = None
                    else:
                        last_cs["eid"] = int(cs_cand.eid)
                        last_cs["t"] = now
                        should_ack = False
                        res_cs = mgr.claim_cornerstone(cs_cand, lp_eid)
                        cur_x_s, cur_y_s, cur_z_s = player_state["x"], player_state["y"], player_state["z"]
                        mgr.save_player_pos(cur_x_s, cur_y_s, cur_z_s)
                inter_state["target"] = 0
                inter_state["is_ability"] = False
                if res_cs is None:
                    if should_ack:
                        writer.inject([
                            (0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(cs_cand.eid))),
                            (0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")),
                        ], label="CornerstoneAck")
                    return
                cs_msgs: list[tuple[int, bytes]] = [
                    (0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(cs_cand.eid))),
                ]
                cs_msgs.extend([
                    _despawn_msg_for_pos(feid, fx, fy, fz)
                    for feid, fx, fy, fz in res_cs["old_fixtures"]
                ])
                for db in res_cs["claim_deltas"]:
                    cs_msgs.append((0x0C814638, db))
                cs_msgs.extend([
                    (0x06A9613B, build_cornerstone_claim_effect_rpc(cs_cand.eid)),
                    (0x06A9613B, build_set_lighting_enabled_rpc(cs_cand.eid, True)),
                    (0x06A9613B, build_set_lighting_enabled_rpc(cs_cand.eid, False)),
                ])
                for _, fmsg in res_cs["fixture_spawns"]:
                    cs_msgs.append((0x0C31A170, fmsg))
                cs_msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                cs_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")))
                writer.inject(cs_msgs, label="CornerstoneClaim")
                vox_batch = res_cs["clear_voxels"] + res_cs["place_voxels"]
                if vox_batch:
                    world_terrain.apply_world_voxels(server_port, peer_ip, vox_batch)
                log(
                    f"[{tag}] [Cornerstone] ★ 占领地基 0x{cs_cand.eid:x} @ chunk=({res_cs['chunk_x']}, {res_cs['cs_y']}, {res_cs['chunk_z']}) "
                    f"构建体素 {len(res_cs['place_voxels'])} 块 + 室内设施 {len(res_cs['fixture_spawns'])} 件"
                )
                return
            if "friendstone" in p_hint:
                rally_dest: tuple[float, float, float] | None = None
                rally_desc = ""
                with state_lock:
                    mgr.hp = mgr.max_hp
                    mgr.energy = mgr.max_energy
                    hp_f, en_f = mgr.hp, mgr.energy
                    cur_rx, cur_ry, cur_rz = player_state["x"], player_state["y"], player_state["z"]
                    sea_r = terrain_gen.local_sea_level() if hasattr(terrain_gen, "local_sea_level") else 89
                    rally_dest, rally_desc = _find_rally_dungeon_dest(cur_rx, cur_rz)
                    if rally_dest is None and not is_hub_live:
                        # Fallback to nearest active combat mob or AI companion outside outpost
                        near_ents = [
                            (math.hypot(e.x - cur_rx, e.z - cur_rz), e)
                            for e in mgr.active_entities.values()
                            if e.kind in ("mob", "ai_player") and getattr(e, "alive", True)
                            and math.hypot(e.x - cur_rx, e.z - cur_rz) >= 15.0
                        ]
                        near_ents.sort(key=lambda x: x[0])
                        if near_ents:
                            te_r = near_ents[0][1]
                            ang_m = math.atan2(cur_rz - te_r.z, cur_rx - te_r.x)
                            lx_m = te_r.x + math.cos(ang_m) * 5.0
                            lz_m = te_r.z + math.sin(ang_m) * 5.0
                            spot_m = (
                                terrain_gen.find_walkable_spot(
                                    lx_m, lz_m, max_radius=8, min_y=max(4, sea_r + 1), avoid_obstacles=True
                                )
                                if hasattr(terrain_gen, "find_walkable_spot")
                                else None
                            )
                            if spot_m is not None:
                                rally_dest = (float(spot_m[0]), float(spot_m[1]) + 1.0, float(spot_m[2]))
                            else:
                                rally_dest = (lx_m, float(te_r.y) + 0.5, lz_m)
                            rally_desc = f"战斗点 {te_r.label}"
                inter_state["target"] = 0
                inter_state["is_ability"] = False
                fs_msgs: list[tuple[int, bytes]] = []
                if target:
                    fs_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(target))))
                fs_msgs.extend([
                    (0x06A9613B, build_set_health_local_rpc(lp_eid, hp_f)),
                    (0x06A9613B, build_set_energy_local_rpc(lp_eid, en_f)),
                    (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
                    (0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")),
                ])
                if rally_dest is not None:
                    tx_r, ty_r, tz_r = rally_dest
                    teleport_player_clean(
                        lp_eid, tx_r, ty_r, tz_r,
                        toast_msg=f"[集结传送] {rally_desc}",
                        extra_msgs=fs_msgs,
                        label="RallyBladeTeleport",
                    )
                    log(f"[{tag}] [RallyBlade] ★ 集结之刃传送 -> {rally_desc} ({tx_r:.1f}, {ty_r:.1f}, {tz_r:.1f})")
                else:
                    writer.inject(fs_msgs, label="Friendstone")
                    log(f"[{tag}] [Interact] ★ 集结之刃/好友之石回复完成 (当前附近无未清理目标): HP={hp_f} EN={en_f}")
                return
            if world_switch_cb is not None:
                if "atlas_station" not in p_hint and "atlas" not in p_hint and "activenpc" not in p_hint:
                    t_td = (getattr(t_ent, "template_dict", None) or {}) if t_ent else {}
                    ent_port = (
                        int(t_td["dest_port"])
                        if (t_ent and t_ent.kind == "portal" and t_td.get("dest_port"))
                        else None
                    )
                    portal_port = ent_port or _resolve_portal_target_port(p_hint)
                    if portal_port is not None:
                        with state_lock:
                            if (now - float(player_state.get("last_portal_switch_t", 0.0))) < 2.5:
                                return
                            player_state["last_portal_switch_t"] = now
                        inter_state["target"] = 0
                        inter_state["is_ability"] = False
                        p_sfx_msgs: list[tuple[int, bytes]] = []
                        if target:
                            p_sfx_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "BeginInteraction", rpc_codec.arg_u64(target))))
                        p_sfx_msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                        p_sfx_msgs.append((0x06A9613B, build_game_rpc(lp_eid, "EndInteraction", b"")))
                        writer.inject(p_sfx_msgs, label="PortalEnterFX")
                        log(f"[{tag}] [Teleport] ★ 交互传送门 ({p_hint.strip()}) -> 切换世界 (:{portal_port})")
                        world_switch_cb(portal_port)
                        return
            if not target:
                return
            if inter_state["target"] == target and now - inter_state["t"] < 0.25:
                return
            inter_state["target"] = target
            inter_state["t"] = now
            inter_state["is_ability"] = False
            arg = rpc_codec.arg_u64(target)
            writer.inject_rpc(build_game_rpc(lp_eid, "BeginInteraction", arg), label="BeginInteraction")
            t_lbl = t_ent.label if t_ent else ""
            log(f"[{tag}] [RPC] BeginInteraction -> target=0x{target:x}" + (f" ({t_lbl})" if t_lbl else ""))
            return

        if rpc.name in ("EndOrQueueInteraction", "EndInteraction"):
            was_obj_inter = (not inter_state["is_ability"]) and bool(inter_state["target"])
            inter_state["is_ability"] = False
            inter_state["target"] = 0
            completed_on_end = False
            cancelled_on_end = False
            with state_lock:
                if b"collections/mount/" in body:
                    mgr.mounted = False
                    mgr.gliding = False
                    mgr.mount_slot = None
                if mgr.recall_active:
                    ox_r, oy_r, oz_r = mgr.recall_origin
                    moved_r = (
                        math.hypot(player_state["x"] - ox_r, player_state["z"] - oz_r) > 2.8
                        or abs(player_state["y"] - oy_r) > 3.5
                    )
                    mgr.cancel_recall()
                    if moved_r:
                        cancelled_on_end = True
                    else:
                        completed_on_end = True
            if completed_on_end:
                execute_homeworld_recall(lp_eid)
            else:
                if cancelled_on_end:
                    log(f"[{tag}] [Recall] ✗ 移动打断，已取消回城引导")
                if was_obj_inter or rpc.name == "EndInteraction":
                    writer.inject_rpc(build_game_rpc(lp_eid, "EndInteraction", b""), label="EndInteraction")
            return

        if rpc.name == "NotifyFinished":
            was_obj_nf = (not inter_state["is_ability"]) and bool(inter_state["target"])
            inter_state["is_ability"] = False
            inter_state["target"] = 0
            if was_obj_nf:
                writer.inject_rpc(build_game_rpc(lp_eid, "EndInteraction", b""), label="EndInteraction:NotifyFinished")
            return

        if rpc.name == "UseItemInSlot":
            slot_id = None
            for t_u, v_u in rpc.args:
                if t_u == rpc_codec.TAG_INT64 and isinstance(v_u, int):
                    slot_id = int(v_u)
                    break
            if slot_id is None and len(rpc.arg_block) >= 2 and rpc.arg_block[0] in (0x00, 0x02):
                try:
                    raw_u, _ = pc.uleb_dec(rpc.arg_block, 1)
                    slot_id = pc.zz_dec(raw_u) if rpc.arg_block[0] == 0x00 else int(raw_u)
                except Exception:
                    slot_id = None
            flask_abs_slot = None
            homeworld_raw_slot = None
            homeworld_abs_slot = None
            fishing_abs_slot = None
            boat_abs_slot = None
            magrider_abs_slot = None
            dodge_abs_slot = None
            delete_block_abs_slot = None
            lmb_abs_slot = None
            rmb_abs_slot = None
            k1_abs_slot = None
            k2_abs_slot = None
            dragon_abs_slot = None
            if slot_id is not None:
                with state_lock:
                    cur_cls_fl = mgr.active_class_id
                    cur_eq_sp = copy.deepcopy(mgr.equipped_collections)
                    cur_mp_sp = mgr.mount_prefab
                    cur_wp_sp = mgr.wings_prefab
                _, sm_f = world_state.build_comp202_and_slot_map(
                    cur_cls_fl, spawn=False, equipped_collections=cur_eq_sp, mount_prefab=cur_mp_sp, wings_prefab=cur_wp_sp,
                )
                if "ability_homeworld" in sm_f:
                    homeworld_raw_slot = int(sm_f["ability_homeworld"])
                    homeworld_abs_slot = 400 + homeworld_raw_slot
                if slot_id >= 400:
                    if "_cat_flask" in sm_f:
                        flask_abs_slot = 400 + int(sm_f["_cat_flask"])
                    if "_cat_fishing" in sm_f:
                        fishing_abs_slot = 400 + int(sm_f["_cat_fishing"])
                    if "_cat_boat" in sm_f:
                        boat_abs_slot = 400 + int(sm_f["_cat_boat"])
                    if "_cat_magrider" in sm_f:
                        magrider_abs_slot = 400 + int(sm_f["_cat_magrider"])
                    if "ability_dodge" in sm_f:
                        dodge_abs_slot = 400 + int(sm_f["ability_dodge"])
                    if "ability_delete_block" in sm_f:
                        delete_block_abs_slot = 400 + int(sm_f["ability_delete_block"])
                    if "_cat_lmb" in sm_f:
                        lmb_abs_slot = 400 + int(sm_f["_cat_lmb"])
                    if "_cat_rmb" in sm_f:
                        rmb_abs_slot = 400 + int(sm_f["_cat_rmb"])
                    if "_cat_k1" in sm_f:
                        k1_abs_slot = 400 + int(sm_f["_cat_k1"])
                    if "_cat_k2" in sm_f:
                        k2_abs_slot = 400 + int(sm_f["_cat_k2"])
                    if "_cat_dragon_cannon" in sm_f:
                        dragon_abs_slot = 400 + int(sm_f["_cat_dragon_cannon"])
            if (
                rpc.arg_block == b"\x02\x07"
                or slot_id is None
                or slot_id == 7
                or slot_id < 0
                or (flask_abs_slot is not None and slot_id == flask_abs_slot)
            ):
                if (
                    rpc.arg_block == b"\x02\x07"
                    or len(rpc.arg_block) <= 2
                    or slot_id == 7
                    or (slot_id is not None and slot_id < 0)
                    or (flask_abs_slot is not None and slot_id == flask_abs_slot)
                ):
                    handle_flask_heal(lp_eid)
                else:
                    log(f"[{tag}] [Inventory] UseItemInSlot len={len(rpc.arg_block)} data={rpc.arg_block.hex()}")
            elif (
                slot_id == 16
                or (homeworld_abs_slot is not None and slot_id == homeworld_abs_slot)
                or (homeworld_raw_slot is not None and homeworld_raw_slot >= 12 and slot_id == homeworld_raw_slot)
            ):
                execute_homeworld_recall(lp_eid)
            elif slot_id == 20 or (dodge_abs_slot is not None and slot_id == dodge_abs_slot):
                with state_lock:
                    en = mgr.consume_energy(18)
                msgs = [(0x06A9613B, build_cooldown_complete_rpc(lp_eid, "ability_dodge"))]
                if en is not None:
                    msgs.insert(0, (0x06A9613B, build_set_energy_local_rpc(lp_eid, en)))
                writer.inject(msgs, label="Dodge")
            elif slot_id == 27 or (fishing_abs_slot is not None and slot_id == fishing_abs_slot):
                handle_fishing_action(lp_eid)
            elif slot_id == 14 or (boat_abs_slot is not None and slot_id == boat_abs_slot):
                toggle_special_mount(lp_eid, 14, "boat", "collections/boat/clipper_starter", "船只")
            elif slot_id == 22 or (magrider_abs_slot is not None and slot_id == magrider_abs_slot):
                toggle_special_mount(lp_eid, 22, "magrider", "collections/magrider/starter", "磁悬浮车")
            elif slot_id == 10 or (delete_block_abs_slot is not None and slot_id == delete_block_abs_slot):
                return
            elif (
                slot_id in (1, 2, 3, 17, 18, 19, 400)
                or (lmb_abs_slot is not None and slot_id == lmb_abs_slot)
                or (rmb_abs_slot is not None and slot_id == rmb_abs_slot)
                or (k1_abs_slot is not None and slot_id == k1_abs_slot)
                or (k2_abs_slot is not None and slot_id == k2_abs_slot)
                or (dragon_abs_slot is not None and slot_id == dragon_abs_slot)
            ):
                slot_key_map = {1: "rmb", 2: "k1", 3: "k2", 17: "lmb", 18: "a18", 19: "a19", 400: "lmb"}
                if lmb_abs_slot is not None:
                    slot_key_map[lmb_abs_slot] = "lmb"
                if rmb_abs_slot is not None:
                    slot_key_map[rmb_abs_slot] = "rmb"
                if k1_abs_slot is not None:
                    slot_key_map[k1_abs_slot] = "k1"
                if k2_abs_slot is not None:
                    slot_key_map[k2_abs_slot] = "k2"
                if dragon_abs_slot is not None:
                    slot_key_map[dragon_abs_slot] = "dragon"
                skey = slot_key_map.get(slot_id, "lmb")
                with state_lock:
                    is_drg_lmb = (
                        skey in ("lmb", "dragon")
                        and mgr.mounted
                        and mgr.mount_slot != 13
                        and world_state.is_dragon_mount(mgr.mount_prefab)
                    )
                    cur_mpf = mgr.mount_prefab
                    cur_cid_u = mgr.active_class_id
                if is_drg_lmb:
                    ab_pf = str(world_state.get_dragon_cannon_spec(cur_mpf).get("ability") or "abilities/dragon/friend_cannon")
                    sk = ("神龙火球", 7600, 15, "dragon")
                else:
                    ab_pf = world_state.get_class_hotbar_bindings(cur_cid_u).get(skey, "")
                    sk = classify_skill(ab_pf) if ab_pf else None
                if sk is not None:
                    sname, bdmg, ecost, skind = sk
                    with state_lock:
                        lsc = player_state["last_skill_cast"]
                        if (now - float(lsc["t"])) < 0.08 and lsc["kind"] == skind:
                            return
                        player_state["last_skill_cast"] = {"kind": skind, "t": now}
                    execute_player_attack(sname, bdmg, lp_eid, energy_cost=ecost, skill_kind=skind, prefab_hint=ab_pf)
            else:
                with state_lock:
                    bag_pf = mgr.get_bag_item_by_slot(203, slot_id) or mgr.get_bag_item_by_slot(203, slot_id - 200)
                if bag_pf and "item/lootbox/" in bag_pf.lower():
                    handle_open_lootbox(lp_eid, bag_pf)
                elif bag_pf and bag_pf.lower().startswith("item/recipe/"):
                    with state_lock:
                        cur_q_r = int(mgr.inventory_items.get(bag_pf, 0))
                        if cur_q_r > 1:
                            mgr.inventory_items[bag_pf] = cur_q_r - 1
                        else:
                            mgr.inventory_items.pop(bag_pf, None)
                        if bag_pf not in mgr.learned_recipes:
                            mgr.learned_recipes.append(bag_pf)
                        c_cub_r, c_crd_r = mgr.cubits, mgr.credits
                        bag_d_r = mgr.build_session_bag_deltas()
                        mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                    rec_msgs = _build_lp_bag_toast_msgs(
                        lp_eid, c_cub_r, c_crd_r, bag_d_r, [(world_state.get_item_loc_name(bag_pf), 1)]
                    )
                    writer.inject(rec_msgs, label="LearnRecipe")
                    log(f"[{tag}] [Recipe] 📜 学习配方卷轴 -> {bag_pf}")
                elif bag_pf and "item/bomb" in bag_pf.lower():
                    launch_bomb_projectile(lp_eid)
                elif bag_pf and ("collections/fishing/" in bag_pf.lower() or "item/fishing/pole" in bag_pf.lower()):
                    handle_fishing_action(lp_eid, bag_pf)
                elif bag_pf and "item/consumable/" in bag_pf.lower():
                    emit_grant_xp(350, lp_eid)
                    writer.inject([(0x06A9613B, build_play_claim_effect_rpc(lp_eid))], label="ConsumeItem")
                    log(f"[{tag}] [Inventory] ★ 使用消耗品 -> {bag_pf}")
                else:
                    log(f"[{tag}] [Inventory] UseItemInSlot slot={slot_id} pf={bag_pf} len={len(rpc.arg_block)} data={rpc.arg_block.hex()}")
            return

        if rpc.name == "Loot":
            loot_id = rpc_codec.extract_target_id(rpc) or 0
            if loot_id != 0:
                collect_loot_drop(loot_id, lp_eid)
                return
            with state_lock:
                cur_x, cur_z = player_state["x"], player_state["z"]
                near_eq_ids = [
                    k for k, ld in mgr.loot_drops.items()
                    if not ld.get("is_chest") and math.hypot(ld.get("x", cur_x) - cur_x, ld.get("z", cur_z) - cur_z) <= 10.0
                ]
                near_chest_ids = [
                    (math.hypot(ld.get("x", cur_x) - cur_x, ld.get("z", cur_z) - cur_z), k)
                    for k, ld in mgr.loot_drops.items()
                    if ld.get("is_chest") and math.hypot(ld.get("x", cur_x) - cur_x, ld.get("z", cur_z) - cur_z) <= 6.5
                ]
            if near_eq_ids:
                for k_id in near_eq_ids:
                    collect_loot_drop(k_id, lp_eid)
            elif near_chest_ids:
                near_chest_ids.sort()
                collect_loot_drop(near_chest_ids[0][1], lp_eid)
            return

        if rpc.name == "RequestProductList":
            book = ""
            for t, v in rpc.args:
                if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray)):
                    book = v.decode("ascii", "replace")
                    break
            raw_cat = sanitizer.get_book_rpc(book, rpc_codec)
            if raw_cat:
                writer.inject_rpc(rewrite_rpc_sender(raw_cat, lp_eid), label=f"ProductBook:{book}")
                log(f"[{tag}] [Shop] 🛒 下发商店目录 [{book}] -> lp_eid=0x{lp_eid:x} ({len(raw_cat)}B)")
            else:
                writer.inject_rpc(build_empty_product_book_rpc(lp_eid, book), label=f"ProductBook:{book}:empty")
                log(f"[{tag}] [Shop] 🛒 空目录响应 [{book}]")
            return

        if rpc.name == "RequestPaymentMethods":
            writer.inject_rpc(build_handle_payment_methods_rpc(lp_eid), label="PaymentMethods")
            log(f"[{tag}] [Shop] 💳 下发支付通道 HandlePaymentMethods")
            return

        if rpc.name == "RequestBalanceUpdate":
            with state_lock:
                cur_cubits, cur_credits, cur_flux, cur_glim = mgr.cubits, mgr.credits, mgr.flux, mgr.glim
            writer.inject([
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(83, world_state.build_store_currency_comp83_delta(cur_cubits, cur_credits))]
                )),
                (0x06A9613B, build_handle_payment_methods_rpc(lp_eid)),
                (0x06A9613B, build_on_login_bonus_rpc(lp_eid)),
            ], label="BalanceUpdate")
            log(f"[{tag}] [Shop] 💰 同步货币余额 (Cubits={cur_cubits}, Credits={cur_credits}, Flux={cur_flux}, Glim={cur_glim})")
            return

        if rpc.name == "UpdateFeaturedProduct":
            if now - last_featured_t >= 8.0:
                is_first_featured = (last_featured_t == 0.0)
                last_featured_t = now
                with state_lock:
                    cur_cubits, cur_credits = mgr.cubits, mgr.credits
                msgs = [
                    (0x0C814638, pc.encode_component_delta(
                        lp_eid, [pc.Component(83, world_state.build_store_currency_comp83_delta(cur_cubits, cur_credits))]
                    )),
                    (0x06A9613B, build_handle_payment_methods_rpc(lp_eid)),
                    (0x06A9613B, build_on_login_bonus_rpc(lp_eid)),
                ]
                if not world_state.comp40_is_intl():
                    msgs.append((0x06A9613B, build_handle_deals_expirations_rpc(lp_eid, sanitizer.deal_ids)))
                    rc = sanitizer.get_book_rpc("DAILY_DEALS", rpc_codec)
                    if rc:
                        msgs.append((0x06A9613B, rewrite_rpc_sender(rc, lp_eid)))
                writer.inject(msgs, label="FeaturedProduct")
                if is_first_featured:
                    log(f"[{tag}] [Shop] ★ 同步精选推荐/货币 (CID=83 + PaymentMethods + LoginBonus)")
            return

        if (
            rpc.name in ("RequestPurchase", "OnBuy", "PurchaseListing", "PurchaseProduct", "BuyProduct")
            or (
                rpc.sig == 83
                and rpc.name not in (
                    "RequestProductList",
                    "RequestPaymentMethods",
                    "RequestBalanceUpdate",
                    "UpdateFeaturedProduct",
                )
            )
        ):
            strs = [v.decode("ascii", "replace") for t, v in rpc.args if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray))]
            nums = [v for t, v in rpc.args if t == rpc_codec.TAG_INT64]
            prod_id = next((s for s in strs if s in sanitizer.products_by_id), strs[0] if strs else "STORE_ITEM")
            if rpc.name in ("RequestStoreURL", "RequestSteamPurchaseFinalize") and prod_id not in sanitizer.products_by_id:
                return
            cur_hint = next((s for s in strs if s.upper() in ("TWC", "TWP", "USD", "CREDITS", "CUBITS")), "")
            cat_id = cur_hint or (strs[1] if len(strs) > 1 else "UNLOCKS")
            price = int(nums[0]) if nums else 0
            if price == 0 and prod_id in sanitizer.products_by_id:
                _, ib_p, _ = sanitizer.products_by_id[prod_id]
                c_key = cur_hint.upper() if cur_hint.upper() in ("TWC", "TWP") else "TWC"
                m_pr = re.search(rb"\x08\x03" + c_key.encode("ascii") + rb"\x10", ib_p)
                if m_pr:
                    try:
                        zz_p, _ = pc.uleb_dec(ib_p, m_pr.end())
                        price = max(0, pc.zz_dec(zz_p))
                    except Exception:
                        price = 0
            rewards = sanitizer.extract_product_rewards(prod_id)
            applied: dict = {"items": {}, "collections": [], "entitlements": []}
            extra_slot_comps: list[pc.Component] = []
            with state_lock:
                ok_buy, info = mgr.try_purchase(prod_id, cat_id, price)
                prev_cols = list(mgr.unlocked_collections)
                if ok_buy:
                    applied = mgr.apply_purchase_rewards(prod_id, rewards)
                    pid_up = prod_id.upper()
                    if pid_up == "INVENTORY_EXPANSION" or "INVENTORY_EXPANSION" in pid_up:
                        mgr.bag_slots_203 = min(200, max(75, int(mgr.bag_slots_203)) + 5)
                        mgr.bag_slots_201 = min(200, max(75, int(mgr.bag_slots_201)) + 5)
                        extra_slot_comps.append(pc.Component(203, mgr.build_bag_expansion_comp_bytes(203)))
                        extra_slot_comps.append(pc.Component(201, mgr.build_bag_expansion_comp_bytes(201)))
                    elif pid_up == "MARKETPLACE_SLOT":
                        mgr.marketplace_slots = min(36, max(1, int(mgr.marketplace_slots)) + 1)
                        extra_slot_comps.append(pc.Component(328, mgr.build_marketplace_slots_comp328()))
                    elif pid_up.startswith("UNLOCK_PERSONAL_INVENTORY_"):
                        tab_s = pid_up.rsplit("_", 1)[-1]
                        if tab_s.isdigit():
                            tnum = int(tab_s)
                            if tnum not in mgr.unlocked_chest_tabs:
                                mgr.unlocked_chest_tabs.append(tnum)
                            ent_p = f"TROVE_PERSONAL_INVENTORY_{tnum}"
                            if ent_p not in mgr.unlocked_products:
                                mgr.unlocked_products.append(ent_p)
                            if ent_p not in applied["entitlements"]:
                                applied["entitlements"].append(ent_p)
                        for ccid in (122, 123, 124):
                            extra_slot_comps.append(pc.Component(ccid, mgr.build_personal_chest_comp(ccid)))
                    elif pid_up.startswith("UNLOCK_CORNERSTONE_SLOT_"):
                        cs_s = pid_up.rsplit("_", 1)[-1]
                        if cs_s.isdigit():
                            mgr.unlocked_cs_slots = min(4, max(int(mgr.unlocked_cs_slots), int(cs_s) + 1))
                            extra_slot_comps.append(pc.Component(75, mgr.build_cornerstone_slots_comp75()))
                new_cubits, new_credits = mgr.cubits, mgr.credits
                cur_cid = mgr.active_class_id
                unlocked_copy = list(mgr.unlocked_products)
                shop_bag_deltas = (
                    mgr.build_session_bag_deltas()
                    if (ok_buy and rewards.get("items"))
                    else []
                )
                if ok_buy:
                    mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
            has_class_ent = any(
                e.startswith("PLAYERCLASS_")
                for e in list(rewards.get("entitlements") or ()) + list(applied.get("entitlements") or ())
            ) or prod_id.startswith("PLAYERCLASS_")
            has_ent_update = bool(applied.get("entitlements") or extra_slot_comps or has_class_ent)
            delta_comps = [
                pc.Component(
                    83,
                    world_state.build_store_currency_comp83(new_cubits, new_credits, unlocked_products=unlocked_copy)
                    if (ok_buy and has_ent_update)
                    else world_state.build_store_currency_comp83_delta(new_cubits, new_credits),
                ),
            ]
            if not world_state.comp40_is_intl() and ok_buy and has_class_ent:
                base10 = world_state.load_base_lp_components().get(10, b"")
                if base10:
                    delta_comps.append(
                        pc.Component(10, world_state.patch_lp_cid10_unlocked(base10, cur_cid, unlocked_products=unlocked_copy))
                    )
            for bag_cid, bag_data in shop_bag_deltas:
                delta_comps.append(pc.Component(bag_cid, bag_data))
            seen_extra_cids = {c.cid for c in delta_comps}
            for sc_item in extra_slot_comps:
                if sc_item.cid not in seen_extra_cids:
                    seen_extra_cids.add(sc_item.cid)
                    delta_comps.append(sc_item)
            if ok_buy and applied.get("collections"):
                col_delta = world_state.build_collection_unlock_delta(
                    list(applied["collections"]), existing_collections=prev_cols
                )
                if col_delta:
                    delta_comps.append(pc.Component(222, col_delta))
            msgs = [
                (0x0C814638, pc.encode_component_delta(lp_eid, delta_comps)),
                (0x06A9613B, build_handle_purchase_update_rpc(lp_eid, product_id=prod_id, failed=not ok_buy)),
            ]
            if ok_buy:
                msgs.append((0x06A9613B, build_play_claim_effect_rpc(lp_eid)))
                for item_pb, item_qty in dict(rewards.get("items") or {}).items():
                    loc_key = "$prefabs_" + item_pb.replace("/", "_") + "_item_name"
                    msgs.append((0x06A9613B, build_on_queued_text_item_rpc(lp_eid, loc_key, int(item_qty))))
                for col_pb in list(applied.get("collections") or ()):
                    loc_key = "$prefabs_" + col_pb.replace("/", "_") + "_item_name"
                    msgs.append((0x06A9613B, build_on_queued_text_item_rpc(lp_eid, loc_key, 1)))
                log(
                    f"[{tag}] [Shop] ✓ 购买成功 ({rpc.name}): {prod_id} ({cat_id}) price={price} via {info} "
                    f"items={rewards.get('items')} cols={rewards.get('collections')} ents={rewards.get('entitlements')}"
                )
            else:
                log(f"[{tag}] [Shop] ✗ 购买拒绝 ({rpc.name}): {prod_id} -> {info}")
            writer.inject(msgs, label="PurchaseUpdate")
            return

        if rpc.name == "RequestImmediateRespawn":
            complete_player_respawn("响应立即重生")
            return

        if rpc.name in ("SetClass", "SetSubclass", "SetTemporaryClass", "SetStarterClassSelected"):
            cid = _extract_class_id(rpc, body)
            if cid is None:
                log(f"[{tag}] [Character] ⚠ 无法解析职业切换参数 ({rpc.name}): args={rpc.args!r} block={rpc.arg_block.hex()}")
                return
            prof = world_state.CLASS_PROFILES.get(cid)
            if not prof:
                log(f"[{tag}] [Character] ⚠ 未知职业 ID={cid} ({rpc.name})")
                return
            with state_lock:
                mgr.active_class_id = cid
                mgr.active_class = prof["key"]
                mgr.mounted = False
                mgr.gliding = False
                mgr.mount_slot = None
                mgr.recalc_stats()
                mgr.hp = mgr.max_hp
                mgr.max_energy = int(prof["energy_max"])
                mgr.energy = mgr.max_energy
                new_hp, new_en = mgr.hp, mgr.energy
                new_lv, new_pr = mgr.level, mgr.power_rank
                unlocked_copy = list(mgr.unlocked_products)
                eq_all_copy = copy.deepcopy(mgr.equipped_collections)
                eq_map = dict(eq_all_copy.get(str(cid), {}))
                mgr.mount_prefab = (
                    eq_map.get("mount")
                    or mgr.equipped_collections.get("global", {}).get("mount", "")
                    or mgr.mount_prefab
                )
                if "mount" not in eq_map and mgr.mount_prefab:
                    eq_map["mount"] = mgr.mount_prefab
                mgr.wings_prefab = (
                    eq_map.get("wings")
                    or mgr.equipped_collections.get("global", {}).get("wings", "")
                    or mgr.wings_prefab
                )
                if "wings" not in eq_map and mgr.wings_prefab:
                    eq_map["wings"] = mgr.wings_prefab
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(eq_map)
                eff_helmet = "" if mgr.hidden_slots.get("4") else cur_helmet
                eff_face = "" if mgr.hidden_slots.get("5") else cur_face
                eff_hide_wpn = (mgr.mounted and mgr.mount_slot != 13) or bool(mgr.hidden_slots.get("0"))
                cls_comps = world_state.build_class_delta_comps(
                    cid,
                    unlocked_products=unlocked_copy,
                    include_abilities=True,
                    equipped_costume=eq_map.get("costume"),
                    equipped_helmet=eff_helmet,
                    equipped_face=eff_face,
                    equipped_weapon=cur_weapon or None,
                    hide_weapons=eff_hide_wpn,
                    hide_hat=bool(mgr.hidden_slots.get("4")),
                    equipped_collections=eq_all_copy,
                    mount_prefab=mgr.mount_prefab,
                    wings_prefab=mgr.wings_prefab,
                    build_mode=bool(mgr.mode),
                    active_block_id=int(mgr.active_build_block_id),
                    class_levels=dict(mgr.class_levels),
                    class_xp=dict(mgr.class_xp),
                    player_stats=dict(mgr.player_stats),
                    max_flask_charges=mgr.max_flask_charges,
                )
                if 66 not in dict(cls_comps):
                    cls_comps.append((66, world_state.build_comp66_hide_slot_delta(0, eff_hide_wpn)))
                if not world_state.comp40_is_intl() and 83 not in dict(cls_comps):
                    cls_comps.append((83, world_state.build_store_currency_comp83(mgr.cubits, mgr.credits, unlocked_products=unlocked_copy)))
                pet_cls_spawns, pet_cls_despawns = mgr.sync_equipped_pet(
                    player_state["x"], player_state["y"], player_state["z"], float(player_state.get("yaw", 0.0))
                )
            # 客户端 SetClass 处理器 (0x14064832c) 会将 CID=53+0xf4 置 bit 0x08 锁定按键与技能；
            # 必须下发 OnClassChangeComplete (sig=10) 解锁。
            intl_full = 229 in dict(cls_comps)
            cls_msgs = [
                (0x0C814638, pc.encode_component_delta(
                    lp_eid, [pc.Component(c, d) for c, d in cls_comps]
                )),
                (0x06A9613B, build_on_class_change_complete_rpc(lp_eid)),
            ]
            cls_msgs.extend([
                (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp)),
                (0x06A9613B, build_set_energy_local_rpc(lp_eid, new_en)),
                (0x06A9613B, build_play_claim_effect_rpc(lp_eid)),
            ])
            for peid, px_d, py_d, pz_d in pet_cls_despawns:
                cls_msgs.append(_despawn_msg_for_pos(peid, px_d, py_d, pz_d))
            for _, p_blob in pet_cls_spawns:
                cls_msgs.append((0x0C31A170, p_blob))
            writer.inject(cls_msgs, label=f"SetClass:{cid}")
            with state_lock:
                _refresh_mp_appearance()
                _refresh_mp_stats()
            log(f"[{tag}] [Character] ✓ 切换职业 ({rpc.name}) -> [{cid}] {prof['title']} Lv.{new_lv} PR={new_pr} HP={new_hp} EN={new_en} "
                f"comps={[c for c,_ in cls_comps]} bytes={sum(len(d) for _,d in cls_comps)} "
                f"mode={'intl-full' if intl_full else 'native'} "
                f"c40={'461' if world_state.comp40_is_intl() else '1044'}")
            return

        if rpc.name == "SetClientMounted":
            ab = rpc.arg_block
            if len(ab) >= 2 and ab[0] == 2:
                mounted = (ab[1] == 2)
            else:
                mounted = bool(len(rpc.args) >= 2 and rpc.args[0][0] == 2 and rpc.args[1][0] == 2)
            mount_slot = None
            if len(ab) >= 4 and ab[0] == 2 and ab[2] == 0:
                try:
                    raw_s, _ = pc.uleb_dec(ab, 3)
                    mount_slot = (raw_s >> 1) ^ -(raw_s & 1)
                except Exception:
                    mount_slot = None
            elif len(rpc.args) >= 4 and isinstance(rpc.args[3], tuple) and isinstance(rpc.args[3][1], int):
                mount_slot = int(rpc.args[3][1])
            with state_lock:
                is_wings_slot = (mount_slot == 13)
                f_old_sm = mgr.cancel_fishing() if mounted else None
                if not mounted:
                    mgr.mounted = False
                    mgr.gliding = False
                    mgr.mount_slot = None
                else:
                    mgr.mounted = True
                    mgr.mount_slot = mount_slot if mount_slot is not None else 12
                    mgr.gliding = bool(is_wings_slot)
                if not mounted:
                    # 落地/下坐骑时清除隐藏武器状态，避免飞行落地后手中武器永久消失
                    mgr.hidden_slots.pop("0", None)
                cur_cls = str(mgr.active_class_id)
                cur_eq = mgr.equipped_collections.get(cur_cls, {})
                cur_global_eq = mgr.equipped_collections.get("global", {})
                if is_wings_slot:
                    w_prefab = cur_eq.get("wings") or cur_global_eq.get("wings") or mgr.wings_prefab or "collections/wings/energy"
                    mgr.wings_prefab = w_prefab
                    active_pf = w_prefab
                    active_cat = "wings"
                else:
                    m_prefab = cur_eq.get("mount") or cur_global_eq.get("mount") or mgr.mount_prefab or "collections/mount/dragon_friend_03"
                    mgr.mount_prefab = m_prefab
                    active_pf = m_prefab
                    active_cat = "mount"
                cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(cur_eq)
                eff_helmet = "" if mgr.hidden_slots.get("4") else cur_helmet
                eff_face = "" if mgr.hidden_slots.get("5") else cur_face
                eff_hide_wpn = (mounted and not is_wings_slot) or bool(mgr.hidden_slots.get("0"))
                c40_s = player_state.get("c40_state")
                eq_all_mount = copy.deepcopy(mgr.equipped_collections)
                if not world_state.comp40_is_intl():
                    cn_mount_sync = world_state.build_cn1044_appearance_sync_comps(
                        int(cur_cls),
                        weapon_bp=cur_weapon or None,
                        helm_bp=eff_helmet,
                        face_bp=eff_face,
                        hide_weapons=eff_hide_wpn,
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        hide_face=bool(mgr.hidden_slots.get("5")),
                        equipped_costume=cur_eq.get("costume"),
                        equipped_collections=eq_all_mount,
                        c40_state=c40_s,
                        include_214=True,
                        include_219=False,
                    )
                    c40_mount_bytes = None
                else:
                    cn_mount_sync = []
                    c40_mount_bytes, new_k, next_k = world_state.build_comp40_class_delta(
                        int(cur_cls),
                        weapon_bp=cur_weapon or None,
                        helm_bp=eff_helmet,
                        face_bp=eff_face,
                        hide_weapons=eff_hide_wpn,
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        equipped_costume=cur_eq.get("costume"),
                    )
                    if c40_s is not None:
                        c40_s["keys"] = new_k
                        c40_s["next_key"] = next_k
            mount_comps = [pc.Component(81, world_state.build_comp81_mounted(mounted, slot=mount_slot))]
            mount_comps.append(pc.Component(66, world_state.build_comp66_hide_slot_delta(0, eff_hide_wpn)))
            c222_mount = world_state.build_collection_equip_delta(int(cur_cls), active_cat, active_pf)
            if c222_mount:
                mount_comps.append(pc.Component(222, c222_mount))
            mount_comps.append(pc.Component(137, world_state.build_comp137_mount(active_pf, active=mounted)))
            if cn_mount_sync:
                mount_comps.extend(pc.Component(c, b) for c, b in cn_mount_sync)
            elif c40_mount_bytes is not None:
                mount_comps.append(pc.Component(40, c40_mount_bytes))
            mount_comps.append(pc.Component(249, b"\x3e\xb2\x12\xb4\x11\x00\x08\x1e"))
            msgs = [
                (0x0C814638, pc.encode_component_delta(lp_eid, mount_comps)),
            ]
            if mounted:
                msgs.append((0x06A9613B, build_cooldown_complete_rpc(lp_eid, active_pf)))
                msgs.extend(_fishing_cancel_msgs(lp_eid, f_old_sm))
            writer.inject(msgs, label="SetClientMounted")
            with state_lock:
                _refresh_mp_appearance()
            log(f"[{tag}] [Character] 坐骑状态 -> {'飞行/滑翔' if (mounted and is_wings_slot) else ('骑乘' if mounted else '步行')} (slot={mount_slot} {active_pf})")
            return

        if rpc.name in ("EquipItem", "UnequipItem"):
            arg_ints = [int(v) for t, v in rpc.args if t in (rpc_codec.TAG_INT64, 0) and isinstance(v, int)]
            eq_changed = False
            eq_desc = rpc.name
            with state_lock:
                mgr.equipped_slots[rpc.name] = int(now)
                if rpc.name == "EquipItem":
                    cand_eq = None
                    for iv in arg_ints:
                        pf_b = mgr.get_bag_item_by_slot(203, iv)
                        if pf_b and pf_b.startswith("eq:"):
                            parts_b = pf_b.split(":", 2)
                            uid_b = int(parts_b[1]) if len(parts_b) >= 2 and parts_b[1].isdigit() else 0
                            cand_eq = next((e for e in mgr.inventory_equipment if int(e.get("uid", 0)) == uid_b), None)
                            if cand_eq is not None:
                                break
                    if cand_eq is None and arg_ints:
                        cand_eq = next((e for e in mgr.inventory_equipment if int(e.get("uid", 0)) in arg_ints), None)
                    if cand_eq is None and mgr.inventory_equipment:
                        cand_eq = max(
                            mgr.inventory_equipment,
                            key=lambda e: int(e.get("pr", 0)) - int((mgr.equipped_gear.get(str(e.get("slot_kind", "weapon"))) or {}).get("pr", 0)),
                        )
                    if cand_eq is not None:
                        mgr.inventory_equipment = [e for e in mgr.inventory_equipment if e is not cand_eq]
                        ok_e, dpr_e, _ = mgr.try_equip_gear_item(cand_eq, force=True)
                        eq_changed = ok_e
                        eq_desc = f"Equip {cand_eq.get('slot_kind')} PR+{dpr_e}"
                else:
                    slot_map_u = {0: "weapon", 4: "hat", 5: "face", 6: "ring", 1: "hat", 2: "face", 3: "ring"}
                    sk_u = next((slot_map_u[iv] for iv in arg_ints if iv in slot_map_u), "")
                    if sk_u and sk_u in mgr.equipped_gear:
                        old_u = mgr.equipped_gear.pop(sk_u, None)
                        starter_u = world_state.default_starter_gear().get(sk_u)
                        if starter_u:
                            mgr.equipped_gear[sk_u] = starter_u
                        if isinstance(old_u, dict) and old_u.get("blueprint") and old_u.get("uid"):
                            mgr.inventory_equipment.append(old_u)
                            mgr.inventory_equipment = mgr.inventory_equipment[-40:]
                        mgr.recalc_stats()
                        eq_changed = True
                        eq_desc = f"Unequip {sk_u}"
                c7_eq = world_state.patch_lp_cid7_stats(
                    mgr._get_lp_comp_bytes(7), mgr.player_stats, max_flasks=mgr.max_flask_charges
                )
                new_hp_eq = int(mgr.hp)
                new_pr_eq = int(mgr.power_rank)
                new_atk_eq = int(mgr.attack_power)
                bag_d_eq = mgr.build_session_bag_deltas() if eq_changed else []
                if eq_changed:
                    mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
            eq_rpc_msgs = [
                (0x0C814638, pc.encode_component_delta(lp_eid, [pc.Component(7, c7_eq)] + [pc.Component(c, b) for c, b in bag_d_eq])),
                (0x06A9613B, build_set_health_local_rpc(lp_eid, new_hp_eq)),
            ]
            writer.inject(eq_rpc_msgs, label=rpc.name)
            _refresh_mp_stats()
            log(f"[{tag}] [Character] 装备变更 {eq_desc} -> PR={new_pr_eq} MaxHP={new_hp_eq} ATK={new_atk_eq}")
            return

        if rpc.name in ("Equip", "Unequip"):
            _EQUIP_ENUM_TO_CAT = {
                0: "style", 2: "mount", 3: "pet", 4: "costume", 5: "magrider",
                6: "flask", 7: "flask", 8: "wings", 9: "tome", 10: "boat",
                11: "sail", 12: "fishing", 14: "emblem", 15: "badge", 16: "aura",
            }
            cat_enums = [
                int(v) for t, v in rpc.args
                if t in (rpc_codec.TAG_INT64, 0) and isinstance(v, int)
            ]
            cat_enum = cat_enums[0] if cat_enums else None
            strs = [v.decode("ascii", "replace") for t, v in rpc.args if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray))]
            prefab_str = strs[0] if strs else ""
            if not prefab_str:
                for tok in re.findall(rb"collections/[a-z0-9_/]+|[A-Za-z0-9_/\[\].-]+\.blueprint|[a-z0-9_]+_lvl1|c_p_[a-z0-9_]+|mount_[a-z0-9_]+|wings_[a-z0-9_]+", rpc.arg_block):
                    prefab_str = tok.decode("ascii", "ignore")
                    break
            is_unequip = (rpc.name == "Unequip")
            cat_hint = _EQUIP_ENUM_TO_CAT.get(cat_enum, "") if cat_enum is not None else ""
            if not prefab_str and not is_unequip:
                log(f"[{tag}] [Collection] 忽略空预设装备请求 args={rpc.args!r} block={rpc.arg_block[:32].hex()}")
                return
            with state_lock:
                cur_cid = mgr.active_class_id
                eff_cat_hint = cat_hint
                is_emblem_pf = prefab_str.lower().startswith("collections/flask/effect_") or cat_hint == "emblem"
                if is_emblem_pf:
                    cur_cls_eq_chk = mgr.equipped_collections.get(str(cur_cid), {})
                    if len(cat_enums) >= 2 and cat_enums[1] in (1, 31):
                        eff_cat_hint = "emblem2"
                    elif len(cat_enums) >= 2 and cat_enums[1] in (0, 30):
                        eff_cat_hint = "emblem"
                    elif is_unequip:
                        if prefab_str and cur_cls_eq_chk.get("emblem2") == prefab_str:
                            eff_cat_hint = "emblem2"
                    else:
                        if cur_cls_eq_chk.get("emblem") and cur_cls_eq_chk.get("emblem") != prefab_str and not cur_cls_eq_chk.get("emblem2"):
                            eff_cat_hint = "emblem2"
                prev_mount_pf = str(mgr.mount_prefab or "")
                cat, applied = mgr.set_equipped_collection(
                    cur_cid, prefab_str, unequip=is_unequip, cat_hint=eff_cat_hint
                )
                if cat == "costume" and not is_unequip:
                    mgr.hidden_slots.pop("4", None)
                    cur_c_eq = mgr.equipped_collections.get(str(cur_cid), {})
                    old_hat = str(cur_c_eq.get("hat") or "")
                    if "hide_hat" in old_hat.lower():
                        cur_c_eq.pop("hat", None)
                    if str(cur_c_eq.get("style") or "").lower().endswith("hide_hat.blueprint"):
                        cur_c_eq.pop("style", None)
                elif cat == "style":
                    cur_c_eq = mgr.equipped_collections.get(str(cur_cid), {})
                    tgt_low = str(applied or prefab_str or "").lower()
                    if world_state._is_hat_style(tgt_low):
                        if (not is_unequip) and ("hide_hat" in tgt_low):
                            mgr.hidden_slots["4"] = True
                        elif not is_unequip:
                            mgr.hidden_slots.pop("4", None)
                    elif world_state._is_face_style(tgt_low):
                        if (not is_unequip) and ("hide_face" in tgt_low):
                            mgr.hidden_slots["5"] = True
                        elif not is_unequip:
                            mgr.hidden_slots.pop("5", None)
                if cat == "mount":
                    mgr.mount_prefab = applied
                    mgr.equipped_collections.setdefault("global", {})["mount"] = applied
                    mgr.equipped_collections.setdefault(str(cur_cid), {})["mount"] = applied
                elif cat == "wings":
                    mgr.wings_prefab = applied or "collections/wings/energy"
                    mgr.equipped_collections.setdefault("global", {})["wings"] = applied
                    mgr.equipped_collections.setdefault(str(cur_cid), {})["wings"] = applied
                elif cat == "emblem":
                    ek = "emblem2" if eff_cat_hint == "emblem2" else "emblem"
                    mgr.equipped_collections.setdefault("global", {})[ek] = applied
                    mgr.equipped_collections.setdefault(str(cur_cid), {})[ek] = applied
                elif cat == "pet":
                    mgr.equipped_collections.setdefault("global", {})["pet"] = applied
                    mgr.equipped_collections.setdefault(str(cur_cid), {})["pet"] = applied
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                pet_eq_spawns: list[tuple[int, bytes]] = []
                pet_eq_despawns: list[tuple[int, float, float, float]] = []
                if cat == "pet":
                    pet_eq_spawns, pet_eq_despawns = mgr.sync_equipped_pet(
                        player_state["x"], player_state["y"], player_state["z"], float(player_state.get("yaw", 0.0))
                    )
                was_mounted = mgr.mounted
                mount_changed = (cat == "mount" and was_mounted and (not applied or applied != prev_mount_pf))
                if mount_changed:
                    mgr.mounted = False
                    mgr.gliding = False
                    mgr.mount_slot = None
                eq_all_copy = copy.deepcopy(mgr.equipped_collections)
                cur_eq = dict(eq_all_copy.get(str(cur_cid), {}))
                cur_mount_pf = mgr.mount_prefab
                cur_wings_pf = mgr.wings_prefab
                cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(cur_eq)
                eff_helmet = "" if mgr.hidden_slots.get("4") else cur_helmet
                eff_face = "" if mgr.hidden_slots.get("5") else cur_face
                eff_hide_wpn = (mgr.mounted and mgr.mount_slot != 13) or bool(mgr.hidden_slots.get("0"))
                c40_s = player_state.get("c40_state")
                c40_bytes = None
                cn_eq_sync: list[tuple[int, bytes]] = []
                if cat in ("costume", "style"):
                    if not world_state.comp40_is_intl():
                        # On costume switch, let costume's matched helm show if wearer hasn't chosen a custom non-default hat
                        costume_helm_in = eff_helmet
                        if cat == "costume" and not is_unequip:
                            costume_helm_in = ""
                        cn_eq_sync = world_state.build_cn1044_appearance_sync_comps(
                            cur_cid,
                            weapon_bp=cur_weapon or None,
                            helm_bp=costume_helm_in,
                            face_bp=eff_face,
                            hide_weapons=eff_hide_wpn,
                            hide_hat=bool(mgr.hidden_slots.get("4")),
                            hide_face=bool(mgr.hidden_slots.get("5")),
                            equipped_costume=cur_eq.get("costume"),
                            equipped_collections=eq_all_copy,
                            c40_state=c40_s,
                            include_214=True,
                            include_219=(cat == "style"),
                        )
                    else:
                        c40_bytes, new_k, next_k = world_state.build_comp40_class_delta(
                            cur_cid,
                            weapon_bp=cur_weapon or None,
                            helm_bp=eff_helmet,
                            face_bp=eff_face,
                            hide_weapons=eff_hide_wpn,
                            hide_hat=bool(mgr.hidden_slots.get("4")),
                            equipped_costume=cur_eq.get("costume"),
                        )
                        if c40_s is not None:
                            c40_s["keys"] = new_k
                            c40_s["next_key"] = next_k
            pre_msgs_eq: list[tuple[int, bytes]] = []
            out_comps: list[pc.Component] = []
            extra_rpcs: list[tuple[int, bytes]] = []
            if cat and cat in world_state._COLLECTION_CAT_TAGS:
                c222_eq = world_state.build_collection_equip_delta(cur_cid, cat, applied or "")
                if c222_eq:
                    out_comps.append(pc.Component(222, c222_eq))
            if cat in (
                "mount", "wings", "pet", "flask", "emblem", "tome", "boat", "sail", "magrider", "fishing"
            ):
                c202_eq, smap_eq = world_state.build_comp202_and_slot_map(
                    cur_cid,
                    spawn=False,
                    equipped_collections=eq_all_copy,
                    mount_prefab=cur_mount_pf,
                    wings_prefab=cur_wings_pf,
                )
                c66_eq = world_state.build_comp66_hotbar(cur_cid, smap_eq, spawn=False)
                out_comps.append(pc.Component(202, c202_eq))
                out_comps.append(pc.Component(66, c66_eq))
            if cat == "mount":
                m_still_mounted = bool(mgr.mounted and mgr.mount_slot != 13 and applied)
                out_comps.append(pc.Component(137, world_state.build_comp137_mount(applied, active=m_still_mounted)))
                if mount_changed:
                    # Emit dismount delta separately before CID=202/CID=66 swap so CID=66 never duplicates in one delta.
                    pre_msgs_eq.append((
                        0x0C814638,
                        pc.encode_component_delta(
                            lp_eid,
                            [
                                pc.Component(81, world_state.build_comp81_mounted(False)),
                                pc.Component(137, world_state.build_comp137_mount(prev_mount_pf, active=False)),
                                pc.Component(66, world_state.build_comp66_hide_slot_delta(0, bool(mgr.hidden_slots.get("0")))),
                                pc.Component(249, b"\x3e\xb2\x12\xb4\x11\x00\x08\x1e"),
                            ],
                        ),
                    ))
                elif was_mounted and m_still_mounted:
                    out_comps.append(pc.Component(81, world_state.build_comp81_mounted(True, slot=12)))
                    out_comps.append(pc.Component(249, b"\x3e\xb2\x12\xb4\x11\x00\x08\x1e"))
                    extra_rpcs.append((0x06A9613B, build_cooldown_complete_rpc(lp_eid, applied)))
            elif cat == "costume":
                if not world_state.comp40_is_intl():
                    c222_costume = [c for c in out_comps if c.cid == 222]
                    out_comps = [c for c in out_comps if c.cid != 222]
                    out_comps.extend(pc.Component(c, b) for c, b in cn_eq_sync)
                    out_comps.extend(c222_costume)
                else:
                    out_comps.append(
                        pc.Component(
                            110,
                            world_state.build_comp110_intl_461(
                                cur_cid,
                                helm_blueprint=eff_helmet,
                                face_blueprint=eff_face,
                                hide_hat=bool(mgr.hidden_slots.get("4")),
                            ),
                        )
                    )
                    if c40_bytes is not None:
                        out_comps.append(pc.Component(40, c40_bytes))
            elif cat == "style":
                if not world_state.comp40_is_intl():
                    c222_style = [c for c in out_comps if c.cid == 222]
                    out_comps = [c for c in out_comps if c.cid != 222]
                    out_comps.extend(pc.Component(c, b) for c, b in cn_eq_sync)
                    out_comps.extend(c222_style)
                else:
                    out_comps.append(
                        pc.Component(
                            110,
                            world_state.build_comp110_intl_461(
                                cur_cid,
                                helm_blueprint=eff_helmet,
                                face_blueprint=eff_face,
                                hide_hat=bool(mgr.hidden_slots.get("4")),
                            ),
                        )
                    )
                    if c40_bytes is not None:
                        out_comps.append(pc.Component(40, c40_bytes))
            inject_msgs: list[tuple[int, bytes]] = list(pre_msgs_eq)
            if out_comps:
                inject_msgs.append((0x0C814638, pc.encode_component_delta(lp_eid, out_comps)))
            inject_msgs.extend(extra_rpcs)
            if cat == "pet":
                for peid, px_d, py_d, pz_d in pet_eq_despawns:
                    inject_msgs.append(_despawn_msg_for_pos(peid, px_d, py_d, pz_d))
                for _, p_blob in pet_eq_spawns:
                    inject_msgs.append((0x0C31A170, p_blob))
            if inject_msgs:
                writer.inject(inject_msgs, label=f"{rpc.name}:{cat}")
            with state_lock:
                _refresh_mp_appearance()
            log(f"[{tag}] [Collection] {'✓ 装备' if not is_unequip else '✓ 卸下'} ({cat}) class={cur_cid} -> {applied or '<none>'}")
            return

        if rpc.name == "SetMode":
            mode_val = 1 if (rpc.arg_block == b"\x00\x02" or (rpc.args and bool(rpc.args[0][1]))) else 0
            with state_lock:
                mgr.mode = mode_val
                blk_id = int(mgr.active_build_block_id)
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
            mode_deltas = world_state.build_set_mode_deltas(bool(mode_val), blk_id)
            writer.inject([(
                0x0C814638,
                pc.encode_component_delta(lp_eid, [pc.Component(c, b) for c, b in mode_deltas]),
            )], label=f"SetMode:{mode_val}")
            log(f"[{tag}] [Character] 切换模式 -> {'建造模式' if mode_val else '冒险模式'} (block={blk_id})")
            return

        if rpc.name == "SetQuickSlot":
            qval = None
            for t_q, v_q in rpc.args:
                if isinstance(v_q, int):
                    qval = int(v_q)
                    break
            if qval is None and rpc.arg_block:
                if rpc.arg_block[0] == 0x00 and len(rpc.arg_block) >= 2:
                    raw_u, _ = pc.uleb_dec(rpc.arg_block, 1)
                    qval = int(pc.zz_dec(raw_u))
                elif rpc.arg_block[0] == 0x06 and len(rpc.arg_block) >= 9:
                    qval = int(struct.unpack_from("<q", rpc.arg_block, 1)[0])
            if qval is not None:
                with state_lock:
                    if 0 <= qval < len(world_state.BUILD_BAR_DEFAULT_IDS):
                        mgr.active_build_block_id = int(world_state.BUILD_BAR_DEFAULT_IDS[qval])
                    elif qval in world_state.BUILD_BLOCK_MATERIAL_MAP or 200 <= qval <= 226:
                        mgr.active_build_block_id = int(qval)
                    blk_id = int(mgr.active_build_block_id)
                    in_bld = bool(mgr.mode)
                slot_deltas = world_state.build_active_build_block_deltas(blk_id, in_build_mode=in_bld)
                writer.inject([(
                    0x0C814638,
                    pc.encode_component_delta(lp_eid, [pc.Component(c, b) for c, b in slot_deltas]),
                )], label=f"SetQuickSlot:{blk_id}")
                log(f"[{tag}] [Build] 切换建造方块槽 slot={qval} -> block_id={blk_id}")
            return

        if rpc.name == "HideEquipmentSlot":
            ab = rpc.arg_block
            slot_int = None
            hidden_bool = None
            pos = 0
            if len(ab) >= 2 and ab[0] == 0x00:
                try:
                    raw_s, pos = pc.uleb_dec(ab, 1)
                    slot_int = (raw_s >> 1) ^ -(raw_s & 1)
                except Exception:
                    slot_int = None
            elif len(ab) >= 9 and ab[0] == 0x06:
                slot_int = struct.unpack_from("<q", ab, 1)[0]
                pos = 9
            if slot_int is not None and pos < len(ab):
                btag = ab[pos]
                if btag == 0x02:
                    # 461 真实抓包: 隐藏为 00 00 02 02 00 02，恢复显示为 00 00 02 00 00 02
                    if pos + 1 < len(ab) and ab[pos + 1] in (0x00, 0x02):
                        hidden_bool = (ab[pos + 1] == 0x02)
                    else:
                        hidden_bool = True
                elif btag == 0x00:
                    hidden_bool = False
                elif btag == 0x01 and pos + 1 < len(ab):
                    hidden_bool = ab[pos + 1] != 0
            if slot_int is None:
                for t, v in rpc.args:
                    if t in (rpc_codec.TAG_INT64, 0) and isinstance(v, int):
                        slot_int = int(v)
                        break
            if hidden_bool is None and len(rpc.args) >= 2:
                t2, v2 = rpc.args[1]
                if t2 == rpc_codec.TAG_CONTAINER:
                    if len(rpc.args) >= 3:
                        t3, _ = rpc.args[2]
                        if t3 == rpc_codec.TAG_CONTAINER:
                            hidden_bool = True
                        elif t3 == 0:
                            hidden_bool = False
                    if hidden_bool is None:
                        hidden_bool = True
                elif isinstance(v2, bool):
                    hidden_bool = v2
                elif t2 == 0 and (v2 is None or v2 == 0):
                    hidden_bool = False
            if slot_int is None:
                log(f"[{tag}] [Character] ⚠ 无法解析 HideEquipmentSlot args={rpc.args!r} block={ab.hex()}")
                return
            with state_lock:
                cur_cid = mgr.active_class_id
                if slot_int not in (0, 4, 5):
                    log(f"[{tag}] [Character] 忽略非外观 HideEquipmentSlot slot={slot_int} block={ab.hex()}")
                    return
                if hidden_bool is None:
                    hidden_bool = not bool(mgr.hidden_slots.get(str(slot_int), False))
                clear_wings_mount = False
                if slot_int == 0 and not hidden_bool:
                    mgr.hidden_slots.pop("0", None)
                    if mgr.mount_slot == 13:
                        mgr.mounted = False
                        mgr.mount_slot = None
                        mgr.gliding = False
                        clear_wings_mount = True
                else:
                    mgr.hidden_slots[str(slot_int)] = bool(hidden_bool)
                mgr.hidden_slots.pop("last", None)
                cur_eq = dict(mgr.equipped_collections.get(str(cur_cid), {}))
                cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(cur_eq)
                eff_helmet = "" if mgr.hidden_slots.get("4") else cur_helmet
                eff_face = "" if mgr.hidden_slots.get("5") else cur_face
                eff_hide_wpn = (mgr.mounted and mgr.mount_slot != 13) or bool(mgr.hidden_slots.get("0"))
                c40_s = player_state.get("c40_state")
                c40_bytes = None
                cn_hide_sync: list[tuple[int, bytes]] = []
                if not world_state.comp40_is_intl():
                    cn_hide_sync = world_state.build_cn1044_appearance_sync_comps(
                        cur_cid,
                        weapon_bp=cur_weapon or None,
                        helm_bp=eff_helmet,
                        face_bp=eff_face,
                        hide_weapons=eff_hide_wpn,
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        hide_face=bool(mgr.hidden_slots.get("5")),
                        equipped_costume=cur_eq.get("costume"),
                        equipped_collections=copy.deepcopy(mgr.equipped_collections),
                        c40_state=c40_s,
                        include_214=True,
                        include_219=False,
                    )
                else:
                    c40_bytes, new_k, next_k = world_state.build_comp40_class_delta(
                        cur_cid,
                        weapon_bp=cur_weapon or None,
                        helm_bp=eff_helmet,
                        face_bp=eff_face,
                        hide_weapons=eff_hide_wpn,
                        hide_hat=bool(mgr.hidden_slots.get("4")),
                        equipped_costume=cur_eq.get("costume"),
                    )
                    if c40_s is not None:
                        c40_s["keys"] = new_k
                        c40_s["next_key"] = next_k
            hide_comps: list[pc.Component] = []
            if not world_state.comp40_is_intl():
                hide_comps.extend(pc.Component(c, b) for c, b in cn_hide_sync)
            else:
                if slot_int in (4, 5):
                    hide_hat_flag = bool(mgr.hidden_slots.get("4"))
                    hide_comps.append(
                        pc.Component(
                            110,
                            world_state.build_comp110_intl_461(
                                cur_cid,
                                helm_blueprint=eff_helmet,
                                face_blueprint=eff_face,
                                hide_hat=hide_hat_flag,
                            ),
                        )
                    )
                if c40_bytes is not None:
                    hide_comps.append(pc.Component(40, c40_bytes))
            hide_comps.append(
                pc.Component(66, world_state.build_comp66_hide_slot_delta(slot_int, bool(hidden_bool)))
            )
            if clear_wings_mount:
                hide_comps.append(pc.Component(81, world_state.build_comp81_mounted(False)))
            if hide_comps:
                writer.inject([
                    (0x0C814638, pc.encode_component_delta(lp_eid, hide_comps))
                ], label=f"HideEquipmentSlot:{slot_int}")
            with state_lock:
                _refresh_mp_appearance()
            if slot_int in (4, 5):
                log(f"[{tag}] [Character] 隐藏装备槽 slot={slot_int} hidden={bool(hidden_bool)} raw={ab.hex()}")
            else:
                log(f"[{tag}] [Character] 隐藏装备槽 slot={slot_int} hidden={bool(hidden_bool)}")
            return

        if rpc.name in ("EnableWingsMovement", "DisableWingsMovement"):
            en_wings = rpc.name == "EnableWingsMovement"
            wings_restore_comps: list[pc.Component] = []
            extra_wings_rpcs: list[tuple[int, bytes]] = []
            with state_lock:
                was_gliding = bool(mgr.gliding)
                was_wpn_hidden = bool(mgr.hidden_slots.get("0"))
                was_wings_mounted = bool(mgr.mounted and mgr.mount_slot == 13)
                mgr.gliding = en_wings
                if en_wings:
                    cur_cid = mgr.active_class_id
                    cur_eq_w = mgr.equipped_collections.get(str(cur_cid), {})
                    cur_g_w = mgr.equipped_collections.get("global", {})
                    cur_w_pf = (
                        cur_eq_w.get("wings")
                        or cur_g_w.get("wings")
                        or mgr.wings_prefab
                        or "collections/wings/energy"
                    )
                    mgr.wings_prefab = cur_w_pf
                    mgr.mounted = True
                    mgr.mount_slot = 13
                    mgr.fuel = mgr.max_fuel
                    wings_restore_comps.append(pc.Component(81, world_state.build_comp81_mounted(True, slot=13)))
                    wings_restore_comps.append(pc.Component(137, world_state.build_comp137_mount(cur_w_pf, active=True)))
                elif was_gliding or was_wings_mounted or (was_wpn_hidden and not mgr.mounted):
                    mgr.hidden_slots.pop("0", None)
                    if was_wings_mounted:
                        mgr.mounted = False
                        mgr.mount_slot = None
                    cur_cid = mgr.active_class_id
                    cur_eq = dict(mgr.equipped_collections.get(str(cur_cid), {}))
                    cur_helmet, cur_face, cur_weapon = world_state._extract_equipped_styles(cur_eq)
                    eff_helmet = "" if mgr.hidden_slots.get("4") else cur_helmet
                    eff_face = "" if mgr.hidden_slots.get("5") else cur_face
                    c40_s = player_state.get("c40_state")
                    wings_restore_comps.append(
                        pc.Component(66, world_state.build_comp66_hide_slot_delta(0, bool(mgr.mounted)))
                    )
                    if not mgr.mounted:
                        wings_restore_comps.append(pc.Component(81, world_state.build_comp81_mounted(False)))
                    if not world_state.comp40_is_intl():
                        sync_w = world_state.build_cn1044_appearance_sync_comps(
                            cur_cid,
                            weapon_bp=cur_weapon or None,
                            helm_bp=eff_helmet,
                            face_bp=eff_face,
                            hide_weapons=bool(mgr.mounted),
                            hide_hat=bool(mgr.hidden_slots.get("4")),
                            hide_face=bool(mgr.hidden_slots.get("5")),
                            equipped_costume=cur_eq.get("costume"),
                            equipped_collections=copy.deepcopy(mgr.equipped_collections),
                            c40_state=c40_s,
                            include_214=True,
                            include_219=False,
                        )
                        wings_restore_comps.extend(pc.Component(c, b) for c, b in sync_w)
                    else:
                        c40_bytes, new_k, next_k = world_state.build_comp40_class_delta(
                            cur_cid,
                            weapon_bp=cur_weapon or None,
                            helm_bp=eff_helmet,
                            face_bp=eff_face,
                            hide_weapons=bool(mgr.mounted),
                            hide_hat=bool(mgr.hidden_slots.get("4")),
                            equipped_costume=cur_eq.get("costume"),
                        )
                        if c40_s is not None:
                            c40_s["keys"] = new_k
                            c40_s["next_key"] = next_k
                        wings_restore_comps.append(pc.Component(40, c40_bytes))
                w_fuel, w_max = mgr.fuel, mgr.max_fuel
            msgs_w: list[tuple[int, bytes]] = []
            if wings_restore_comps:
                msgs_w.append((0x0C814638, pc.encode_component_delta(lp_eid, wings_restore_comps)))
            msgs_w.extend(extra_wings_rpcs)
            if msgs_w:
                writer.inject(msgs_w, label=rpc.name)
            if en_wings or wings_restore_comps:
                log(f"[{tag}] [Wings] {'开启滑翔' if en_wings else '落地收翼并恢复武器模型'} fuel={w_fuel}/{w_max}")
            return

        if rpc.name == "CancelFishing":
            with state_lock:
                fst = mgr.cancel_fishing()
            if fst:
                f_msgs = [(0x06A9613B, build_cancel_fishing_rpc(lp_eid))]
                if fst.get("bobber_eid"):
                    f_msgs.append(_despawn_msg_for_pos(int(fst["bobber_eid"]), float(fst["x"]), float(fst["y"]), float(fst["z"])))
                writer.inject(f_msgs, label="CancelFishing")
                log(f"[{tag}] [Fishing] 取消钓鱼")
            return

        if rpc.name == "OpenCrate":
            box_pf = next(
                (v.decode("ascii", "replace") for t, v in rpc.args if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray))),
                "",
            )
            handle_open_lootbox(lp_eid, box_pf)
            return

        if rpc.name in ("DeconstructItem", "DeconstructAll"):
            handle_deconstruct(lp_eid, rpc, deconstruct_all=(rpc.name == "DeconstructAll"))
            return

        if rpc.name == "BeginCrafting":
            handle_begin_crafting(lp_eid, rpc, body)
            return

        if rpc.name == "Ping":
            with state_lock:
                wt_p, _ = mgr.current_world_times()
            floats = [float(v) for t, v in rpc.args if t == rpc_codec.TAG_DOUBLE and isinstance(v, (int, float))]
            if len(floats) >= 2:
                t1, t2 = floats[0], floats[1]
            else:
                ints = [float(v) / 1000.0 for t, v in rpc.args if t == rpc_codec.TAG_INT64 and isinstance(v, int)]
                t1 = ints[0] if len(ints) >= 1 else float(now)
                t2 = ints[1] if len(ints) >= 2 else float(wt_p)
            writer.inject([
                (0x06A9613B, build_finish_ping_rpc(lp_eid, t1, t2)),
                (0x06A9613B, build_confirm_rpc(lp_eid, float(wt_p))),
            ], label="Ping")
            return

        if rpc.name in ("FinishPing", "Confirm", "FinishTeleport"):
            return

        if rpc.name == "ReceiveItemRPCFromClient":
            peek_m, _ = world_terrain.parse_item_rpc_blocks(body)
            if peek_m == "DamageBlocks":
                with state_lock:
                    is_adv_mode = int(mgr.mode) == 0
                    lsc_blk = player_state.get("last_skill_cast") or {}
                    lsc_kind = str(lsc_blk.get("kind") or "")
                    recent_skill = (now - float(lsc_blk.get("t", 0.0))) <= 0.35
                    skill_is_bomb = (
                        lsc_kind in ("bomb", "dragon")
                        or (int(mgr.active_class_id) == 9 and lsc_kind == "skill1")
                    )
                if is_adv_mode and recent_skill and lsc_kind and not skill_is_bomb:
                    return
            with state_lock:
                place_mat, place_p2 = world_state.BUILD_BLOCK_MATERIAL_MAP.get(
                    int(mgr.active_build_block_id), (world_terrain.MAT_COLOR, 0x708C939E)
                )
                cc_blk = mgr.claimed_cornerstone
                cs_box_blk = (
                    int(cc_blk["chunk_x"]), int(cc_blk["chunk_z"]),
                    int(cc_blk["chunk_x"]) + 15, int(cc_blk["chunk_z"]) + 15,
                ) if cc_blk else None
            broken_ores_blk: list[tuple[int, int]] = []
            m_name, n_coords, n_aux = world_terrain.handle_client_block_rpc(
                server_port, peer_ip, body, sender_eid=rpc.sender,
                place_mat=place_mat, place_p2=place_p2,
                safe_spawn_xz=(
                    default_sp_x if is_hub_live else terrain_gen.spawn_x,
                    default_sp_z if is_hub_live else terrain_gen.spawn_z,
                ),
                safe_radius=12.0,
                is_hub=is_hub_live,
                cornerstone_box=cs_box_blk,
                broken_ores_out=broken_ores_blk,
            )
            if m_name and n_aux > 0:
                log(f"[{tag}] [Block] {m_name} ({n_coords} 坐标) -> 推送 {n_aux} 条 Aux 体素更新")
            if broken_ores_blk:
                ore_msgs_blk = grant_broken_ore_drops(lp_eid, broken_ores_blk)
                if ore_msgs_blk:
                    writer.inject(ore_msgs_blk, label="OreMineDrop")
            if m_name in ("DamageBlocks", "ConfirmBlockDestruction", "SetPlacement"):
                with state_lock:
                    mgr.mounted = False
                    mgr.gliding = False
                    mgr.mount_slot = None
                    if m_name == "SetPlacement":
                        mgr.blocks_placed += max(1, n_coords)
                    else:
                        mgr.blocks_mined += max(1, n_coords)
                    cc = mgr.claimed_cornerstone
                    if cc:
                        cx_cs = int(cc["chunk_x"])
                        cy_cs = int(cc["cy"])
                        cz_cs = int(cc["chunk_z"])
                        live_vox = world_terrain.collect_box_block_overrides(
                            server_port, cx_cs, cy_cs - 16, cz_cs, cx_cs + 15, cy_cs + 48, cz_cs + 15
                        )
                        if live_vox:
                            rel_map: dict[tuple[int, int, int], list[int]] = {
                                (int(r[0]), int(r[1]), int(r[2])): [int(v) for v in r]
                                for r in (mgr.cornerstone_blueprint_voxels or world_state.default_cornerstone_house_voxels())
                            }
                            for wx_b, wy_b, wz_b, mat_b, p2_b, p3_b in live_vox:
                                rkey = (wx_b - cx_cs, wy_b - cy_cs, wz_b - cz_cs)
                                if mat_b == 0:
                                    rel_map.pop(rkey, None)
                                else:
                                    rel_map[rkey] = [rkey[0], rkey[1], rkey[2], mat_b, p2_b, p3_b]
                            mgr.cornerstone_blueprint_voxels = list(rel_map.values())
                            mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                emit_quest_reward("gather_build", lp_eid)
                return
            if m_name == "SetTarget":
                tid = rpc_codec.extract_target_id(rpc) or 0
                if tid in mgr.active_entities:
                    preferred_target[0] = tid
                return
            aim_method, aim_data = parse_item_rpc_aim_or_target(body)
            if aim_method:
                origin_pos = aim_data.get("origin")
                aim_v = aim_data.get("aim_dir")
                tgt_pos = aim_data.get("target_pos")
                matched_cast = None
                with state_lock:
                    if aim_v is not None:
                        ax, ay, az = float(aim_v[0]), float(aim_v[1]), float(aim_v[2])
                        hl = math.hypot(ax, az)
                        if hl > 1e-4:
                            player_state["aim_dir"] = (ax / hl, ay, az / hl)
                            player_state["yaw"] = math.atan2(ax, az)
                    if pending_cast["active"] and (now - pending_cast["t"]) <= 1.2:
                        matched_cast = dict(pending_cast)
                        pending_cast["active"] = False
                        player_state["last_flushed_aim_cast"] = {"t": 0.0, "skind": "", "prefab": ""}
                if matched_cast is not None:
                    with state_lock:
                        player_state["last_skill_cast"] = {"kind": matched_cast["skind"], "t": now}
                    if matched_cast.get("is_bomb"):
                        launch_bomb_projectile(
                            lp_eid, origin_pos=origin_pos, aim_dir_override=aim_v, target_pos=tgt_pos,
                        )
                    else:
                        execute_player_attack(
                            matched_cast["sname"],
                            matched_cast["bdmg"],
                            lp_eid,
                            energy_cost=matched_cast["ecost"],
                            skill_kind=matched_cast["skind"],
                            origin_pos=origin_pos,
                            aim_dir_override=aim_v,
                            target_pos=tgt_pos,
                            prefab_hint=matched_cast.get("prefab", ""),
                        )
                    return
                if b"abilities/" in body:
                    asc_follow = "".join(chr(x) if 32 <= x < 127 else "." for x in body)
                    sk_follow = classify_skill(asc_follow)
                    if sk_follow is not None:
                        m_pf = re.search(r"abilities/[A-Za-z0-9_/\[\].-]+", asc_follow)
                        pf_follow = m_pf.group(0) if m_pf else ""
                        with state_lock:
                            player_state["last_skill_cast"] = {"kind": sk_follow[3], "t": now}
                        execute_player_attack(
                            sk_follow[0], sk_follow[1], lp_eid,
                            energy_cost=sk_follow[2], skill_kind=sk_follow[3],
                            origin_pos=origin_pos, aim_dir_override=aim_v,
                            target_pos=tgt_pos, prefab_hint=pf_follow,
                        )
                        return
                suppressed_late = False
                with state_lock:
                    lfc = player_state.get("last_flushed_aim_cast")
                    if lfc and (now - float(lfc.get("t", 0.0))) < 1.25:
                        player_state["last_flushed_aim_cast"] = {"t": 0.0, "skind": "", "prefab": ""}
                        suppressed_late = True
                    recent_cast = (now - float(player_state["last_skill_cast"]["t"])) < 0.08
                if suppressed_late or recent_cast:
                    return
                if aim_method == "SetPositionTarget":
                    with state_lock:
                        player_state["last_skill_cast"] = {"kind": "m2", "t": now}
                    execute_player_attack(
                        "定点技能", 3400, lp_eid,
                        skill_kind="m2",
                        origin_pos=origin_pos,
                        aim_dir_override=aim_v,
                        target_pos=tgt_pos,
                    )
                    return
                with state_lock:
                    is_drg_mount = bool(mgr.mounted and mgr.mount_slot != 13 and world_state.is_dragon_mount(mgr.mount_prefab))
                    drg_ab_pf = str(world_state.get_dragon_cannon_spec(mgr.mount_prefab).get("ability") or "abilities/dragon/friend_cannon") if is_drg_mount else ""
                    basic_spec = world_state.get_skill_vfx_spec(mgr.active_class_id, "basic")
                    m2_spec = world_state.get_skill_vfx_spec(mgr.active_class_id, "m2")
                    since_cast = now - float(player_state["last_skill_cast"]["t"])
                    is_melee_basic = (str(basic_spec.get("attack_type") or "") == "melee")
                    use_m2_fallback = (
                        not is_drg_mount
                        and aim_method == "SetAimDirectionAndFire"
                        and since_cast >= 0.45
                        and is_melee_basic
                        and str(m2_spec.get("attack_type") or "") == "ranged"
                    )
                    suppress_melee_aim = (
                        not is_drg_mount
                        and is_melee_basic
                        and not use_m2_fallback
                        and aim_method != "SetAimDirectionAndFire"
                        and since_cast < 0.45
                    )
                    if not suppress_melee_aim:
                        fb_kind = "dragon" if is_drg_mount else ("m2" if use_m2_fallback else "basic")
                        player_state["last_skill_cast"] = {"kind": fb_kind, "t": now}
                if suppress_melee_aim:
                    return
                if is_drg_mount:
                    execute_player_attack(
                        "神龙火球", 7600, lp_eid,
                        energy_cost=15,
                        skill_kind="dragon",
                        origin_pos=origin_pos,
                        aim_dir_override=aim_v,
                        target_pos=tgt_pos,
                        prefab_hint=drg_ab_pf,
                    )
                elif use_m2_fallback:
                    execute_player_attack(
                        "蓄力战技", 3600, lp_eid,
                        energy_cost=14,
                        skill_kind="m2",
                        origin_pos=origin_pos,
                        aim_dir_override=aim_v,
                        target_pos=tgt_pos,
                    )
                elif is_melee_basic:
                    execute_player_attack(
                        "近战挥砍", 2200, lp_eid,
                        max_range=6.5,
                        skill_kind="basic",
                        origin_pos=origin_pos,
                        aim_dir_override=aim_v,
                        target_pos=tgt_pos,
                    )
                else:
                    is_aim = aim_method == "SetAimDirectionAndFire"
                    execute_player_attack(
                        "远程瞄准射击" if is_aim else "弹道射击",
                        2400, lp_eid,
                        max_range=None,
                        skill_kind="basic",
                        origin_pos=origin_pos,
                        aim_dir_override=aim_v,
                        target_pos=tgt_pos,
                    )
                return
            if b"VerifySlot" in body or b"GetBlockSuccessor" in body or b"SetDirection" in body:
                return
            asc_item = "".join(chr(x) if 32 <= x < 127 else "." for x in body)
            asc_low = asc_item.lower()
            if "collections/fishing/" in asc_low or "item/fishing/pole" in asc_low:
                mf_pole = re.search(r"collections/fishing/[a-z0-9_]+|item/fishing/[a-z0-9_]+", asc_low)
                handle_fishing_action(lp_eid, mf_pole.group(0) if mf_pole else "")
                return
            if any(k in asc_low for k in ("item/lootbox/", "chaoschest", "lunchbox", "dailychest", "delve_cache", "opencrate")):
                mb_box = re.search(r"(?:item/lootbox|item/consumable)/[a-z0-9_]+|[a-z0-9_]*(?:chaoschest|lunchbox|dailychest|delve_cache)[a-z0-9_]*", asc_low)
                handle_open_lootbox(lp_eid, mb_box.group(0) if mb_box else "")
                return
            if "deconstructall" in asc_low or "deconstructitem" in asc_low:
                handle_deconstruct(lp_eid, rpc, deconstruct_all=("deconstructall" in asc_low))
                return
            if "begincrafting" in asc_low:
                handle_begin_crafting(lp_eid, rpc, body)
                return
            sk_item = classify_skill(asc_item)
            if sk_item is not None:
                execute_player_attack(sk_item[0], sk_item[1], lp_eid, energy_cost=sk_item[2], skill_kind=sk_item[3])
                return

        if rpc.name == "SetAimDirectionAndFire":
            aim_v = None
            for t_a, v_a in rpc.args:
                if t_a == rpc_codec.TAG_VECTOR3 and isinstance(v_a, tuple) and len(v_a) >= 3:
                    ax, ay, az = float(v_a[0]), float(v_a[1]), float(v_a[2])
                    n3 = math.sqrt(ax * ax + ay * ay + az * az)
                    if n3 > 1e-4:
                        aim_v = (ax / n3, ay / n3, az / n3)
                        hl = math.hypot(ax, az)
                        if hl > 1e-4:
                            with state_lock:
                                player_state["aim_dir"] = (ax / hl, ay / max(hl, 1.0), az / hl)
                                player_state["yaw"] = math.atan2(ax, az)
                    break
            matched_cast = None
            with state_lock:
                if pending_cast["active"] and (now - pending_cast["t"]) <= 1.2:
                    matched_cast = dict(pending_cast)
                    pending_cast["active"] = False
                    player_state["last_flushed_aim_cast"] = {"t": 0.0, "skind": "", "prefab": ""}
            if matched_cast is not None:
                if matched_cast.get("is_bomb"):
                    launch_bomb_projectile(lp_eid, aim_dir_override=aim_v)
                else:
                    execute_player_attack(
                        matched_cast["sname"], matched_cast["bdmg"], lp_eid,
                        energy_cost=matched_cast["ecost"], skill_kind=matched_cast["skind"],
                        aim_dir_override=aim_v, prefab_hint=matched_cast.get("prefab", ""),
                    )
            else:
                suppressed_late = False
                with state_lock:
                    lfc = player_state.get("last_flushed_aim_cast")
                    if lfc and (now - float(lfc.get("t", 0.0))) < 1.25:
                        player_state["last_flushed_aim_cast"] = {"t": 0.0, "skind": "", "prefab": ""}
                        suppressed_late = True
                if suppressed_late:
                    return
                with state_lock:
                    is_drg_aim = bool(mgr.mounted and mgr.mount_slot != 13 and world_state.is_dragon_mount(mgr.mount_prefab))
                    drg_aim_pf = str(world_state.get_dragon_cannon_spec(mgr.mount_prefab).get("ability") or "abilities/dragon/friend_cannon") if is_drg_aim else ""
                if is_drg_aim:
                    execute_player_attack("神龙火球", 7600, lp_eid, energy_cost=15, skill_kind="dragon", aim_dir_override=aim_v, prefab_hint=drg_aim_pf)
                else:
                    execute_player_attack("远程瞄准射击", 2400, lp_eid, max_range=28.0, skill_kind="basic", aim_dir_override=aim_v)
            return

        if rpc.name == "ReceiveEffectRPCFromClient":
            asc_fx = "".join(chr(x) if 32 <= x < 127 else "." for x in body)
            sk = classify_skill(asc_fx)
            fx_pf = ""
            if sk is None:
                with state_lock:
                    if mgr.mounted and mgr.mount_slot != 13 and world_state.is_dragon_mount(mgr.mount_prefab):
                        sk = ("神龙火球", 7600, 15, "dragon")
                        fx_pf = str(world_state.get_dragon_cannon_spec(mgr.mount_prefab).get("ability") or "abilities/dragon/friend_cannon")
            if sk is not None:
                execute_player_attack(sk[0], sk[1], lp_eid, energy_cost=sk[2], skill_kind=sk[3], prefab_hint=fx_pf)
            return

        asc = "".join(chr(x) if 32 <= x < 127 else "." for x in body)
        if "ability_dodge" in asc:
            with state_lock:
                en = mgr.consume_energy(18)
            msgs = [(0x06A9613B, build_cooldown_complete_rpc(lp_eid, "ability_dodge"))]
            if en is not None:
                msgs.insert(0, (0x06A9613B, build_set_energy_local_rpc(lp_eid, en)))
            writer.inject(msgs, label="Dodge")
            return
        if "ability_homeworld" in asc:
            rlow = rpc.name.lower()
            if any(k in rlow for k in ("end", "cancel", "stop")):
                completed_r = False
                cancelled_r = False
                with state_lock:
                    if mgr.recall_active:
                        ox_r, oy_r, oz_r = mgr.recall_origin
                        moved_r = (
                            math.hypot(player_state["x"] - ox_r, player_state["z"] - oz_r) > 1.6
                            or abs(player_state["y"] - oy_r) > 2.6
                        )
                        mgr.cancel_recall()
                        if moved_r:
                            cancelled_r = True
                        else:
                            completed_r = True
                if completed_r:
                    execute_homeworld_recall(lp_eid)
                elif cancelled_r:
                    log(f"[{tag}] [Recall] ✗ 移动打断，已取消回城引导")
            else:
                start_homeworld_recall(now)
            return

        sk = classify_skill(asc)
        if sk is not None:
            sname, bdmg, ecost, skind = sk
            execute_player_attack(sname, bdmg, lp_eid, energy_cost=ecost, skill_kind=skind)
            return

        if rpc.name in ("AssignToHubWorld", "RequestHomeworld", "EnterHubWorld"):
            log(f"[{tag}] [Teleport] ★ {rpc.name} -> 传送回主城 (:37012)")
            execute_homeworld_recall(lp_eid)
            return

        if rpc.name in ("RequestAdventure", "RequestSpecificWorld", "EnterPortal") and world_switch_cb is not None:
            asc_req = "".join(chr(x) if 32 <= x < 127 else " " for x in rpc.arg_block).lower()
            target_port = _resolve_portal_target_port(asc_req)
            if target_port is None:
                target_port = 37020
            log(f"[{tag}] [Teleport] ★ {rpc.name} -> 切换世界 (:{target_port})")
            world_switch_cb(target_port)
            return

        if rpc.name in (
            "TrackObjective",
            "SetInput",
            "SetClassSortOption",
            "BeginJumpWithId",
            "EndJumpWithId",
            "LandedJumpWithId",
            "ResyncRNG",
        ):
            # 客户端局部移动/跳跃/UI偏好/RNG同步事件，静默丢弃以避免无意义 C2S-UNHANDLED 刷屏。
            return

        if rpc.name not in unhandled_rpc_seen:
            unhandled_rpc_seen.add(rpc.name)
            log(f"[{tag}] [C2S-UNHANDLED] {rpc.name} sender=0x{rpc.sender:x} sig={rpc.sig} arg={rpc.arg_block[:32].hex()}")

    buf = initial_buf
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    except OSError:
        pass
    conn.settimeout(30.0)
    dec_z = None
    zlib_err_count = 0
    rpc_bad_count = 0
    try:
        first_pass = True
        while not stop_event.is_set():
            if first_pass:
                first_pass = False
            else:
                try:
                    readable, _, _ = select.select([conn], [], [], 0.5)
                    if not readable:
                        continue
                    ch = conn.recv(65536)
                except socket.timeout:
                    continue
                except OSError:
                    break
                if not ch:
                    break
                buf += ch
            while len(buf) >= 5:
                ln, flag = struct.unpack_from("<IB", buf, 0)
                if ln == 0 or ln > 4 * 1024 * 1024:
                    buf = b""
                    break
                if len(buf) < 5 + ln:
                    break
                ct = buf[5:5 + ln]
                buf = buf[5 + ln:]
                pt = dec.decrypt(ct)
                payload = twn_stream.strip_padding(pt)
                if flag & 1:
                    if dec_z is None:
                        dec_z = zlib.decompressobj(15)
                    try:
                        payload = dec_z.decompress(payload)
                    except zlib.error as ze:
                        zlib_err_count += 1
                        if zlib_err_count <= 5:
                            log(f"[{tag}] [C2S-ZLIB-ERR] #{zlib_err_count}: {ze}")
                        payload = b""
                for mid, body in _parse_c2s_messages(payload):
                    c2s_count[0] += 1
                    if mid not in c2s_seen:
                        c2s_seen.append(mid)
                        log(f"[{tag}] [C2S] 0x{mid:08x} (len={len(body)}, +{time.time() - t_conn:.2f}s)")
                    if mid == 0x06A9613B:
                        rpc = rpc_codec.parse(body)
                        if rpc.ok:
                            handle_c2s_rpc(rpc, body)
                        else:
                            rpc_bad_count += 1
                            if rpc_bad_count <= 5:
                                log(f"[{tag}] [C2S-RPC-BAD] #{rpc_bad_count} err={rpc.error} head={body[:24].hex()}")
    except Exception as e:
        log(f"[{tag}] [C3-SYNTH] 主连接异常: {e}")
    finally:
        stop_event.set()
        cn_gate_ev.set()
        aux_ready_ev.set()
        try:
            if mp_registered[0]:
                with ONLINE_WORLD_PLAYERS_LOCK:
                    ONLINE_WORLD_PLAYERS.get(int(server_port), {}).pop(int(player_state["lp_eid"]), None)
        except Exception:
            pass
        try:
            with state_lock:
                mgr.save_player_pos(player_state["x"], player_state["y"], player_state["z"])
                rem_ganda = [(gk[0], gk[1], gk[2], 0, 0, 15) for gk in mgr._mount_temp_blocks.keys()]
                mgr._mount_temp_blocks.clear()
            if rem_ganda:
                world_terrain.apply_world_voxels(server_port, peer_ip, rem_ganda)
        except Exception:
            pass
        writer.close()


def _selftest():
    # Verify exact wire parity for SetEffectivePrivilegeLevel, SetVelocity, SetRotationLocal
    b_priv = build_set_privilege_rpc(0x99E05, bytes.fromhex("00c801"))
    exp_priv = bytes.fromhex("0385bc260e0300c801161a53657445666665637469766550726976696c6567654c6576656c0f")
    assert b_priv == exp_priv, f"{b_priv.hex()} != {exp_priv.hex()}"

    # Test SetVelocity roundtrip on captured sender 30283 (cb ec 01)
    vx, vy, vz = struct.unpack("<fff", bytes.fromhex("9fdf203f539f874020850fc1"))
    b_vel = build_set_velocity_rpc(30283, vx, vy, vz)
    exp_vel = bytes.fromhex("03cbec010e0d0e9fdf203f539f874020850fc1160b53657456656c6f6369747923170f")
    assert b_vel == exp_vel, f"{b_vel.hex()} != {exp_vel.hex()}"

    # Test SetRotationLocal roundtrip
    q = struct.unpack("<ffff", bytes.fromhex("00000000c7f97e3f000000000306b73d"))
    b_rot = build_set_rotation_rpc(30283, *q)
    exp_rot = bytes.fromhex("03cbec010e111200000000c7f97e3f000000000306b73d1610536574526f746174696f6e4c6f63616c23170f")
    assert b_rot == exp_rot, f"{b_rot.hex()} != {exp_rot.hex()}"

    # Exact capture wire parity tests for Combat / Character / Store / Quest RPCs
    assert build_set_health_local_rpc(0x2D802, 412) == bytes.fromhex(
        "0382b00b0e09069c01000000000000160e5365744865616c74684c6f63616c210f"
    )
    assert build_set_combat_energy_local_rpc(0x40185, 61) == bytes.fromhex(
        "038583100e02007a1614536574436f6d626174456e657267794c6f63616c210f"
    )
    assert build_damage_received_rpc(0x1D03C, 56944, crit=False) == bytes.fromhex(
        "03bca0070e1600000670de0000000000000670de0000000000000000160e44616d6167655265636569766564210f"
    )
    assert build_on_damage_dealt_rpc(0x40185, 415359, 1) == bytes.fromhex(
        "038583100e12067f56060000000000060100000000000000160d4f6e44616d6167654465616c74210f"
    )
    assert build_queue_combat_text_rpc(630277, 589839, 52486, crit=False) == bytes.fromhex(
        "0385bc260e1d06059e090000000000060f000900000000000606cd0000000000000002160f5175657565436f6d6261745465787423b4020f"
    )
    assert build_grant_experience_rpc(0x40185, 6) == bytes.fromhex(
        "038583100e02000c160f4772616e74457870657269656e6365230a0f"
    )
    assert build_apply_level_up_effects_rpc(0x2D802, level=4) == bytes.fromhex(
        "0382b00b0e040008020016134170706c794c6576656c557045666665637473230a0f"
    )
    assert b"\x00\x06\x02\x00" in build_apply_level_up_effects_rpc(0x2D802, level=3)
    assert build_cooldown_complete_rpc(0x33559, "ability_dodge") == bytes.fromhex(
        "03d9ea0c0e13080d6162696c6974795f646f646765080008001610436f6f6c646f776e436f6d706c6574652389010f"
    )
    assert build_detach_part_rpc(0x764D, "AP_muzzle_L") == bytes.fromhex(
        "03cdec010e0f080b41505f6d757a7a6c655f4c0800160a4465746163685061727423d9010f"
    )
    assert build_receive_effect_reset_rpc(0x33559, 0x34148) == bytes.fromhex(
        "03d9ea0c0e240648410300000000000813526573657441637469766174696f6e54696d650090020801001610526563656976654566666563745250432381010f"
    )
    assert build_teleport_to_rpc(0x40185, -1351.5, 89.0, -29.5) == bytes.fromhex(
        "038583100e120e00f0a8c40000b2420000ecc10a00000000160a54656c65706f7274546f0f"
    )
    assert build_on_completed_objective_rpc(0x40185, "craftBombs") == bytes.fromhex(
        "038583100e0c080a6372616674426f6d627316144f6e436f6d706c657465644f626a656374697665239d020f"
    )
    assert build_quest_rewards_granted_rpc(0x5E043, -1373.5, 89.0, -30.5) == bytes.fromhex(
        "03c3c0170e0d0e00b0abc40000b2420000f4c116135175657374526577617264734772616e74656423600f"
    )
    assert build_on_queued_text_item_rpc(0x33559, "$prefabs_item_crafting_warpseed_item_name", 200) == bytes.fromhex(
        "03d9ea0c0e4508433eae0100040000182924707265666162735f6974656d5f6372616674696e675f77617270736565645f6974656d5f6e616d6520900334000000004000580060001e081e160c4f6e5175657565645465787423540f"
    )
    assert build_handle_payment_methods_rpc(0x33559) == bytes.fromhex(
        "03d9ea0c0e0708053e2e00081e161448616e646c655061796d656e744d6574686f647323530f"
    )
    assert build_on_login_bonus_rpc(0x33559) == bytes.fromhex(
        "03d9ea0c0e00160c4f6e4c6f67696e426f6e7573236d0f"
    )
    assert build_play_claim_effect_rpc(0x3605B) == bytes.fromhex(
        "03dbc00d0e00160f506c6179436c61696d45666665637423490f"
    )
    assert rewrite_rpc_sender(build_handle_payment_methods_rpc(0x33559), 0x99E05)[:5] == bytes.fromhex("0385bc260e")

    # Test mask parsers & store loading
    store = get_template_store()
    assert len(store.build_service_msgs()) == 26
    assert len(store.build_chunk_presence_grid_msg(448.5, -575.5)) > 100

    import world_terrain as wt
    dmg_rpc = bytes.fromhex(
        "03848d0c0e30067fb0030000000000080c44616d616765426c6f636b73008a01060200000000000000080b16020110ec019c01d502001618526563656976654974656d52504346726f6d436c69656e7423ca010f"
    )
    confirm_rpc = bytes.fromhex(
        "03848d0c0e38067fb00300000000000817436f6e6669726d426c6f636b4465737472756374696f6e008a01060200000000000000080810ea019c01cf02001618526563656976654974656d52504346726f6d436c69656e7423ca010f"
    )
    if world_state.comp40_is_intl():
        assert b"SetCombatEnergyLocal" in build_set_energy_local_rpc(0x40185, 61)
    else:
        assert build_set_energy_local_rpc(0x40185, 61) == bytes.fromhex(
            "038583100e02007a160e536574456e657267794c6f63616c210f"
        )
    assert build_handle_deals_expirations_rpc(0x40185, ["DEAL_FLASH_GEM_01"]).endswith(b"\x16\x16HandleDealsExpirations#S\x0f")
    assert b"OnPlayerResurrect" in build_on_player_resurrect_rpc(0x40185)
    assert build_on_class_change_complete_rpc(0x40185) == bytes.fromhex(
        "038583100e0016154f6e436c6173734368616e6765436f6d706c657465230a0f"
    )
    assert build_on_fuel_changed_rpc(30283, 22.0, 23.0) == bytes.fromhex(
        "03cbec010e0c02030a0000b0410a0000b841160d4f6e4675656c4368616e67656423e6010f"
    )
    assert rpc_codec.parse(build_set_client_mounted_rpc(0x40185, True)).name == "SetClientMounted"
    assert rpc_codec.parse(build_enable_wings_movement_rpc(0x40185, True)).name == "EnableWingsMovement"
    assert rpc_codec.parse(build_use_item_in_slot_rpc(0x30BC, 0)).arg_block == b"\x02\x00"
    assert rpc_codec.parse(build_use_item_in_slot_rpc(0x30BC, 1)).arg_block == b"\x02\x01"
    assert rpc_codec.parse(build_use_item_in_slot_rpc(0x30BC, 2)).arg_block == b"\x02\x02"
    conf_p = rpc_codec.parse(build_confirm_rpc(0x40185, 2477.5))
    assert conf_p.name == "Confirm" and conf_p.args == [(rpc_codec.TAG_DOUBLE, 2477.5)]
    ping_p = rpc_codec.parse(build_ping_rpc(0x40185, 111.5, 222.25))
    assert ping_p.name == "Ping" and ping_p.args == [(rpc_codec.TAG_DOUBLE, 111.5), (rpc_codec.TAG_DOUBLE, 222.25)]
    fping_p = rpc_codec.parse(build_finish_ping_rpc(0x40185, 111.5, 222.25))
    assert fping_p.name == "FinishPing" and fping_p.args == [(rpc_codec.TAG_DOUBLE, 111.5), (rpc_codec.TAG_DOUBLE, 222.25)]
    empty_book = build_empty_product_book_rpc(0x40185, "WELCOME")
    assert rpc_codec.parse(empty_book).name == "HandleProductBookResponse"
    assert bytes.fromhex("be012e0008be022e00081e") in empty_book
    assert wt.handle_client_block_rpc(37998, "127.0.0.1", dmg_rpc, sender_eid=1001) == ("DamageBlocks", 1, 1)
    assert wt.handle_client_block_rpc(37998, "127.0.0.1", confirm_rpc, sender_eid=1001) == ("ConfirmBlockDestruction", 1, 2)
    print("PRIMARY SYNTH SELFTEST PASS: exact byte-for-byte wire parity across 20+ S2C RPG/Store/Quest/Combat/Class/Wings/Mount RPCs!")


if __name__ == "__main__":
    _selftest()
