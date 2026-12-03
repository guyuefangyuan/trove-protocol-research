#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
twn_stream.py — TWN 世界服 S2C 流式写入器（支持在回放流中插入新帧）

核心问题
--------
世界服的 S2C 是一条**连续的 AES-128-CFB 流**：每一帧的密文都依赖前一帧的密文
（CFB 的寄存器 = 上一段密文）。v22 的做法是把抓包里的原始密文帧逐帧 `sendall`，
所以一旦要在中间插入自己造的消息，后面所有录制帧的密文就全部错位、客户端解出乱码。

解决办法
--------
不要发密文，发**明文**：启动时把录制帧一次性解成 (flag, plaintext) 列表，
发送时用同一个 CFB 加密器现场加密。这样：
  * 不插入时，重新加密的字节与原始密文完全一致（本文件 selftest 验证）；
  * 插入新帧后，后续录制帧只需重新加密，客户端解出的明文保持不变。

协议回顾（已由 twn_codec.py 实测）
----------------------------------
  帧 = [u32 密文长度][u8 flag][密文]
  flag & 1 → 该帧明文是**跨帧连续 zlib 流**的一段
  明文 = 若干条 [u32 plen][u32 msgId][body] 串联 + 尾部填充
  填充：明文最后一字节 = 填充长度（1..16），先剥掉再解析消息
