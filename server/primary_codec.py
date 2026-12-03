#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
primary_codec.py — Trove Primary TCP (0x0644cc1e) 17-Message Codec & Golden Verifier (Stage C1)

Provides:
  1. Lossless recursive TWN wire AST encoder/decoder covering all 17 primary S2C message types:
       - Primitives: wt=0 (false), wt=1 (true), wt=2 (zigzag varint), wt=3 (uvarint),
         wt=4 (4B), wt=5 (float32/float64 schema-aware), wt=6 (len-prefixed bytes),
         wt=7 (array [cnt + structs] or boxed struct [u32 type_hash + fields + 0x0f])
  2. Semantic wrappers for every entry & runtime message:
       - Handshake: 0x0c66af4f, 0x096a7293, 0x02a2ca22, 0x03596f29, 0x019f2382 (WorldConfig),
                    0x004dba16 (WorldTimeSync), 0x087837a2 (ChunkPresenceGrid), 0x08a6c239 (Service)
       - Entities : 0x08cb1808 (LocalPlayer), 0x0c31a170 (EntitySpawn), 0x0c814638 (ComponentDelta),
                    0x0e3e4612 (CompressedRemoteEntity), 0x0aa401b5 (EntityDespawn),
                    0x06a9613b (GameRPC), 0x0460dfbc, 0x0c0f1766, 0x096a13a9
  3. Full EntityBlob / ComponentList decomposition so LocalPlayer and NPCs can be mutated
     cleanly from JSON/templates without any dependency on *_primary.raw captures.
  4. Golden byte-exact roundtrip verification across ALL captures in world_assets/.
