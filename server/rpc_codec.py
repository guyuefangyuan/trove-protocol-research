#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
rpc_codec.py — Trove 世界服 RPC 消息（msgId 0x06a9613b）编解码

实测格式（113,251 条消息 100% 校验通过）
------------------------------------------------------
  body = [0x03][实体ID(通常 4 字节)][u8 参数区长度][参数区]
         [0x16][u8 方法名长度][方法名]
         [可选: 0x23 <varint 方法签名> 或 0x21]
         [0x0f]

  服务端下行的高频移动 RPC 还有一种「紧凑型」：省略长度字节与类型标签，
  参数直接跟裸浮点（占全部 S2C RPC 的约 21%），parse() 两种都能认。

  * 参数区是一串"类型标签 + 值"：
      0x0a = float(4B)   0x0c = double(8B)   0x06 = int64(8B)
      0x08 = string(u8 len + bytes)          0x02 = 容器标记
      0x0e = Vector3(3×float)                0x12 = Quaternion(4×float)
  * 0x23 <varint> 是随方法固定的小整数（同方法每次都相同），原样照抄即可。
  * 无参数方法没有 0x23 段，直接在方法名后接 0x0f。

用途
----
1. 解析客户端上行，拿到 BeginOrQueueInteraction 的目标实体 ID；
2. 生成服务端下行 RPC，插进 S2C 流（配合 twn_stream.WorldStreamWriter.inject）。
"""
import re
import struct

RPC_MSG_ID = 0x06a9613b

TAG_FLOAT = 0x0a
TAG_DOUBLE = 0x0c
TAG_INT64 = 0x06
TAG_STRING = 0x08
TAG_VECTOR3 = 0x0e
TAG_QUAT = 0x12
TAG_CONTAINER = 0x02
TAG_NULL = 0x00
TAG_NAME = 0x16
TAG_SIG = 0x23
TAG_SIG2 = 0x21
TAG_END = 0x0f


class Rpc(object):
    __slots__ = ('sender', 'args', 'name', 'sig', 'raw', 'ok', 'mode', 'arg_block')

    def __init__(self, sender, args, name, sig, raw, ok=True, mode='typed', arg_block=b''):
        self.sender = sender
        self.args = args
        self.name = name
        self.sig = sig
        self.raw = raw
        self.ok = ok
        self.mode = mode
        self.arg_block = arg_block

    def __repr__(self):
        return f"<Rpc {self.name} sender=0x{self.sender:08x} args={self.args!r} sig={self.sig} mode={self.mode}>"


def _read_varint(buf, i):
    val = 0
    shift = 0
    while i < len(buf):
        b = buf[i]
        i += 1
        val |= (b & 0x7f) << shift
        if not b & 0x80:
            return val, i
        shift += 7
        if shift > 28:
            break
    return None, i


def _write_varint(val):
    out = bytearray()
    while True:
        b = val & 0x7f
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def parse_args(buf):
    """把参数区解析成 [(tag, value), ...]；遇到不认识的标签就停下并返回原始剩余。"""
    out = []
    i = 0
    n = len(buf)
    while i < n:
        tag = buf[i]
        i += 1
        if tag == TAG_FLOAT and i + 4 <= n:
            out.append((tag, struct.unpack_from('<f', buf, i)[0])); i += 4
        elif tag == TAG_DOUBLE and i + 8 <= n:
            out.append((tag, struct.unpack_from('<d', buf, i)[0])); i += 8
        elif tag == TAG_INT64 and i + 8 <= n:
            out.append((tag, struct.unpack_from('<Q', buf, i)[0])); i += 8
        elif tag == TAG_VECTOR3 and i + 12 <= n:
            out.append((tag, struct.unpack_from('<fff', buf, i))); i += 12
        elif tag == TAG_QUAT and i + 16 <= n:
            out.append((tag, struct.unpack_from('<ffff', buf, i))); i += 16
        elif tag == TAG_STRING and i < n:
            ln, i = _read_varint(buf, i)
            if ln is None or i + ln > n:
                out.append(('?', buf[i - 1:]))
                break
            out.append((tag, buf[i:i + ln])); i += ln
        elif tag == 0x04 and i < n:
            ln, i = _read_varint(buf, i)
            if ln is None or i + ln > n:
                out.append(('?', buf[i - 1:]))
                break
            out.append((TAG_STRING, buf[i:i + ln])); i += ln
        elif tag == 0x00 and i < n:
            val, i = _read_varint(buf, i)
            if val is None:
                out.append((tag, None))
            else:
                out.append((tag, (val >> 1) ^ -(val & 1)))
        elif tag == 0x01 and i < n:
            val, i = _read_varint(buf, i)
            if val is None:
                out.append((tag, None))
            else:
                out.append((tag, bool((val >> 1) ^ -(val & 1))))
        elif tag in (TAG_CONTAINER, TAG_NULL):
            out.append((tag, None))
        else:
            out.append(('?', buf[i - 1:]))
            break
    return out


NAME_RE = re.compile(rb'\x16(?P<ln>[\x01-\x40])(?P<name>[A-Za-z_][A-Za-z0-9_]{2,40})')


def _find_name(body, start):
    """从 start 起找 [0x16][len][name]，返回 (pos, name, name_end) 或 None。"""
    for mm in NAME_RE.finditer(body, start):
        if mm.group('ln')[0] == len(mm.group('name')):
            return mm.start(), mm.group('name').decode('ascii'), mm.end()
    return None


def parse(body):
    """解析 RPC body，兼容两种头部：

    标准型(typed):   [03][u32 id][u8 参数长度][带类型标签的参数][16 name][23 sig][0f]
    紧凑型(compact): [03][u32 id][无类型标签的裸参数][16 name][23 sig][0f]
                     —— 服务端下行的高频移动 RPC 用这种写法，约占 21%
    """
    if len(body) < 8 or body[0] != 0x03:
        return Rpc(0, [], '', None, body, ok=False)

    sender = struct.unpack_from('<I', body, 1)[0]

    # —— 标准型优先解码 TWN [03][uleb sender][0e][varint blen][args][16 name]...
    vsnd, vi = _read_varint(body, 1)
    if vsnd is not None and vi + 1 < len(body) and body[vi] == 0x0E:
        blen, ni = _read_varint(body, vi + 1)
        if blen is not None and ni + blen < len(body):
            pos = ni + blen
            hit = _find_name(body, pos)
            if hit and hit[0] == pos:
                ab = body[ni:pos]
                r = _finish(vsnd, parse_args(ab), hit[1], body, hit[2], 'typed')
                r.arg_block = ab
                return r

    # —— 兼容兜底：实体 ID + 参数区长度（小消息 1 字节，大消息是 varint）
    for idlen in (4, 3, 2, 1):
        i = 1 + idlen
        if i >= len(body):
            continue
        blen, ni = _read_varint(body, i)
        if blen is None or ni + blen >= len(body):
            continue
        pos = ni + blen
        hit = _find_name(body, pos)
        if hit and hit[0] == pos:
            snd = int.from_bytes(body[1:1 + idlen], 'little')
            ab = body[ni:pos]
            r = _finish(snd, parse_args(ab), hit[1], body, hit[2], 'typed')
            r.arg_block = ab
            return r

    # —— 紧凑型：参数区无长度前缀、无类型标签
    hit = _find_name(body, 5)
    if hit:
        pos, name, end = hit
        ab = body[5:pos]
        r = _finish(sender, [('raw', ab)], name, body, end, 'compact')
        r.arg_block = ab
        return r

    return Rpc(sender, [], '', None, body, ok=False)


def _finish(sender, args, name, body, i, mode):
    sig = None
    if i < len(body) and body[i] == TAG_SIG:          # 0x23 + varint
        sig, i = _read_varint(body, i + 1)
    elif i < len(body) and body[i] == TAG_SIG2:       # 0x21 无载荷
        sig, i = 0, i + 1
    ok = (i < len(body) and body[i] == TAG_END and i + 1 == len(body))
    return Rpc(sender, args, name, sig, body, ok=ok, mode=mode)


def is_rpc(body):
    return len(body) >= 8 and body[0] == 0x03 and b'\x16' in body[:80]


def build(sender, name, arg_block=b'', sig=None):
    """按实测格式生成 RPC body。"""
    nb = name.encode('ascii')
    body = bytearray()
    body.append(0x03)
    body += struct.pack('<I', sender & 0xffffffff)
    body += _write_varint(len(arg_block))
    body += arg_block
    body.append(TAG_NAME)
    body.append(len(nb))
    body += nb
    if sig is not None:
        body.append(TAG_SIG)
        body += _write_varint(sig)
    body.append(TAG_END)
    return bytes(body)


# ---------------- 常用参数区构造 ----------------
def arg_u64(v):
    return bytes([TAG_INT64]) + struct.pack('<Q', v)


def arg_str(s):
    b = s.encode('ascii')
    return bytes([TAG_STRING, len(b)]) + b


# ---------------- 具体 RPC ----------------
def build_begin_interaction(sender, target_id):
    """服务端通知客户端：实体 target_id 进入交互状态（按 E 打开 NPC 界面）。"""
    return build(sender, 'BeginInteraction', arg_u64(target_id))


def build_end_interaction(sender):
    return build(sender, 'EndInteraction')


def build_begin_or_queue_interaction(sender, target, prefab='collections/mount/dragon_friend_03'):
    """客户端上行：按 E 请求与 target 交互（用于自测/压测，格式照抄真实抓包）。"""
    return build(sender, 'BeginOrQueueInteraction',
                 arg_u64(target) + arg_u64(1) + arg_str(prefab))


def build_set_health_local(sender, hp, max_hp):
    """本地玩家血量（客户端血条）。参数区 = 06 <u64>? 实测样例：09 06 <u64>，sig=33。"""
    return build(sender, 'SetHealthLocal', arg_u64(int(hp)), sig=33)


def build_grant_experience(sender):
    return build(sender, 'GrantExperience', b'\x02\x00', sig=10)


# ---------------- 客户端上行解析辅助 ----------------
def extract_target_id(rpc):
    """从 BeginOrQueueInteraction / EndOrQueueInteraction / Loot 的参数区取第一个 u64。"""
    for tag, val in rpc.args:
        if tag == TAG_INT64:
            return val
    return None


def product_book_name(rpc):
    """HandleProductBookResponse 的书名：参数是嵌套序列化块，块首为 08 <len> <NAME>。"""
    for tag, val in rpc.args:
        if tag == TAG_STRING and isinstance(val, (bytes, bytearray)) and val[:1] == b'\x08':
            i = 1
            ln, i = _read_varint(val, i)
            if ln and i + ln <= len(val):
                return val[i:i + ln].decode('ascii', 'replace')
    return None


def describe(rpc):
    if not rpc.ok:
        return f"<无法解析 {rpc.raw[:24].hex()}>"
    return f"{rpc.name}({rpc.args}) sig={rpc.sig}"


if __name__ == '__main__':
    import glob
    import twn_codec

    total = ok = 0
    bad = []
    for fn in glob.glob('world_assets/*_primary.raw') + glob.glob('world_assets_v4/*_C2S.raw'):
        d = twn_codec.decode_raw(open(fn, 'rb').read(), with_frames=False)
        for m in d['messages']:
            if m.id_hex != '0x06a9613b':
                continue
            total += 1
            r = parse(m.body)
            if r.ok:
                ok += 1
            elif len(bad) < 5:
                bad.append((fn.split('\\')[-1], m.body.hex()[:120]))
    print(f"RPC 解析: {ok}/{total} 通过 ({ok * 100.0 / max(total, 1):.2f}%)")
    for b in bad:
        print("  失败样例:", b)

    # 往返测试
    r = parse(build_begin_interaction(0x0e09a2f1, 124))
    print("构造 BeginInteraction:", r, "字体重建一致:",
          build(r.sender, r.name, bytes.fromhex('06') + struct.pack('<Q', 124), r.sig) ==
          build_begin_interaction(0x0e09a2f1, 124))
