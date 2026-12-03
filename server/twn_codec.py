#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""twn_codec.py — Trove TWN 协议编解码器（世界服/登录服通用）

2026-11-11 实测修正（推翻了 11-10「会话密钥」的结论）：

  TWN 帧 = [u32 len][u8 flag][len 字节 AES-128-CFB 密文]
    - KEY/IV 全局固定，每方向一条连续 CFB 流（不能每帧重置）
    - flag & 1 == 1 表示该帧的明文是「持续 zlib 流」的一段
      * zlib 流跨帧延续，必须复用同一个 decompressobj
      * 每帧以 Z_SYNC_FLUSH 结束（00 00 ff ff），不是独立 zlib 包
    - 明文尾部 padding：末字节 t = 填充长度（1..16）；填充全 0
      * t == 16 表示整帧都是填充（解码后为空）
    - 去 padding 后的明文 = 多条 [u32 plen][u32 msgId][body] 串联
      * plen = 4 + len(body)（含 msgId）
      * 一帧可含几十条消息，不能假设「一帧一条」

用法：
  python twn_codec.py decode <raw> [--limit N] [--json out.json]
  python twn_codec.py selftest <raw>
"""
import os
import sys
import json
import zlib
import struct
import argparse
import collections

from Crypto.Cipher import AES

KEY = bytes.fromhex('cbf2fc0534484d93ac55d48bed1c1f00')
IV = bytes.fromhex('9aa9eff54c9443e59eed553f1200c100')
HEADER = struct.Struct('<IB')


class Message:
    __slots__ = ('msg_id', 'body')

    def __init__(self, msg_id, body):
        self.msg_id = msg_id
        self.body = body

    @property
    def id_hex(self):
        return f'0x{self.msg_id:08x}'

    def ascii(self, limit=120):
        return ''.join(chr(c) if 32 <= c < 127 else '.' for c in self.body[:limit])

    def __repr__(self):
        return f'<Message {self.id_hex} {len(self.body)}B>'


def _strip_tail(pt):
    """去掉帧尾 padding，返回 (body, pad_len)"""
    if not pt:
        return pt, 0
    t = pt[-1]
    if 1 <= t <= 16:
        return pt[:-t], t
    return pt, 0


def _add_tail(payload):
    """补 padding 到 16 字节整数倍，末字节写填充长度"""
    t = (16 - len(payload) % 16) or 16
    return payload + b'\x00' * (t - 1) + bytes([t])


def parse_messages(plain):
    """解析 [u32 plen][u32 msgId][body] 串联。返回 (messages, consumed)"""
    msgs, i, n = [], 0, len(plain)
    while i + 8 <= n:
        plen = struct.unpack_from('<I', plain, i)[0]
        if plen < 4 or i + 4 + plen > n:
            break
        msg_id = struct.unpack_from('<I', plain, i + 4)[0]
        body = plain[i + 8:i + 4 + plen]
        msgs.append(Message(msg_id, body))
        i += 4 + plen
    return msgs, i


def build_message(msg_id, body=b''):
    return struct.pack('<II', 4 + len(body), msg_id) + body


def slice_frames(raw):
    """切分原始流为 [(offset, flag, ciphertext)]；遇到坏头停止"""
    frames, i, n = [], 0, len(raw)
    while i + 5 <= n:
        ln, flag = HEADER.unpack_from(raw, i)
        if ln == 0 or ln > 8 * 1024 * 1024 or i + 5 + ln > n:
            break
        frames.append((i, flag, raw[i + 5:i + 5 + ln]))
        i += 5 + ln
    return frames, i == n


class TWNStreamDecoder:
    """单向流解码器：CFB + 持续 zlib + padding + 消息链"""

    def __init__(self, key=KEY, iv=IV):
        self.cipher = AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128)
        self._z = zlib.decompressobj(15)
        self.zlib_errors = []

    def decode_frame(self, flag, ciphertext):
        """返回 (plain_bytes, messages, pad_len)。CFB 状态始终前进。"""
        pt = self.cipher.decrypt(ciphertext)
        body, pad = _strip_tail(pt)
        if flag & 1:
            try:
                out = self._z.decompress(body) if body else b''
            except zlib.error as exc:
                self.zlib_errors.append(str(exc))
                out = b''
        else:
            out = body
        msgs, _ = parse_messages(out)
        return out, msgs, pad


class TWNStreamEncoder:
    """单向流编码器：与客户端预期完全一致的 CFB + 持续 zlib + padding"""

    def __init__(self, key=KEY, iv=IV, level=6):
        self.cipher = AES.new(key, AES.MODE_CFB, iv=iv, segment_size=128)
        self._z = zlib.compressobj(level, zlib.DEFLATED, 15)

    def encode_frame(self, plain, compressed=True):
        if compressed:
            payload = self._z.compress(plain) + self._z.flush(zlib.Z_SYNC_FLUSH)
            flag = 1
        else:
            payload = plain
            flag = 0
        padded = _add_tail(payload)
        ct = self.cipher.encrypt(padded)
        return HEADER.pack(len(ct), flag) + ct


def decode_raw(raw, key=KEY, iv=IV, with_frames=True):
    """解码整条原始流，返回 dict（frames / messages / errors / plain）"""
    frames, complete = slice_frames(raw)
    dec = TWNStreamDecoder(key, iv)
    out_frames = []
    all_msgs = []
    plain_total = 0
    for idx, (off, flag, ct) in enumerate(frames):
        plain, msgs, pad = dec.decode_frame(flag, ct)
        plain_total += len(plain)
        all_msgs.extend(msgs)
        if with_frames:
            out_frames.append({'i': idx, 'offset': off, 'flag': flag,
                               'cipher_len': len(ct), 'plain_len': len(plain),
                               'pad': pad, 'n_msgs': len(msgs),
                               'msg_ids': [m.id_hex for m in msgs]})
    return {
        'frames_total': len(frames),
        'complete': complete,
        'plain_bytes': plain_total,
        'messages': all_msgs,
        'msg_count': len(all_msgs),
        'zlib_errors': len(dec.zlib_errors),
        'zlib_error_samples': dec.zlib_errors[:5],
        'frame_info': out_frames,
    }


def encode_raw(decoded, key=KEY, iv=IV, level=6):
    """把 decode_raw 的结果（或 [(flag, plain)] 列表）重新编码成原始流"""
    enc = TWNStreamEncoder(key, iv, level)
    chunks = []
    if isinstance(decoded, dict):
        # 需要每帧明文，decode_raw 默认没存；这里要求调用方传 frames_plain
        raise ValueError('encode_raw 需要 [(compressed_flag, plain_bytes)] 列表')
    for compressed, plain in decoded:
        chunks.append(enc.encode_frame(plain, bool(compressed)))
    return b''.join(chunks)


def decode_to_plain_frames(raw, key=KEY, iv=IV):
    """返回 [(compressed_flag, plain_bytes)]，用于往返测试/流重建"""
    frames, _ = slice_frames(raw)
    dec = TWNStreamDecoder(key, iv)
    out = []
    for _, flag, ct in frames:
        plain, _, _ = dec.decode_frame(flag, ct)
        out.append((bool(flag & 1), plain))
    return out, dec.zlib_errors


def summarize(decoded):
    counter = collections.Counter()
    sizes = collections.defaultdict(lambda: [0, 0, 0])  # count, total, max
    for m in decoded['messages']:
        counter[m.id_hex] += 1
        s = sizes[m.id_hex]
        s[0] += 1
        s[1] += len(m.body)
        s[2] = max(s[2], len(m.body))
    return [{'msgId': k, 'count': v, 'total_bytes': sizes[k][1],
             'avg_bytes': round(sizes[k][1] / v, 1), 'max_bytes': sizes[k][2]}
            for k, v in counter.most_common()]


def _cmd_decode(args):
    raw = open(args.raw, 'rb').read()
    result = decode_raw(raw)
    summary = summarize(result)
    print(f"frames={result['frames_total']} complete={result['complete']} "
          f"plain={result['plain_bytes']:,}B msgs={result['msg_count']} "
          f"zlib_errors={result['zlib_errors']}")
    for row in summary[:args.limit]:
        msgs = [m for m in result['messages'] if m.id_hex == row['msgId']][:1]
        sample = msgs[0].ascii(70) if msgs else ''
        print(f"  {row['msgId']}  n={row['count']:<6} avg={row['avg_bytes']:<8} "
              f"max={row['max_bytes']:<7} {sample}")
    if args.json:
        payload = {
            'file': os.path.basename(args.raw),
            'frames': result['frames_total'],
            'complete': result['complete'],
            'plain_bytes': result['plain_bytes'],
            'msg_count': result['msg_count'],
            'zlib_errors': result['zlib_errors'],
            'summary': summary,
        }
        json.dump(payload, open(args.json, 'w', encoding='utf-8'),
                  ensure_ascii=False, indent=1)
        print('WROTE', args.json)


def _cmd_selftest(args):
    raw = open(args.raw, 'rb').read()
    plain_frames, errs = decode_to_plain_frames(raw)
    rebuilt = encode_raw(plain_frames)
    plain2, errs2 = decode_to_plain_frames(rebuilt)
    same = len(plain_frames) == len(plain2) and all(
        a[0] == b[0] and a[1] == b[1] for a, b in zip(plain_frames, plain2))
    total = sum(len(p) for _, p in plain_frames)
    print(f"frames={len(plain_frames)} plain={total:,}B "
          f"rebuilt={len(rebuilt):,}B roundtrip={'OK' if same else 'MISMATCH'} "
          f"zlib_errors={len(errs)}/{len(errs2)}")
    if not same:
        for i, (a, b) in enumerate(zip(plain_frames, plain2)):
            if a[1] != b[1]:
                print(f'  first diff at frame {i}: {len(a[1])}B vs {len(b[1])}B')
                break
        sys.exit(1)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Trove TWN codec')
    sub = parser.add_subparsers(dest='cmd', required=True)
    p_dec = sub.add_parser('decode')
    p_dec.add_argument('raw')
    p_dec.add_argument('--limit', type=int, default=20)
    p_dec.add_argument('--json')
    p_dec.set_defaults(func=_cmd_decode)
    p_self = sub.add_parser('selftest')
    p_self.add_argument('raw')
    p_self.set_defaults(func=_cmd_selftest)
    args = parser.parse_args(argv)
    args.func(args)


if __name__ == '__main__':
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    main()