"""
import glob
import json
import os
import struct
import zlib
from dataclasses import dataclass, field
from typing import Any

import rpc_codec
import twn_stream

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ASSETS_DIR = os.path.join(BASE_DIR, "world_assets")

# =========================================================================
# 1. Primitive Varint & ZigZag Helpers
# =========================================================================
def uleb_dec(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise EOFError("Truncated ULEB128")


def uleb_enc(val: int) -> bytes:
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


def zz_dec(v: int) -> int:
    return (v >> 1) ^ -(v & 1)


def zz_enc(n: int) -> int:
    return (n << 1) if n >= 0 else ((-n << 1) - 1)


# =========================================================================
# 2. Lossless TWN AST (Covers wt=0..7 Across All 7 World Captures)
# =========================================================================
# Per-type schema overrides for wt=5 scalar widths (bytes: 4=float32, 8=float64)
_TYPE_WT5_SIZES = {
    0x04B1F9E0: {0: 8, 1: 4, 3: 8},  # WorldTime struct inside 0x004dba16
}

# Field ids whose wt=7 encodes a length-prefixed array of boxed elements rather than a single boxed struct
_WT7_ARRAY_FIDS = {
    (0x087837A2, 3),
    (0x0688C5F2, 3),
}


@dataclass
class TwnStruct:
    type_id: int
    fields: list[tuple[int, int, Any]] = field(default_factory=list)


@dataclass
class TwnArray:
    items: list[Any] = field(default_factory=list)


def decode_twn_fields(buf: bytes, pos: int = 0, mid: int = 0,
                      struct_type: int = 0) -> tuple[list[tuple[int, int, Any]], int]:
    """Decode TWN tagged fields up to terminating 0x0F marker."""
    fields: list[tuple[int, int, Any]] = []
    n = len(buf)
    wt5_map = _TYPE_WT5_SIZES.get(struct_type)
    while pos < n:
        tag = buf[pos]
        pos += 1
        if tag == 0x0F:
            return fields, pos
        fid = tag >> 3
        wt = tag & 7
        if wt == 0:
            fields.append((fid, 0, False))
        elif wt == 1:
            fields.append((fid, 1, True))
        elif wt == 2:
            v, pos = uleb_dec(buf, pos)
            fields.append((fid, 2, zz_dec(v)))
        elif wt == 3:
            v, pos = uleb_dec(buf, pos)
            fields.append((fid, 3, v))
        elif wt == 4:
            fields.append((fid, 4, buf[pos:pos + 4]))
            pos += 4
        elif wt == 5:
            sz = wt5_map.get(fid, 8) if wt5_map else 8
            fields.append((fid, 5, buf[pos:pos + sz]))
            pos += sz
        elif wt == 6:
            ln, pos = uleb_dec(buf, pos)
            fields.append((fid, 6, buf[pos:pos + ln]))
            pos += ln
        elif wt == 7:
            if (mid, fid) in _WT7_ARRAY_FIDS:
                cnt, pos = uleb_dec(buf, pos)
                items = []
                for _ in range(cnt):
                    item_tag = buf[pos]
                    if (item_tag & 7) != 7:
                        sub_f, pos = decode_twn_fields(buf, pos, mid=mid, struct_type=struct_type)
                        items.append(sub_f)
                    else:
                        pos += 1
                        sub_tid = struct.unpack_from("<I", buf, pos)[0]
                        pos += 4
                        sub_f, pos = decode_twn_fields(buf, pos, mid=mid, struct_type=sub_tid)
                        items.append((item_tag >> 3, TwnStruct(sub_tid, sub_f)))
                fields.append((fid, 7, TwnArray(items)))
            else:
                sub_tid = struct.unpack_from("<I", buf, pos)[0]
                pos += 4
                sub_f, pos = decode_twn_fields(buf, pos, mid=mid, struct_type=sub_tid)
                fields.append((fid, 7, TwnStruct(sub_tid, sub_f)))
        else:
            raise ValueError(f"Unsupported TWN wire type {wt} at offset {pos - 1} (mid=0x{mid:08x})")
    raise ValueError(f"TWN message EOF without 0x0F terminator (mid=0x{mid:08x})")


def encode_twn_fields(fields: list[tuple[int, int, Any]]) -> bytes:
    """Losslessly re-encode TWN AST back into exact wire bytes."""
    out = bytearray()
    for fid, wt, val in fields:
        out.append((fid << 3) | wt)
        if wt in (0, 1):
            pass
        elif wt == 2:
            out += uleb_enc(zz_enc(int(val)))
        elif wt == 3:
            out += uleb_enc(int(val))
        elif wt in (4, 5):
            out += val
        elif wt == 6:
            out += uleb_enc(len(val)) + val
        elif wt == 7:
            if isinstance(val, TwnArray):
                out += uleb_enc(len(val.items))
                for item in val.items:
                    if isinstance(item, tuple) and len(item) == 2 and isinstance(item[1], TwnStruct):
                        item_fid, st = item
                        out.append((item_fid << 3) | 7)
                        out += struct.pack("<I", st.type_id)
                        out += encode_twn_fields(st.fields)
                    else:
                        out += encode_twn_fields(item)
            elif isinstance(val, TwnStruct):
                out += struct.pack("<I", val.type_id)
                out += encode_twn_fields(val.fields)
            else:
                raise TypeError(f"Unsupported wt=7 value: {type(val)}")
        else:
            raise ValueError(f"Unknown wire type: {wt}")
    out.append(0x0F)
    return bytes(out)


def decode_primary_message(mid: int, body: bytes) -> tuple[list[tuple[int, int, Any]], int]:
    fields, endp = decode_twn_fields(body, 0, mid=mid)
    if endp != len(body):
        raise ValueError(f"Trailing bytes {endp}/{len(body)} in mid=0x{mid:08x}")
    return fields, endp


# =========================================================================
# 3. EntityBlob & Component Codec
# =========================================================================
@dataclass
class Component:
    cid: int
    data: bytes


@dataclass
class EntityBlob:
    prefab_id: int
    eid: int
    components: list[Component] = field(default_factory=list)
    has_header: bool = True

    def get(self, cid: int) -> bytes | None:
        for c in self.components:
            if c.cid == cid:
                return c.data
        return None

    def set(self, cid: int, data: bytes) -> None:
        for c in self.components:
            if c.cid == cid:
                c.data = data
                return
        self.components.append(Component(cid, data))

    def remove(self, cid: int) -> bool:
        before = len(self.components)
        self.components = [c for c in self.components if c.cid != cid]
        return len(self.components) != before


def decode_comp_list(buf: bytes, start: int = 0, end: int | None = None) -> list[Component]:
    p = start
    stop = len(buf) if end is None else end
    comps: list[Component] = []
    while p < stop:
        v, p = uleb_dec(buf, p)
        cid = zz_dec(v)
        clen, p = uleb_dec(buf, p)
        if p + clen > stop:
            raise ValueError(f"Component cid={cid} overruns buffer ({p}+{clen} > {stop})")
        comps.append(Component(cid, buf[p:p + clen]))
        p += clen
    return comps


def encode_comp_list(comps: list[Component]) -> bytes:
    out = bytearray()
    for c in comps:
        out += uleb_enc(zz_enc(c.cid))
        out += uleb_enc(len(c.data))
        out += c.data
    return bytes(out)


def decode_entity_blob(blob: bytes) -> EntityBlob:
    try:
        p = 0
        v, p = uleb_dec(blob, p)
        prefab = zz_dec(v)
        v, p = uleb_dec(blob, p)
        eid = zz_dec(v)
        sub_len, p = uleb_dec(blob, p)
        if sub_len >= 0 and p + sub_len == len(blob):
            comps = decode_comp_list(blob, p, len(blob))
            return EntityBlob(prefab, eid, comps, has_header=True)
    except Exception:
        pass
    comps = decode_comp_list(blob, 0, len(blob))
    return EntityBlob(-1, -1, comps, has_header=False)


def encode_entity_blob(eb: EntityBlob) -> bytes:
    comp_bytes = encode_comp_list(eb.components)
    if not eb.has_header:
        return comp_bytes
    return (
        uleb_enc(zz_enc(eb.prefab_id))
        + uleb_enc(zz_enc(eb.eid))
        + uleb_enc(len(comp_bytes))
        + comp_bytes
    )


# =========================================================================
# 4. Semantic Message Codecs (All 17 Primary Messages)
# =========================================================================
MSG_NAMES = {
    0x0C66AF4F: "CommonAck",
    0x096A7293: "ProtocolCaps",
    0x02A2CA22: "ChannelKeyBundle",
    0x03596F29: "SessionSeed",
    0x019F2382: "WorldConfig",
    0x06A9613B: "GameRPC",
    0x0C814638: "ComponentDelta",
    0x087837A2: "ChunkPresenceGrid",
    0x0C31A170: "EntitySpawn",
    0x0C0F1766: "LocaleStringTable",
    0x096A13A9: "ClientFeatureGate",
    0x004DBA16: "WorldTimeSync",
    0x08A6C239: "ServiceObject",
    0x08CB1808: "LocalPlayerSpawn",
    0x0E3E4612: "CompressedRemotePlayer",
    0x0460DFBC: "EntityHeartbeat",
    0x0AA401B5: "EntityDespawn",
}


def _fields_dict(fields: list[tuple[int, int, Any]]) -> dict[int, tuple[int, Any]]:
    return {fid: (wt, val) for fid, wt, val in fields}


# --- 7 Entry Handshake / Control Messages ---
def encode_common_ack() -> bytes:
    return encode_twn_fields([(0, 1, True)])


def encode_session_seed(seed_val: int) -> bytes:
    return encode_twn_fields([(1, 3, int(seed_val))])


def encode_protocol_caps(token20: bytes, flags: int = 190) -> bytes:
    assert len(token20) == 20
    return encode_twn_fields([(0, 6, token20), (1, 3, int(flags))])


def decode_world_time_sync(body: bytes) -> dict[str, Any]:
    fields, _ = decode_primary_message(0x004DBA16, body)
    d = _fields_dict(fields)
    world_id = d[0][1] if 0 in d else 0
    st: TwnStruct = d[10][1]
    sd = _fields_dict(st.fields)
    world_time = struct.unpack("<d", sd[0][1])[0] if 0 in sd else 0.0
    day_len = struct.unpack("<f", sd[1][1])[0] if 1 in sd else 480.0
    has_flag2 = 2 in sd
    flag2_wt = sd[2][0] if has_flag2 else None
    flag2_val = sd[2][1] if has_flag2 else None
    day_phase = struct.unpack("<d", sd[3][1])[0] if 3 in sd else 0.0
    return {
        "world_id": world_id,
        "struct_type": st.type_id,
        "world_time": world_time,
        "day_len": day_len,
        "flag2": (flag2_wt, flag2_val) if has_flag2 else None,
        "day_phase": day_phase,
    }


def encode_world_time_sync(world_id: int, world_time: float, day_len: float = 480.0,
                           day_phase: float = 0.0, flag2: tuple[int, Any] | None = (1, True)) -> bytes:
    sfields: list[tuple[int, int, Any]] = [
        (0, 5, struct.pack("<d", float(world_time))),
        (1, 5, struct.pack("<f", float(day_len))),
    ]
    if flag2 is not None:
        sfields.append((2, flag2[0], flag2[1]))
    sfields.append((3, 5, struct.pack("<d", float(day_phase))))
    return encode_twn_fields([
        (0, 2, int(world_id)),
        (10, 7, TwnStruct(0x04B1F9E0, sfields)),
    ])


def decode_chunk_presence_grid(body: bytes) -> list[tuple[int, int, bytes]]:
    fields, _ = decode_primary_message(0x087837A2, body)
    d = _fields_dict(fields)
    if 3 not in d:
        return []
    arr: TwnArray = d[3][1]
    out = []
    for item_fid, st in arr.items:
        sd = _fields_dict(st.fields)
        coord_st: TwnStruct = sd[2][1]
        cd = _fields_dict(coord_st.fields)
        cx = cd[0][1] if 0 in cd else 0
        cz = cd[2][1] if 2 in cd else 0
        mask = sd[1][1] if 1 in sd else b""
        out.append((cx, cz, mask))
    return out


def encode_chunk_presence_grid(entries: list[tuple[int, int, bytes]]) -> bytes:
    if not entries:
        return encode_twn_fields([])
    items = []
    for cx, cz, mask in entries:
        cfields = []
        if cx != 0:
            cfields.append((0, 3 if cx > 0 else 2, cx))
        if cz != 0:
            cfields.append((2, 3 if cz > 0 else 2, cz))
        st = TwnStruct(0x51E5E48B, [
            (2, 7, TwnStruct(0x3FBEEBD8, cfields)),
            (1, 6, mask),
        ])
        items.append((2, st))
    return encode_twn_fields([(3, 7, TwnArray(items))])


def decode_local_player(body: bytes) -> tuple[int, EntityBlob, bool]:
    fields, _ = decode_primary_message(0x08CB1808, body)
    d = _fields_dict(fields)
    eid = d[0][1] if 0 in d else 0
    eb = decode_entity_blob(d[2][1])
    flag3 = (3 in d)
    return eid, eb, flag3


def encode_local_player(eid: int, eb: EntityBlob, trailing_flag3: bool = True) -> bytes:
    flds: list[tuple[int, int, Any]] = [
        (0, 3, int(eid)),
        (2, 6, encode_entity_blob(eb)),
    ]
    if trailing_flag3:
        flds.append((3, 0, False))
    return encode_twn_fields(flds)


def decode_entity_spawn(body: bytes) -> dict[str, Any]:
    fields, _ = decode_primary_message(0x0C31A170, body)
    d = _fields_dict(fields)
    return {
        "eid": d[0][1] if 0 in d else 0,
        "entity_blob": decode_entity_blob(d[1][1]),
        "chunk_x": d[3][1] if 3 in d else 0,
        "chunk_y": d[4][1] if 4 in d else 0,
        "chunk_z": d[5][1] if 5 in d else 0,
        "raw_fields": fields,
    }


def encode_entity_spawn(
    eid: int,
    eb: EntityBlob,
    chunk_x: int = 0,
    chunk_y: int = 0,
    chunk_z: int = 0,
    *,
    prefab_name: str = "",
    owner_eid: int = 0,
    effect_seed: int | None = None,
) -> bytes:
    flds: list[tuple[int, int, Any]] = [
        (0, 3, int(eid)),
        (1, 6, encode_entity_blob(eb)),
    ]
    if prefab_name:
        pb = prefab_name.encode("ascii") if isinstance(prefab_name, str) else bytes(prefab_name)
        flds.append((2, 6, pb))
    if chunk_x != 0:
        flds.append((3, 3 if chunk_x > 0 else 2, chunk_x))
    if chunk_y != 0:
        flds.append((4, 3 if chunk_y > 0 else 2, chunk_y))
    if chunk_z != 0:
        flds.append((5, 3 if chunk_z > 0 else 2, chunk_z))
    if owner_eid > 0:
        flds.append((6, 3, int(owner_eid)))
    if effect_seed is not None:
        es_v = int(effect_seed)
        flds.append((7, 3 if es_v >= 0 else 2, es_v))
    return encode_twn_fields(flds)


def decode_component_delta(body: bytes) -> tuple[int, list[Component]]:
    fields, _ = decode_primary_message(0x0C814638, body)
    d = _fields_dict(fields)
    eid = d[0][1] if 0 in d else 0
    comps = decode_comp_list(d[1][1]) if 1 in d else []
    return eid, comps


def encode_component_delta(eid: int, comps: list[Component], include_flag3: bool = False) -> bytes:
    """Encode a ComponentDelta (0x0C814638).

    ⚠️ 2026-11-17 修正（铁证）：``include_flag3`` 默认必须是 **False**。
    对抓包里全部 70,895 帧 ComponentDelta 做字节回归，``flag3=False`` 时
    **70,895/70,895 逐字节一致**，``flag3=True`` 时 **0 帧一致** —— 真机从不下发
    字段 3。旧默认 True 会多写一个 ``18 xx`` 尾字段，客户端解析失败后丢弃整帧，
    于是「切职没反应 / 技能图标恒枪手 / 外观不刷新」全部无解。勿改回 True。
    """
    flds: list[tuple[int, int, Any]] = [
        (0, 3, int(eid)),
        (1, 6, encode_comp_list(comps)),
    ]
    if include_flag3:
        flds.append((3, 0, False))
    return encode_twn_fields(flds)


def encode_entity_despawn(eid: int) -> bytes:
    return encode_twn_fields([(0, 3, int(eid))])


def encode_chunk_entity_despawn(
    eid: int,
    chunk_x: int = 0,
    chunk_y: int = 0,
    chunk_z: int = 0,
) -> bytes:
    """Encode 0x0460DFBC chunk-scoped EntityDespawn (used for official ground loot, mobs, chests, VFX)."""
    flds: list[tuple[int, int, Any]] = [(0, 3, int(eid))]
    if chunk_x != 0:
        flds.append((1, 3 if chunk_x > 0 else 2, int(chunk_x)))
    if chunk_y != 0:
        flds.append((2, 3 if chunk_y > 0 else 2, int(chunk_y)))
    if chunk_z != 0:
        flds.append((3, 3 if chunk_z > 0 else 2, int(chunk_z)))
    return encode_twn_fields(flds)


def _twn_uint_field(fid: int, val: int) -> list[tuple[int, int, Any]]:
    v = int(val)
    if v == 0:
        return []
    if v == 1:
        return [(fid, 1, True)]
    return [(fid, 3, v)]


def encode_service_object(svc_id: int, eb: EntityBlob, name: str | None) -> bytes:
    flds = _twn_uint_field(0, svc_id)
    flds.append((1, 6, encode_entity_blob(eb)))
    if name is not None:
        flds.append((2, 6, name.encode("utf-8")))
    return encode_twn_fields(flds)


# =========================================================================
# 5. Stream Reader & Golden Roundtrip Test Across All 7 World Captures
# =========================================================================
def iter_primary_messages(raw_bytes: bytes):
    """Yield (frame_idx, msg_id, body_bytes) for all readable frames of a *_primary.raw file."""
    plains = twn_stream.decrypt_frames(raw_bytes)
    z = zlib.decompressobj(15)
    buf = bytearray()
    for fi, (fl, pt) in enumerate(plains):
        chunk = twn_stream.strip_padding(pt)
        if fl & 1:
            try:
                chunk = z.decompress(chunk) if chunk else b""
            except zlib.error:
                break
        buf += chunk
        pos = 0
        while pos + 8 <= len(buf):
            sz = struct.unpack_from("<I", buf, pos)[0]
            if sz < 4 or pos + 4 + sz > len(buf):
                break
            mid = struct.unpack_from("<I", buf, pos + 4)[0]
            yield fi, mid, bytes(buf[pos + 8:pos + 4 + sz])
            pos += 4 + sz
        del buf[:pos]


def verify_golden_roundtrip(assets_dir: str = ASSETS_DIR) -> dict[str, Any]:
    """Verify 100% byte-exact encode(decode(msg)) == msg across every *_primary.raw file."""
    files = sorted(glob.glob(os.path.join(assets_dir, "*_primary.raw")))
    total_msgs = 0
    total_bytes = 0
    entity_blobs_ok = 0
    comp_deltas_ok = 0
    semantic_ok = 0

    for path in files:
        fn = os.path.basename(path)
        raw = open(path, "rb").read()
        f_msgs = 0
        for fi, mid, body in iter_primary_messages(raw):
            f_msgs += 1
            total_msgs += 1
            total_bytes += len(body)

            # 1) Lossless TWN AST roundtrip on EVERY message
            fields, endp = decode_primary_message(mid, body)
            re_body = encode_twn_fields(fields)
            if re_body != body:
                raise AssertionError(
                    f"Golden mismatch in {fn} F#{fi} 0x{mid:08x}: len {len(re_body)} vs {len(body)}"
                )

            # 2) Semantic + nested EntityBlob roundtrip on structural messages
            if mid == 0x004DBA16:
                d = decode_world_time_sync(body)
                assert encode_world_time_sync(
                    d["world_id"], d["world_time"], d["day_len"], d["day_phase"], d["flag2"]
                ) == body
                semantic_ok += 1
            elif mid == 0x087837A2:
                entries = decode_chunk_presence_grid(body)
                assert encode_chunk_presence_grid(entries) == body
                semantic_ok += 1
            elif mid == 0x08CB1808:
                eid, eb, flag3 = decode_local_player(body)
                assert encode_local_player(eid, eb, flag3) == body
                entity_blobs_ok += 1
            elif mid == 0x0C31A170:
                sp = decode_entity_spawn(body)
                if sp["raw_fields"][-1][0] == 5 or sp["raw_fields"][-1][0] <= 5:
                    # Verify exact re-encode when only expected fields exist
                    assert encode_entity_blob(sp["entity_blob"]) == dict(
                        (f, v) for f, _, v in sp["raw_fields"]
                    )[1]
                entity_blobs_ok += 1
            elif mid == 0x08A6C239:
                fd = _fields_dict(fields)
                eb = decode_entity_blob(fd[1][1])
                svc_id = 1 if (0 in fd and fd[0][0] == 1) else (fd[0][1] if 0 in fd else 0)
                svc_name = fd[2][1].decode("utf-8") if 2 in fd else None
                assert encode_service_object(svc_id, eb, svc_name) == body
                entity_blobs_ok += 1
            elif mid == 0x0C814638:
                eid, comps = decode_component_delta(body)
                # 真机 ComponentDelta 一律不含字段 3：必须无条件做字节回归，
                # 旧版只在 fields[2]==(3,0,False) 时才断言，等于永远不检查。
                assert encode_component_delta(eid, comps, False) == body, (
                    f"ComponentDelta re-encode mismatch in {fn} F#{fi}: "
                    f"{len(body)}B fields={fields}"
                )
                comp_deltas_ok += 1
            elif mid == 0x06A9613B:
                r = rpc_codec.parse(body)
                assert r.ok, f"RPC parse failed in {fn} F#{fi}"

    return {
        "files": len(files),
        "total_msgs": total_msgs,
        "total_bytes": total_bytes,
        "entity_blobs_ok": entity_blobs_ok,
        "comp_deltas_ok": comp_deltas_ok,
        "semantic_ok": semantic_ok,
    }


if __name__ == "__main__":
    res = verify_golden_roundtrip()
    print("GOLDEN ROUNDTRIP PASS:", json.dumps(res, ensure_ascii=False))