"""
import select
import socket
import struct
import threading
import time
from collections import deque

from Crypto.Cipher import AES

KEY = bytes.fromhex("cbf2fc0534484d93ac55d48bed1c1f00")
IV = bytes.fromhex("9aa9eff54c9443e59eed553f1200c100")

MAX_FRAME = 4 * 1024 * 1024


# =========================================================================
# 1. 可续写的 CFB-128 流
# =========================================================================
class CFB128Stream:
    """AES-128-CFB(segment_size=128) 的流式实现。

    与 pycryptodome 的 CFB 对象不同，本类允许「先 decrypt 录制密文推进状态，
    再 encrypt 自己的明文」，这正是往回放流里插帧所必需的能力。
    """

    def __init__(self, key=KEY, iv=IV):
        self._ecb = AES.new(key, AES.MODE_ECB)
        self._reg = bytes(iv)
        self._ks = b''      # 当前分组尚未用完的密钥流
        self._buf = b''     # 当前分组已消耗的密文字节（满 16 即滚动寄存器）

    def _process(self, data, decrypt):
        out = bytearray()
        i = 0
        n = len(data)
        while i < n:
            if not self._ks:
                self._ks = self._ecb.encrypt(self._reg)
            off = len(self._buf)
            take = min(16 - off, n - i)
            seg = data[i:i + take]
            # CFB：密文 = 明文 XOR 密钥流；解密与加密是同一个 XOR
            xored = bytes(a ^ b for a, b in zip(seg, self._ks[off:off + take]))
            if decrypt:
                self._buf += seg          # 寄存器吃密文
                out += xored              # 输出明文
            else:
                self._buf += xored        # 寄存器吃刚生成的密文
                out += xored
            i += take
            if len(self._buf) == 16:
                self._reg = self._buf
                self._buf = b''
                self._ks = b''
        return bytes(out)

    def decrypt(self, ct):
        return self._process(ct, True)

    def encrypt(self, pt):
        return self._process(pt, False)


# =========================================================================
# 2. 帧 / 消息编解码
# =========================================================================
def split_raw_frames(raw):
    """把 .raw 切成 [(flag, ciphertext), ...]"""
    out = []
    i, n = 0, len(raw)
    while i + 5 <= n:
        ln, flag = struct.unpack_from('<IB', raw, i)
        if ln == 0 or ln > MAX_FRAME or i + 5 + ln > n:
            break
        out.append((flag, raw[i + 5:i + 5 + ln]))
        i += 5 + ln
    return out


def decrypt_frames(raw):
    """把 .raw 解成 [(flag, plaintext), ...]；CFB 状态跨帧连续。"""
    cfb = CFB128Stream()
    return [(flag, cfb.decrypt(ct)) for flag, ct in split_raw_frames(raw)]


def strip_padding(plain):
    """剥掉尾部填充（末字节 = 填充长度 1..16）。"""
    if not plain:
        return b''
    t = plain[-1]
    if 1 <= t <= 16 and len(plain) >= t:
        return plain[:-t]
    return plain


def add_padding(payload):
    """按客户端约定补填充：末字节 = 填充长度，整体 16 字节对齐。"""
    tail = (16 - len(payload) % 16) % 16 or 16
    return payload + b'\x00' * (tail - 1) + bytes([tail])


def parse_messages(plain):
    """解析剥除填充后的明文 → [(msgId, body), ...]"""
    out = []
    i = 0
    while i + 4 <= len(plain):
        sz = struct.unpack_from('<I', plain, i)[0]
        if sz < 4 or i + 4 + sz > len(plain):
            break
        mid = struct.unpack_from('<I', plain, i + 4)[0]
        out.append((mid, plain[i + 8:i + 4 + sz]))
        i += 4 + sz
    return out


def build_msg(msgid, body=b''):
    """单条消息 → [u32 plen][u32 msgId][body]"""
    inner = struct.pack('<I', msgid) + body
    return struct.pack('<I', len(inner)) + inner


def build_frame_plain(messages):
    """若干条消息 → 一帧明文（含填充）。messages 为 [(msgId, body), ...]"""
    payload = b''.join(build_msg(mid, body) for mid, body in messages)
    return add_padding(payload)


# =========================================================================
# 3. 单向流写入器（唯一持有 socket 写端 + CFB 加密器）
# =========================================================================
def sendall_resilient(conn, data: bytes, stop_event: threading.Event | None = None, max_wait: float = 30.0) -> None:
    """Send all bytes over TCP without failing on transient socket recv timeouts (shared-socket SO_SNDTIMEO)."""
    if not data:
        return
    view = memoryview(data)
    total = len(data)
    sent = 0
    deadline = time.monotonic() + max(1.0, float(max_wait))
    while sent < total:
        if stop_event is not None and stop_event.is_set():
            raise ConnectionAbortedError("stopped while sending")
        try:
            n = conn.send(view[sent:])
            if n <= 0:
                raise ConnectionResetError("socket send returned 0")
            sent += n
        except (socket.timeout, BlockingIOError):
            if time.monotonic() >= deadline:
                raise TimeoutError("sendall_resilient exceeded max_wait")
            try:
                select.select([], [conn], [], 0.25)
            except Exception as sel_exc:
                raise ConnectionResetError(f"select failed while sending: {sel_exc}") from sel_exc


class WorldStreamWriter:
    """所有 S2C 字节都必须经过本类，保证 CFB 流顺序正确。

    * plan_frame(flag, plain, delay)  —— 回放录制帧
    * inject(messages)                —— 立刻插入一帧自造消息（优先级队列）
    """

    def __init__(self, conn, log_fn=None):
        self.conn = conn
        self.cfb = CFB128Stream()
        self._plan: deque[tuple[int, bytes, float]] = deque()
        self._urgent: deque[tuple[int, bytes, str]] = deque()
        self._stop = threading.Event()
        self._cond = threading.Condition()
        self._plan_queued = 0
        self._plan_sent = 0
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._lock = threading.Lock()
        self.bytes_sent = 0
        self.frames_sent = 0
        self.injected = 0

    # ---------- 对外接口 ----------
    def start(self):
        self._thread.start()

    def plan_frame(self, flag, plain, delay=0.0):
        with self._cond:
            self._plan_queued += 1
            self._plan.append((flag, plain, delay))
            self._cond.notify_all()

    def plan_raw_frame(self, raw_frame, delay=0.0):
        """兼容旧接口：传入抓包原始帧字节（含 5 字节头）。"""
        if len(raw_frame) < 5:
            return
        ln, flag = struct.unpack_from('<IB', raw_frame, 0)
        with self._cond:
            self._plan_queued += 1
            self._plan.append((flag, raw_frame[5:5 + ln], delay))
            self._cond.notify_all()

    def flush_plan(self, timeout=2.0):
        """等待当前已入队的计划帧全部加密并写入 TCP socket。"""
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            target = self._plan_queued
            while self._plan_sent < target and not self._stop.is_set():
                rem = deadline - time.monotonic()
                if rem <= 0:
                    return False
                self._cond.wait(timeout=rem)
            return self._plan_sent >= target

    def inject(self, messages, flag=0, label=''):
        """插入一帧（一帧可含多条消息）。返回 True 表示已入队。"""
        if self._stop.is_set():
            return False
        plain = build_frame_plain(messages)
        with self._cond:
            self._urgent.append((flag, plain, label))
            self._cond.notify_all()
        return True

    def inject_rpc(self, rpc_body, label=''):
        return self.inject([(0x06a9613b, rpc_body)], label=label)

    def pending(self):
        """尚未发送的计划帧数量（用于背压）。"""
        with self._cond:
            return len(self._plan)

    def close(self):
        self._stop.set()
        with self._cond:
            self._cond.notify_all()

    # ---------- 内部 ----------
    def _send(self, flag, plain):
        ct = self.cfb.encrypt(plain)
        frame = struct.pack('<IB', len(ct), flag) + ct
        with self._lock:
            sendall_resilient(self.conn, frame, stop_event=self._stop, max_wait=30.0)
            self.bytes_sent += len(frame)
            self.frames_sent += 1

    def _run(self):
        while not self._stop.is_set():
            # 优先发送注入帧，保证玩家按 E / 开箱后 <1ms 立即唤醒响应
            item = None
            is_urgent = False
            with self._cond:
                while not self._urgent and not self._plan and not self._stop.is_set():
                    self._cond.wait(timeout=0.5)
                if self._stop.is_set():
                    return
                if self._urgent:
                    item = self._urgent.popleft()
                    is_urgent = True
                elif self._plan:
                    item = self._plan.popleft()
            if item is None:
                continue

            flag, plain, extra = item
            try:
                self._send(flag, plain)
            except Exception:
                self._stop.set()
                with self._cond:
                    self._cond.notify_all()
                return
            if is_urgent:
                self.injected += 1
            else:
                with self._cond:
                    self._plan_sent += 1
                    self._cond.notify_all()
                if extra:
                    time.sleep(extra)


# =========================================================================
# 4. 自检
# =========================================================================
def selftest(raw_path):
    raw = open(raw_path, 'rb').read()
    frames = split_raw_frames(raw)
    plains = decrypt_frames(raw)

    # ① 逐帧重新加密必须与原始密文完全一致
    enc = CFB128Stream()
    buf = bytearray()
    for flag, plain in plains:
        ct = enc.encrypt(plain)
        buf += struct.pack('<IB', len(ct), flag) + ct
    reenc = bytes(buf)
    same = (reenc == raw)
    print(f"[1] 重新加密与原始密文一致: {same}  ({len(raw)} bytes, {len(frames)} frames)")

    # ② 在中间插一帧后，后续帧仍能正确解出原明文
    cut = min(30, len(plains) // 3)
    enc = CFB128Stream()
    wire = []   # [(flag, plaintext_expected_or_None)]
    for i, (flag, plain) in enumerate(plains):
        if i == cut:
            wire.append((0, build_frame_plain([(0x06a9613b, b'INJECT-TEST')])))
        wire.append((flag, plain))

    blob = b''.join(struct.pack('<IB', len(ct), f) + ct
                    for f, plain in wire for ct in (enc.encrypt(plain),))

    dec = CFB128Stream()
    got = []
    i = 0
    while i + 5 <= len(blob):
        ln, flag = struct.unpack_from('<IB', blob, i)
        got.append((flag, dec.decrypt(blob[i + 5:i + 5 + ln])))
        i += 5 + ln

    injected_seen = (len(got) == len(wire) and
                     parse_messages(strip_padding(got[cut][1])) == [(0x06a9613b, b'INJECT-TEST')])
    # 去掉插入帧后，应与原始明文序列逐帧相同
    tail_ok = (got[:cut] + got[cut + 1:]) == plains
    head_ok = got[:cut] == plains[:cut]

    print(f"[2] 插入帧本身可解析: {injected_seen}")
    print(f"[3] 插入点之前帧不变: {head_ok} / 之后帧明文不变: {tail_ok}")
    return same and injected_seen and tail_ok and head_ok


if __name__ == '__main__':
    import sys
    p = sys.argv[1] if len(sys.argv) > 1 else 'world_assets/adventure2_live_primary.raw'
    print(f"selftest: {p}")
    ok = selftest(p)
    print("RESULT:", "PASS" if ok else "FAIL")
