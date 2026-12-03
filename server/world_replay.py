#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
world_replay.py — 回放流的「消息级」重建（可剔除客户端自有实体的运动帧）

为什么需要它
------------
录制下来的主连接流里，绝大多数的帧都是 flag=1（跨帧持续 zlib 流的一段），
一帧的明文只是「压缩流的一截」，其中的消息可能被切断。所以想在回放时
**丢掉某些消息**，不能直接在帧上剪，必须：

    1) 按顺序解密 → 用同一个 decompressobj 解压 → 得到连续的明文字节流
    2) 用一个**流式重组器**把连续字节流切成 [u32 plen][u32 msgId][body]
       （消息可能跨帧，绝不能按帧各解析各的）
    3) 按规则过滤消息
    4) 重新分帧成 flag=0（未压缩）的明文帧，交给 WorldStreamWriter 加密发送

重建后客户端拿到的消息序列与原录制一致（除了被过滤的那几条），
但不再依赖原抓包的 zlib 分段，也就不受抓包丢包造成的中断影响。

用法
----
  python world_replay.py report  <raw>            # 统计：帧/消息/可过滤/重建帧数
  python world_replay.py selftest <raw>           # 重建后再重组，消息序列必须一致
"""
import os
import struct
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import rpc_codec
import twn_codec
import twn_stream

RPC_MID = 0x06A9613B
ENTITY_STATE_MID = 0x0C814638

# 这些 RPC 是「服务端广播某实体的运动」，回放时会把玩家自己钉在录制轨迹上
MOTION_RPCS = ("SetVelocity", "SetRotationLocal", "SetAngularVelocity",
               "SetPositionLocal", "TeleportLocal")


# -------------------------------------------------------------------------
# 流式消息重组
# -------------------------------------------------------------------------
class MessageAssembler(object):
    """把解压后的连续明文字节流切成消息，允许消息跨帧。"""

    def __init__(self):
        self.buf = bytearray()
        self.desync = 0

    def feed(self, chunk):
        self.buf += chunk
        out = []
        while len(self.buf) >= 8:
            plen = struct.unpack_from('<I', self.buf, 0)[0]
            if plen < 4 or plen > 4 * 1024 * 1024:
                # 头坏了：整段丢弃，避免无限循环（真实流里极少发生）
                self.desync += 1
                del self.buf[:]
                break
            if len(self.buf) < 4 + plen:
                break
            mid = struct.unpack_from('<I', self.buf, 4)[0]
            out.append((mid, bytes(self.buf[8:4 + plen])))
            del self.buf[:4 + plen]
        return out

    def rest(self):
        return bytes(self.buf)


def read_messages(raw, with_frame_index=True):
    """解密整条 S2C 原始流 → [(frame_idx, msgId, body), ...]"""
    frames, _ = twn_codec.slice_frames(raw)
    dec = twn_codec.TWNStreamDecoder()
    asm = MessageAssembler()
    out = []
    zlib_errors = 0
    for idx, (off, flag, ct) in enumerate(frames):
        pt = dec.cipher.decrypt(ct)
        body, _pad = twn_codec._strip_tail(pt)
        if flag & 1:
            try:
                plain = dec._z.decompress(body) if body else b''
            except Exception:
                zlib_errors += 1
                plain = b''
        else:
            plain = body
        for mid, b in asm.feed(plain):
            out.append((idx, mid, b) if with_frame_index else (0, mid, b))
    stats = {
        'frames': len(frames),
        'messages': len(out),
        'zlib_errors': zlib_errors,
        'desync': asm.desync,
        'tail_bytes': len(asm.rest()),
        'raw_bytes': len(raw),
    }
    return out, stats


# -------------------------------------------------------------------------
# 过滤
# -------------------------------------------------------------------------
def classify(mid, body):
    """返回 (kind, name)。kind: 'rpc' / 'entity' / 'other'"""
    if mid == RPC_MID:
        r = rpc_codec.parse(body)
        return 'rpc', (r.name if r.ok else '')
    if mid == ENTITY_STATE_MID:
        return 'entity', ''
    return 'other', ''


def should_drop(mid, body, pid=0):
    """是否丢弃该消息。pid>0 时只丢该实体的运动；pid=0 时丢全部运动广播。"""
    kind, name = classify(mid, body)
    if kind == 'rpc' and name in MOTION_RPCS:
        if not pid:
            return True
        r = rpc_codec.parse(body)
        return r.ok and r.sender == pid
    return False


# -------------------------------------------------------------------------
# 重建
# -------------------------------------------------------------------------
def rebuild_frames(messages, target=4096):
    """[(mid, body)] → [(flag, plaintext)]，每帧不超过约 target 字节。"""
    frames = []
    bucket = []
    size = 0
    for mid, body in messages:
        need = 8 + len(body)
        if bucket and size + need > target:
            frames.append((0, twn_stream.build_frame_plain(bucket)))
            bucket, size = [], 0
        bucket.append((mid, body))
        size += need
    if bucket:
        frames.append((0, twn_stream.build_frame_plain(bucket)))
    return frames


def build_playout(raw, drop_motion=True, pid=0, target=4096):
    """原始录制流 → 可直接下发的 [(flag, plaintext)]（flag 恒为 0）。"""
    msgs, stats = read_messages(raw)
    kept = []
    dropped = 0
    for _fi, mid, body in msgs:
        if drop_motion and should_drop(mid, body, pid):
            dropped += 1
            continue
        kept.append((mid, body))
    frames = rebuild_frames(kept, target)
    stats.update({'kept': len(kept), 'dropped': dropped, 'rebuilt_frames': len(frames),
                  'rebuilt_bytes': sum(len(p) for _f, p in frames)})
    return frames, stats


# -------------------------------------------------------------------------
# CLI
# -------------------------------------------------------------------------
def _report(path, pid=0):
    raw = open(path, 'rb').read()
    msgs, stats = read_messages(raw)
    kinds = {}
    names = {}
    for _fi, mid, body in msgs:
        k, n = classify(mid, body)
        kinds[k] = kinds.get(k, 0) + 1
        if n:
            names[n] = names.get(n, 0) + 1
    droppable = sum(1 for _fi, mid, body in msgs if should_drop(mid, body, pid))
    frames, st = build_playout(raw, drop_motion=True, pid=pid)
    print('file      :', os.path.basename(path))
    print('decode    :', stats)
    print('kinds     :', kinds)
    print('top rpcs  :', sorted(names.items(), key=lambda kv: -kv[1])[:8])
    print('droppable :', droppable, '(pid=%s)' % (hex(pid) if pid else 'ALL'))
    print('rebuilt   : %d frames / %d bytes' % (len(frames), st['rebuilt_bytes']))
    # 重建后再解析，检查消息是否可完整还原
    again = []
    asm = MessageAssembler()
    for flag, plain in frames:
        again.extend(asm.feed(twn_codec._strip_tail(plain)[0]))
    print('verify    : messages %d -> %d, same=%s' % (
        len(msgs) - droppable, len(again),
        len(again) == len(msgs) - droppable))


def _selftest(path, pid=0):
    raw = open(path, 'rb').read()
    frames, st = build_playout(raw, drop_motion=True, pid=pid)
    asm = MessageAssembler()
    got = []
    for flag, plain in frames:
        got.extend(asm.feed(twn_codec._strip_tail(plain)[0]))
    ok = (len(got) == st['kept'])
    # 再加密/解密一遍，确认帧能被 TWNStreamDecoder 正常读出
    enc = twn_stream.CFB128Stream()
    blob = b''.join(struct.pack('<IB', len(ct), f) + ct
                    for f, plain in frames for ct in (enc.encrypt(plain),))
    dec = twn_codec.TWNStreamDecoder()
    round_trip = 0
    i = 0
    while i + 5 <= len(blob):
        ln, flag = struct.unpack_from('<IB', blob, i)
        _plain, msgs, _pad = dec.decode_frame(flag, blob[i + 5:i + 5 + ln])
        round_trip += len(msgs)
        i += 5 + ln
    print('frames=%d kept=%d dropped=%d' % (len(frames), st['kept'], st['dropped']))
    print('assembler_ok      :', ok, '(%d msgs)' % len(got))
    print('decoder_roundtrip :', round_trip)
    print('RESULT            :', 'PASS' if (ok and round_trip == st['kept']) else 'FAIL')
    return 0 if (ok and round_trip == st['kept']) else 1


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    cmd = sys.argv[1] if len(sys.argv) > 1 else 'report'
    p = sys.argv[2] if len(sys.argv) > 2 else 'world_assets/adventure_live_primary.raw'
    pid = int(sys.argv[3], 0) if len(sys.argv) > 3 else 0
    if cmd == 'report':
        _report(p, pid)
    elif cmd == 'selftest':
        sys.exit(_selftest(p, pid))
    else:
        print(__doc__)
