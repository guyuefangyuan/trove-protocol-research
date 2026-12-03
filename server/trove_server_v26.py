#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
trove_server_v26.py — Trove 私服 (v25 + 真坐标解析 / 交互防抖 / 会话体检)

v25 实测结果（server25.log，2026-11-11 10:02）：
  * 客户端 3.38s 就发出第一条游戏 RPC 0x06a9613b → **真的进世界了**；
  * 体素流 878 帧全量下发，客户端回执 301 条 → 地形上屏；
  * 按 E 能拿到 BeginInteraction，客户端还会来要商店目录 → 交互闭环通了。

v25 留下的三个问题（本版修）：
1. **坐标日志是假的**：原来用「扫 body 里所有 float」的土办法，打出来的是
   速度/朝向数字（10.1 / 4.5 / 8837.6 这种乱值）。实测 MovementUpdate 参数是
   [Vector3 位置, Vector3 速度, double 时间戳, float dt]，本版按真实结构解析，
   并累计水平位移，能直接看出「按 W 有没有走」。
2. **交互风暴**：一次会话 2321 条 BeginInteraction（峰值 273 条/秒），
   客户端对同一批目标实体每帧重发。注入帧优先级高于回放帧，把世界广播挤掉了
   （一整场只发出 2516/3440 帧）。本版加「同目标 0.8s 去抖 + 全局 8 条/秒」。
3. **帧数统计算错**：frames_sent 把注入帧也算进去，导致 4855/3440 这种
   自相矛盾的收尾日志。本版用 played 单独统计回放帧。
"""
import socket
import select
import threading
import struct
import os
import sys
import time
import datetime
import zlib
import json
import random
import re
import hashlib
import urllib.parse
from Crypto.Cipher import AES

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import twn_stream
import rpc_codec
import primary_codec
import world_terrain
import world_state
import primary_synth

# 国服 1.0.1044 默认全局配置（纯独立国服库，无 XIGNCODE3）
for _k, _v in {
    "PYTHONUTF8": "1",
    "TROVE_PRIMARY_SYNTH": "1",
    "TROVE_PROC_TERRAIN": "1",
    "TROVE_INTL_CLASS_202": "0",
    "TROVE_INTL_CLASS_FULLDELTA": "0",
    "TROVE_INTL_CLASS_FULLDELTA_MIX": "0",
    "TROVE_COMP40_FORMAT": "1044",
    "TROVE_CN_DIAG": "1",
    "TROVE_CN_GS_DIAG": "1",
    "TROVE_CN_LS_STRICT": "1",
    "TROVE_CN_LS_WA": "1",
    "TROVE_CN_LS_F5_MODE": "0",
    "TROVE_CN_GSCOMMON": "1",
    "TROVE_CN_GS_SYNTH": "1",
    "TROVE_CN_LP_MODE": "safe1044",
    "TROVE_PLAYER_NAME": "cn_player",
    "TROVE_CN_DROP_OTHER_PLAYERS": "0",
}.items():
    os.environ.setdefault(_k, _v)


def _peer_ip(conn):
    try:
        return conn.getpeername()[0]
    except Exception:
        return "0.0.0.0"

# ★ v25：进场握手门控（探针/自检可加 --no-gate 跳过，保证不用等 2.5 秒）
GATE = ('--no-gate' not in sys.argv)
# ★ v26：可选剔除录像里的运动广播（SetVelocity / SetRotationLocal 等），
#        避免「客户端被每 20ms 改回录像里的速度/朝向」导致按 WASD 走不动。
DROP_MOTION = ('--drop-motion' in sys.argv)

KEY = bytes.fromhex("cbf2fc0534484d93ac55d48bed1c1f00")
IV  = bytes.fromhex("9aa9eff54c9443e59eed553f1200c100")

PUBLIC_HOST = os.environ.get("TROVE_PUBLIC_HOST", "").strip()
TAILSCALE_HOST = os.environ.get("TROVE_TAILSCALE_HOST", "").strip()
HTTP_PORT = int(os.environ.get("TROVE_HTTP_PORT", "80"))
LS_PORT_OFFSET = int(os.environ.get("TROVE_LS_PORT_OFFSET", "0"))
WORLD_PORT_OFFSET = int(os.environ.get("TROVE_WORLD_PORT_OFFSET", "0"))
LS_PORTS = tuple(p + LS_PORT_OFFSET for p in (6560, 6562, 20253))
WORLD_PORTS = (
    37010, 37011, 37012, 37014, 37017,
    37020, 37021, 37022, 37023, 37024, 37025, 37026, 37027, 37028, 37029,
    37030, 37031,
    37002, 37008,
)


def _advertise_host(conn=None) -> str:
    """Return server IP to advertise to `conn` (loopback->127.0.0.1, Tailscale->100.x, else public IP)."""
    if conn is not None:
        try:
            local_ip = str(conn.getsockname()[0] or "").strip()
            if local_ip == "127.0.0.1":
                return "127.0.0.1"
            if local_ip.startswith("100."):
                return local_ip
            if TAILSCALE_HOST and local_ip == TAILSCALE_HOST:
                return TAILSCALE_HOST
            if PUBLIC_HOST:
                return PUBLIC_HOST
            if local_ip and local_ip != "0.0.0.0":
                return local_ip
        except Exception:
            pass
    return PUBLIC_HOST or TAILSCALE_HOST or "127.0.0.1"

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_FILE = os.path.join(BASE_DIR, "world_config.json")
EXACT_FRAMES_FILE = os.path.join(BASE_DIR, "ls_exact_frames.json")
ASSETS_DIR = os.path.join(BASE_DIR, "world_assets")
LOG_FILE = os.path.join(BASE_DIR, "server26.log")
CLIENT_DB_FILE = os.path.join(BASE_DIR, "data", "client_database.json")
STORE_CATALOG_FILE = os.path.join(BASE_DIR, "data", "store_catalog.json")

sys.stdout.reconfigure(encoding='utf-8', errors='replace')


_LOG_LOCK = threading.Lock()


def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    line = f"[{ts}] {msg}"
    with _LOG_LOCK:
        try:
            print(line, flush=True)
        except Exception:
            pass
        try:
            with open(LOG_FILE, 'a', encoding='utf-8') as f:
                f.write(line + "\n")
        except Exception:
            pass


def build_frame(cipher, payload, flag=0):
    ct = cipher.encrypt(payload)
    return struct.pack('<IB', len(ct), flag) + ct


def build_msg(msgid, fields=b''):
    body = struct.pack('<I', msgid) + fields
    msg = struct.pack('<I', len(body)) + body
    tail = (16 - len(msg) % 16) % 16 or 16
    return msg + b'\x00' * (tail - 1) + bytes([tail])


def _encode_uvarint(v):
    out = bytearray()
    while True:
        b = v & 0x7f
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            break
    return bytes(out)


def build_rpc_s2c(inner_msgid, inner_body, seq_bytes=b'\x03\xc0\xf9\x01'):
    """将二级分发器 [0x11b666c] 的消息封装在 0x0add4d4e 外壳中。"""
    f1 = b'\x0e' + _encode_uvarint(len(inner_body)) + inner_body
    f2 = b'\x13' + _encode_uvarint(inner_msgid)
    return build_msg(0x0add4d4e, seq_bytes + f1 + f2 + b'\x0f')


def parse_inner_msgs(pt):
    msgs = []
    i = 0
    while i + 4 <= len(pt):
        sz = struct.unpack_from('<I', pt, i)[0]
        if sz < 4 or i + 4 + sz > len(pt):
            break
        mid = struct.unpack_from('<I', pt, i + 4)[0]
        body = pt[i + 8:i + 4 + sz]
        msgs.append((mid, body))
        i += 4 + sz
    return msgs


def slice_raw_frames(raw_data):
    frames = []
    i = 0
    n = len(raw_data)
    while i + 5 <= n:
        ln = struct.unpack_from('<I', raw_data, i)[0]
        if ln == 0 or i + 5 + ln > n:
            break
        frames.append(raw_data[i:i + 5 + ln])
        i += 5 + ln
    return frames


# =========================================================================
# 资源管理器与多世界资产载入
# =========================================================================
LS_EXACT_FRAMES = {}
WORLD_DATA = {}
DEFAULT_WORLD_KEY = "adventure"
CLIENT_DB = {}
STORE_CATALOG = {}
STORE_SANITIZER = None

# =========================================================================
# 多账号注册表 (Server/data/accounts.json) 与 LS 全服实时聊天枢纽
# =========================================================================
_ACCOUNTS_LOCK = threading.Lock()
_ACCOUNTS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "accounts.json")
_ACCOUNTS_STORE: dict | None = None
_TICKET_TO_ACCOUNT: dict[str, dict] = {}
_LAST_AUTH_BY_IP: dict[str, dict] = {}

_LS_CHAT_LOCK = threading.Lock()
# tag -> {"tag", "account_id", "username", "peer_ip", "send_fn", "world_port", "world_id", "world_name", "channels"}
ONLINE_LS_CLIENTS: dict[str, dict] = {}


def _sanitize_username(raw_name: str, default: str = "cn_player") -> str:
    s = str(raw_name or "").strip()
    if "@" in s:
        s = s.split("@", 1)[0].strip()
    s = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", s).strip(" _.")
    if not s:
        return default
    return s[:24]


def _load_accounts_locked() -> dict:
    global _ACCOUNTS_STORE
    if _ACCOUNTS_STORE is not None:
        return _ACCOUNTS_STORE
    data = {"next_id": 2, "accounts": {}}
    if os.path.isfile(_ACCOUNTS_PATH):
        try:
            loaded = json.load(open(_ACCOUNTS_PATH, "r", encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("accounts"), dict):
                data = loaded
        except Exception:
            pass
    accts = data.setdefault("accounts", {})
    default_uname = _sanitize_username(os.environ.get("TROVE_PLAYER_NAME", "cn_player"), default="cn_player")
    default_key = default_uname.lower()
    if default_key not in accts:
        if not accts:
            accts[default_key] = {
                "account_id": 1,
                "username": default_uname,
                "ticket": "LOCALTICKET-0001",
                "password_sha256": "",
                "created_at": int(time.time()),
            }
        else:
            nxt_aid = max([1] + [int(v.get("account_id", 1)) for v in accts.values() if isinstance(v, dict)]) + 1
            accts[default_key] = {
                "account_id": nxt_aid,
                "username": default_uname,
                "ticket": f"LOCALTICKET-{nxt_aid:04d}",
                "password_sha256": "",
                "created_at": int(time.time()),
            }
    max_id = max([1] + [int(v.get("account_id", 1)) for v in accts.values() if isinstance(v, dict)])
    data["next_id"] = max(int(data.get("next_id", 2)), max_id + 1)
    for rec in accts.values():
        if isinstance(rec, dict) and rec.get("ticket"):
            _TICKET_TO_ACCOUNT[str(rec["ticket"])] = rec
    _ACCOUNTS_STORE = data
    return data


def _save_accounts_locked(data: dict) -> None:
    try:
        os.makedirs(os.path.dirname(_ACCOUNTS_PATH), exist_ok=True)
        tmp = _ACCOUNTS_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, _ACCOUNTS_PATH)
    except Exception:
        pass


def resolve_or_create_account(username: str = "", password: str = "", ticket_hint: str = "", peer_ip: str = "") -> tuple[dict, bool]:
    """Resolve existing account by ticket/username or auto-register new multi-account; returns (acct_dict, ok)."""
    with _ACCOUNTS_LOCK:
        store = _load_accounts_locked()
        accts = store["accounts"]
        default_uname = _sanitize_username(os.environ.get("TROVE_PLAYER_NAME", "cn_player"), default="cn_player")
        th = str(ticket_hint or "").strip()
        if th and th in _TICKET_TO_ACCOUNT:
            rec = _TICKET_TO_ACCOUNT[th]
            if peer_ip:
                _LAST_AUTH_BY_IP[peer_ip] = rec
            return dict(rec), True

        uname = _sanitize_username(username, default="")
        if not uname:
            if peer_ip and peer_ip in _LAST_AUTH_BY_IP:
                return dict(_LAST_AUTH_BY_IP[peer_ip]), True
            uname = default_uname

        key = uname.lower()
        # Preserve original single-player save if legacy launcher sent localplayer without pre-existing localplayer account
        if key == "localplayer" and "localplayer" not in accts:
            key = default_uname.lower()
        if key in accts:
            rec = accts[key]
            pw_hash = str(rec.get("password_sha256") or "")
            if pw_hash and password:
                cand = hashlib.sha256(password.encode("utf-8")).hexdigest()
                if cand != pw_hash and password != rec.get("ticket"):
                    return dict(rec), False
            if peer_ip:
                _LAST_AUTH_BY_IP[peer_ip] = rec
            if rec.get("ticket"):
                _TICKET_TO_ACCOUNT[str(rec["ticket"])] = rec
            return dict(rec), True

        aid = int(store.get("next_id", 2))
        store["next_id"] = aid + 1
        tkt = f"LOCALTICKET-{aid:04d}"
        pw_h = hashlib.sha256(password.encode("utf-8")).hexdigest() if password else ""
        rec = {
            "account_id": aid,
            "username": uname,
            "ticket": tkt,
            "password_sha256": pw_h,
            "created_at": int(time.time()),
        }
        accts[key] = rec
        _TICKET_TO_ACCOUNT[tkt] = rec
        if peer_ip:
            _LAST_AUTH_BY_IP[peer_ip] = rec
        _save_accounts_locked(store)
        return dict(rec), True


def resolve_account_from_twn_payload(payload: bytes, peer_ip: str = "") -> dict | None:
    """Inspect a TWN login/hello packet (0x0bfabba0 / 0x0644cc1e) for LOCALTICKET-* or registered usernames."""
    if not payload:
        return None
    for m in re.finditer(rb"LOCALTICKET-\d+", payload):
        tkt = m.group().decode("ascii", "ignore")
        with _ACCOUNTS_LOCK:
            _load_accounts_locked()
            if tkt in _TICKET_TO_ACCOUNT:
                return dict(_TICKET_TO_ACCOUNT[tkt])
    with _ACCOUNTS_LOCK:
        store = _load_accounts_locked()
        accts = store["accounts"]
        for tok_b in re.findall(rb"[A-Za-z0-9_\-]{2,24}", payload):
            tok = tok_b.decode("ascii", "ignore").lower()
            if tok in accts:
                return dict(accts[tok])
    if peer_ip and peer_ip in _LAST_AUTH_BY_IP:
        return dict(_LAST_AUTH_BY_IP[peer_ip])
    return None


def _parse_flat_twn_fields(buf: bytes) -> tuple[dict[int, int], dict[int, bytes]]:
    ints_out: dict[int, int] = {}
    bytes_out: dict[int, bytes] = {}
    n = len(buf)

    def _walk(pos: int, depth: int) -> int:
        while pos < n:
            tag_b = buf[pos]
            pos += 1
            if tag_b == 0x0F:
                return pos
            fid = tag_b >> 3
            wt = tag_b & 7
            if wt == 0:
                ints_out.setdefault(fid, 0)
            elif wt == 1:
                ints_out.setdefault(fid, 1)
            elif wt == 2:
                u, pos = _twn_uleb_dec(buf, pos)
                ints_out.setdefault(fid, _twn_zz_dec(u))
            elif wt == 3:
                u, pos = _twn_uleb_dec(buf, pos)
                ints_out.setdefault(fid, int(u))
            elif wt == 4:
                if pos + 4 > n:
                    return n
                ints_out.setdefault(fid, struct.unpack_from("<I", buf, pos)[0])
                pos += 4
            elif wt == 5:
                if pos + 8 > n:
                    return n
                pos += 8
            elif wt == 6:
                ln, pos = _twn_uleb_dec(buf, pos)
                if ln < 0 or pos + ln > n:
                    return n
                bytes_out.setdefault(fid, buf[pos:pos + ln])
                pos += ln
            elif wt == 7:
                if pos + 4 > n or depth >= 4:
                    return n
                pos = _walk(pos + 4, depth + 1)
            else:
                return n
        return pos

    try:
        _walk(0, 0)
    except IndexError:
        pass
    return ints_out, bytes_out


def build_ls_chat_s2c(sender_name: str, msg_text: str, channel_name: str = "Global", sender_pid: int = -256, target_name: str = "") -> bytes:
    """Build 0x0add4d4e -> 0x08380fe1 S2C chat message frame verified against CN 1044 & Trove protocol captures."""
    s_b = str(sender_name or "System").encode("utf-8")
    m_b = str(msg_text or "").encode("utf-8")
    c_b = str(channel_name or "Global").encode("utf-8")
    body = bytearray()
    body += b"\x02" + _twn_uleb_enc(_twn_zz_enc(int(sender_pid)))
    body += b"\x0e" + _twn_uleb_enc(len(s_b)) + s_b
    if target_name:
        t_b = str(target_name).encode("utf-8")
        body += b"\x2e" + _twn_uleb_enc(len(t_b)) + t_b
    body += b"\x3e" + _twn_uleb_enc(len(m_b)) + m_b
    body += b"\x4e" + _twn_uleb_enc(len(c_b)) + c_b
    body += b"\x51\x0f"
    return build_rpc_s2c(0x08380fe1, bytes(body))


def _channel_display_alias(ch_id: str) -> str:
    """Map raw subscribed channel ID to client display alias matching Frame #5/#8 captures."""
    ch_s = str(ch_id or "").strip()
    if ch_s.startswith("Global") or ch_s == "$Channel_Global":
        return "$Channel_Global"
    if ch_s.startswith("$Channel_World"):
        return "$Channel_World"
    if ch_s.startswith("$Channel_Say"):
        return "$Channel_Say"
    if ch_s.startswith("$Channel_Trade") or ch_s.lower().startswith("trade"):
        return "$Channel_Trade"
    return ch_s.split("#", 1)[0] or ch_s or "$Channel_Global"


def _resolve_recipient_channel(cli_rec: dict, ch_in: str) -> str:
    """Resolve the recipient's exact joined channel string (including per-client #<wid> or Global locale)."""
    wid = int(cli_rec.get("world_id") or -42321)
    ch_s = str(ch_in or "").strip()
    ch_low = ch_s.lower()
    if ch_s.startswith("$Channel_World") or ch_low in ("world", "local"):
        return f"$Channel_World#{wid}"
    if ch_s.startswith("$Channel_Say") or ch_low == "say":
        return f"$Channel_Say#{wid}"
    if ch_s.startswith("Global") or ch_s == "$Channel_Global" or ch_low == "global":
        ch_set = cli_rec.get("channels") or ()
        if ch_s in ch_set:
            return ch_s
        for cand in ch_set:
            if str(cand).startswith("Global"):
                return str(cand)
        return "Global_ExperiencedPlayers#en"
    return ch_s or f"$Channel_World#{wid}"


def _find_live_mp_rec(account_id: int, pref_port: int = 0) -> dict | None:
    """Lookup a connected player's live world state summary from primary_synth.ONLINE_WORLD_PLAYERS."""
    try:
        lock = primary_synth.ONLINE_WORLD_PLAYERS_LOCK
        mp_all = primary_synth.ONLINE_WORLD_PLAYERS
    except Exception:
        return None
    with lock:
        if pref_port and pref_port in mp_all:
            for r in mp_all[pref_port].values():
                if int(r.get("account_id") or 0) == int(account_id):
                    return r
        for p_map in mp_all.values():
            for r in p_map.values():
                if int(r.get("account_id") or 0) == int(account_id):
                    return r
    return None


def announce_world_event(server_port: int, text: str) -> None:
    """Broadcast a server event announcement to players in `server_port` (or all clients)."""
    msg = str(text or "").strip()
    if not msg:
        return
    with _LS_CHAT_LOCK:
        targets = [
            c for c in ONLINE_LS_CLIENTS.values()
            if int(c.get("world_port") or 0) == int(server_port) or len(ONLINE_LS_CLIENTS) <= 1
        ]
        if not targets:
            targets = list(ONLINE_LS_CLIENTS.values())
        snap = [(c["send_fn"], _resolve_recipient_channel(c, "$Channel_World")) for c in targets]
    for send_fn, rc_ch in snap:
        try:
            send_fn(build_ls_chat_s2c("[公告]", msg, rc_ch, sender_pid=-1), force=True)
        except Exception:
            pass


def _dispatch_ls_chat(sender_tag: str, channel: str, msg_text: str, explicit_target: str = "") -> bool:
    """Route chat/whisper/commands across ONLINE_LS_CLIENTS; returns True if handled."""
    text = str(msg_text or "").strip()
    ch_in = str(channel or "Global").strip() or "Global"
    if not text:
        return False
    with _LS_CHAT_LOCK:
        sender_rec = ONLINE_LS_CLIENTS.get(sender_tag)
        if not sender_rec:
            return False
        sender_name = str(sender_rec.get("username") or "Player")
        sender_aid = int(sender_rec.get("account_id") or 1)
        sender_pid = -256 if sender_aid <= 1 else -(255 + sender_aid)
        sender_wport = int(sender_rec.get("world_port") or 37012)
        reply_ch = _resolve_recipient_channel(sender_rec, ch_in)
        all_clients = list(ONLINE_LS_CLIENTS.values())

    def _safe_push(cli_rec: dict, frame: bytes):
        try:
            cli_rec["send_fn"](frame, force=True)
        except Exception:
            pass

    low = text.lower()
    if low in ("/who", "/online", "/players"):
        lines = []
        for c in all_clients:
            wn = c.get("world_name") or f":{c.get('world_port', 37012)}"
            mp_r = _find_live_mp_rec(int(c.get("account_id") or 1), int(c.get("world_port") or 0))
            if mp_r:
                lines.append(f"{c.get('username', '?')}[Lv.{mp_r.get('level', 1)} PR{mp_r.get('power_rank', 0)}]({wn})")
            else:
                lines.append(f"{c.get('username', '?')}({wn})")
        sys_fr = build_ls_chat_s2c("[系统]", f"当前在线 ({len(all_clients)}): " + ", ".join(lines), reply_ch, sender_pid=-1)
        _safe_push(sender_rec, sys_fr)
        return True
    if low in ("/stats", "/me", "/pr"):
        mp_r = _find_live_mp_rec(sender_aid, sender_wport)
        if mp_r:
            cid_s = int(mp_r.get("class_id", 1))
            cls_t = str((world_state.CLASS_PROFILES.get(cid_s) or {}).get("title") or f"职业{cid_s}")
            stat_msg = (
                f"{sender_name} | {cls_t} Lv.{mp_r.get('level', 1)} "
                f"(XP {mp_r.get('xp', 0)}/{mp_r.get('xp_next', 0)}) | "
                f"专精 Lv.{mp_r.get('mastery_rank', 1)}(样式 {mp_r.get('styles_count', 0)}) | "
                f"战力 PR={mp_r.get('power_rank', 0)}(推荐 {mp_r.get('rec_pr', 0)}) | "
                f"HP={mp_r.get('max_hp', 0)} ATK={mp_r.get('attack_power', 0)} | "
                f"Flux={mp_r.get('flux', 0)} Glim={mp_r.get('glim', 0)}"
            )
            g_sum = str(mp_r.get("gear_summary") or "").strip()
            if g_sum:
                stat_msg += f" | 装备[{g_sum}]"
        else:
            stat_msg = f"{sender_name} 当前位于世界 :{sender_wport} (角色数据加载中)"
        _safe_push(sender_rec, build_ls_chat_s2c("[属性]", stat_msg, reply_ch, sender_pid=-1))
        return True
    if low == "/forge" or low.startswith("/forge "):
        slot_arg = text.split(None, 1)[1].strip().lower() if len(text.split(None, 1)) > 1 else ""
        src_mp = _find_live_mp_rec(sender_aid, sender_wport)
        if src_mp:
            with primary_synth.ONLINE_WORLD_PLAYERS_LOCK:
                src_mp["pending_forge"] = slot_arg
            _safe_push(sender_rec, build_ls_chat_s2c("[锻造]", f"正在锻造升级 {'[' + slot_arg + ']' if slot_arg else '[最低星级部位]'}...", reply_ch, sender_pid=-1))
        else:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "请先进入世界后再使用 /forge [weapon|hat|face|ring]", reply_ch, sender_pid=-1))
        return True
    if low == "/craft" or low.startswith("/craft "):
        craft_arg = text.split(None, 1)[1].strip().lower() if len(text.split(None, 1)) > 1 else "list"
        if craft_arg in ("list", "help", "?"):
            menu = (
                "工作台快速打造 (/craft 类型): "
                "style(随机新样式,250Flux) | ring(职业戒指,450Flux) | gembox(宝石混沌箱,350Flux) | "
                "mount(新坐骑,600Flux) | costume(新时装,700Flux) | wings(新翅膀,800Flux) | "
                "ally(新宠物,500Flux) | bomb(炸弹×10,100Flux)"
            )
            _safe_push(sender_rec, build_ls_chat_s2c("[打造目录]", menu, reply_ch, sender_pid=-1))
            return True
        src_mp = _find_live_mp_rec(sender_aid, sender_wport)
        if src_mp:
            with primary_synth.ONLINE_WORLD_PLAYERS_LOCK:
                src_mp["pending_craft"] = craft_arg
            _safe_push(sender_rec, build_ls_chat_s2c("[打造]", f"正在工坊制作 [{craft_arg}]...", reply_ch, sender_pid=-1))
        else:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "请先进入世界后再使用 /craft", reply_ch, sender_pid=-1))
        return True
    if low in ("/dng", "/dungeon", "/rally"):
        src_mp = _find_live_mp_rec(sender_aid, sender_wport)
        if src_mp:
            with primary_synth.ONLINE_WORLD_PLAYERS_LOCK:
                src_mp["pending_dng_tp"] = True
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "正在传送至最近未通关地牢入口...", reply_ch, sender_pid=-1))
        else:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "请先进入冒险世界后再使用 /dng", reply_ch, sender_pid=-1))
        return True
    if low in ("/club", "/guild"):
        trig = sender_rec.get("trigger")
        if callable(trig):
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "正在前往共享公会领地 (可自由建造并永久保存)...", reply_ch, sender_pid=-1))
            trig(37014)
        return True
    if low.startswith("/tp ") or low == "/tp":
        parts_tp = text.split(None, 1)
        if len(parts_tp) < 2 or not parts_tp[1].strip():
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "用法: /tp 玩家名 (同世界瞬间传送 / 跨世界自动切图跟随)", reply_ch, sender_pid=-1))
            return True
        tgt_q = parts_tp[1].strip().lower()
        target_rec = next((c for c in all_clients if str(c.get("username", "")).lower() == tgt_q), None)
        if target_rec is None:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", f"玩家 [{parts_tp[1].strip()}] 不在线或未找到", reply_ch, sender_pid=-1))
            return True
        tgt_wport = int(target_rec.get("world_port") or 37012)
        if tgt_wport == sender_wport:
            tgt_mp = _find_live_mp_rec(int(target_rec.get("account_id") or 1), tgt_wport)
            src_mp = _find_live_mp_rec(sender_aid, sender_wport)
            if tgt_mp and src_mp:
                with primary_synth.ONLINE_WORLD_PLAYERS_LOCK:
                    src_mp["pending_tp"] = (
                        float(tgt_mp.get("x", 0.0)) + 1.5,
                        float(tgt_mp.get("y", 98.0)) + 1.5,
                        float(tgt_mp.get("z", 0.0)),
                    )
                _safe_push(sender_rec, build_ls_chat_s2c("[系统]", f"正在传送至同世界玩家 [{target_rec['username']}] 身边...", reply_ch, sender_pid=-1))
            else:
                _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "目标玩家尚未进入世界完成初始化，请稍后再试", reply_ch, sender_pid=-1))
        else:
            trig = sender_rec.get("trigger")
            if callable(trig):
                _safe_push(sender_rec, build_ls_chat_s2c("[系统]", f"正在跨世界切换至 [{target_rec['username']}] 所在世界 (:{tgt_wport})...", reply_ch, sender_pid=-1))
                trig(tgt_wport)
        return True
    if low in ("/hub", "/home"):
        trig = sender_rec.get("trigger")
        if callable(trig):
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "正在返回主城广场 (Hub)...", reply_ch, sender_pid=-1))
            trig(37012)
        return True
    if low == "/reset_lv1":
        src_mp = _find_live_mp_rec(sender_aid, sender_wport)
        if src_mp:
            with primary_synth.ONLINE_WORLD_PLAYERS_LOCK:
                src_mp["pending_reset_lv1"] = True
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "已触发当前职业重置为 Lv.1（保留全部收藏/坐骑/配方/基石）", reply_ch, sender_pid=-1))
        else:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "请先进入世界后再执行 /reset_lv1", reply_ch, sender_pid=-1))
        return True
    if low == "/help":
        sys_fr = build_ls_chat_s2c(
            "[系统]",
            "命令: /who (在线) | /stats (属性专精) | /forge (锻造装备) | /craft (打造外观/戒指/宝箱) | /dng (最近地牢) | /club (公会领地) | /hub (回主城) | /tp 玩家 (传送) | /w 玩家 消息 | /reset_lv1",
            reply_ch,
            sender_pid=-1,
        )
        _safe_push(sender_rec, sys_fr)
        return True

    # Whisper detection: explicit #WHISPER route or /w /whisper /tell prefix
    w_target = str(explicit_target or "").strip()
    w_msg = text
    if not w_target and (low.startswith("/w ") or low.startswith("/whisper ") or low.startswith("/tell ")):
        parts = text.split(None, 2)
        if len(parts) >= 3:
            w_target = parts[1].strip()
            w_msg = parts[2].strip()
        else:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", "用法: /w 玩家名 私聊内容", "#WHISPER", sender_pid=-1))
            return True

    if w_target or ch_in.upper() == "#WHISPER":
        target_rec = next((c for c in all_clients if str(c.get("username", "")).lower() == w_target.lower()), None)
        if target_rec is None:
            _safe_push(sender_rec, build_ls_chat_s2c("[系统]", f"玩家 [{w_target}] 不在线或未找到", "#WHISPER", sender_pid=-1))
            return True
        if target_rec["tag"] != sender_rec["tag"]:
            _safe_push(target_rec, build_ls_chat_s2c(sender_name, w_msg, "#WHISPER", sender_pid=sender_pid, target_name=target_rec["username"]))
        _safe_push(sender_rec, build_ls_chat_s2c(f"-> {target_rec['username']}", w_msg, "#WHISPER", sender_pid=sender_pid, target_name=target_rec["username"]))
        log(f"[{sender_tag}] [Chat][Whisper] {sender_name} -> {target_rec['username']}: {w_msg}")
        return True

    is_local_world = ch_in.startswith("$Channel_World") or ch_in.startswith("$Channel_Say") or ch_in.lower() in ("world", "say", "local")
    delivered = 0
    for c in all_clients:
        if is_local_world and len(all_clients) > 1 and int(c.get("world_port") or 37012) != sender_wport:
            continue
        rec_ch = _resolve_recipient_channel(c, ch_in)
        _safe_push(c, build_ls_chat_s2c(sender_name, text, rec_ch, sender_pid=sender_pid))
        delivered += 1
    log(f"[{sender_tag}] [Chat][{reply_ch}] {sender_name}: {text} (广播={delivered})")
    return True


def _aux_chunk_stats(aux_b):
    """统计体素流第 2 帧的初始区块包：返回 (总块数, 互异块数)。

    互异块数 < 总块数 说明该 _aux.raw 被「补丁注入」污染过（同一块地形复制多份），
    客户端会因坐标/长度字段非法而丢弃这些块 → 脚下出洞 → 玩家坠落。
    """
    try:
        plains = twn_stream.decrypt_frames(aux_b)
        if len(plains) < 3:
            return 0, 0
        body = twn_stream.strip_padding(plains[2][1])
        seen = set()
        total = 0
        for mid, cb in twn_stream.parse_messages(body):
            if mid == 0x0744d098:
                total += 1
                seen.add(hashlib.md5(cb).digest())
        return total, len(seen)
    except Exception:
        return 0, 0


def load_config_and_assets():
    global LS_EXACT_FRAMES, WORLD_DATA, DEFAULT_WORLD_KEY, CLIENT_DB, STORE_CATALOG, STORE_SANITIZER

    if os.path.exists(STORE_CATALOG_FILE):
        try:
            raw = json.load(open(STORE_CATALOG_FILE, 'r', encoding='utf-8'))
            STORE_CATALOG = {k: bytes.fromhex(v["hex"]) for k, v in raw.items()}
            STORE_SANITIZER = world_state.StoreCatalogSanitizer(STORE_CATALOG)
            log(f"[INIT] 载入商品目录: {len(STORE_CATALOG)} 本 (CN安全过滤后 {len(STORE_SANITIZER.books)} 本, deals={len(STORE_SANITIZER.deal_ids)})")
        except Exception as e:
            log(f"[WARN] 商品目录读取失败: {e}")

    if os.path.exists(CLIENT_DB_FILE):
        try:
            CLIENT_DB = json.load(open(CLIENT_DB_FILE, 'r', encoding='utf-8'))
            log(f"[INIT] 载入客户端数据库: {len(CLIENT_DB.get('npcs', {}))} 种怪物, {len(CLIENT_DB.get('loot_tables', {}))} 组掉落表")
        except Exception as e:
            log(f"[WARN] 客户端数据库读取失败: {e}")

    if os.path.exists(CONFIG_FILE):
        try:
            cfg = json.load(open(CONFIG_FILE, 'r', encoding='utf-8'))
            DEFAULT_WORLD_KEY = cfg.get("default_world", "adventure")
            log(f"[INIT] 读取世界配置: 默认进入 [{DEFAULT_WORLD_KEY}] 世界")
        except Exception as e:
            log(f"[WARN] 解析 world_config.json 异常: {e}")

    if os.path.exists(EXACT_FRAMES_FILE):
        raw_dict = json.load(open(EXACT_FRAMES_FILE, 'r', encoding='utf-8'))
        LS_EXACT_FRAMES = {int(k): bytes.fromhex(v) for k, v in raw_dict.items()}
        log(f"[INIT] 载入 LS 真实协议帧: {len(LS_EXACT_FRAMES)} 帧 (Frame #0..#9)")

    world_manifest = {
        "hub_live":   {"name": "实测真官服主城", "port": 37012, "terrain_mode": "hybrid_hub",   "biome": "hub_outer",  "pri": "adventure2_live_primary.raw", "aux": ["adventure2_live_aux.raw", os.path.join(BASE_DIR, "world_assets_scraped", "world_stream_37025.raw")]},
        "hub":        {"name": "经典主城大厅",   "port": 37017, "terrain_mode": "raw",          "biome": "hub",        "pri": "hub_primary.raw",             "aux": "hub_aux.raw"},
        "adv_live":   {"name": "断裂高地 (主世界)", "port": 37021, "terrain_mode": "hybrid_world", "biome": "highlands",  "pri": "adventure_live_primary.raw",  "aux": os.path.join(BASE_DIR, "world_assets_scraped", "world_20261122_uber7_37029.raw")},
        "adventure":  {"name": "中世纪高原 (新手)", "port": 37020, "terrain_mode": "hybrid_world", "biome": "highlands",  "pri": "adventure_primary.raw",       "aux": os.path.join(BASE_DIR, "world_assets_scraped", "world_20261122_novice_37030.raw")},
        "tundra":     {"name": "永冻界",         "port": 37030, "terrain_mode": "proc",         "biome": "tundra",     "pri": "adventure_live_primary.raw",  "aux": ""},
        "jurassic":   {"name": "侏罗纪丛林",     "port": 37031, "terrain_mode": "proc",         "biome": "jurassic",   "pri": "adventure_live_primary.raw",  "aux": ""},
        "dragonfire": {"name": "龙火山峰",       "port": 37022, "terrain_mode": "proc",         "biome": "dragonfire", "pri": "adventure_live_primary.raw",  "aux": ""},
        "candoria":   {"name": "糖果世界",       "port": 37023, "terrain_mode": "proc",         "biome": "candoria",   "pri": "adventure_live_primary.raw",  "aux": ""},
        "neoncity":   {"name": "霓虹城",         "port": 37024, "terrain_mode": "proc",         "biome": "neoncity",   "pri": "adventure_live_primary.raw",  "aux": ""},
        "adv2_live":  {"name": "妖精森林",       "port": 37025, "terrain_mode": "proc",         "biome": "faeforest",  "pri": "adventure_live_primary.raw",  "aux": ""},
        "cursedvale": {"name": "诅咒峡谷",       "port": 37026, "terrain_mode": "proc",         "biome": "cursedvale", "pri": "adventure_live_primary.raw",  "aux": ""},
        "desert":     {"name": "沙漠边境",       "port": 37027, "terrain_mode": "proc",         "biome": "desert",     "pri": "adventure_live_primary.raw",  "aux": ""},
        "spires":     {"name": "蓬丘仙境",       "port": 37028, "terrain_mode": "proc",         "biome": "spires",     "pri": "adventure_live_primary.raw",  "aux": ""},
        "geode":      {"name": "晶洞地表",       "port": 37029, "terrain_mode": "hybrid_world", "biome": "geode",      "pri": "adventure_live_primary.raw",  "aux": os.path.join(BASE_DIR, "world_assets_scraped", "world_20261122_geode_37019.raw")},
        "club":       {"name": "公会领地",       "port": 37014, "terrain_mode": "proc",         "biome": "club",       "pri": "club_primary.raw",            "aux": ""},
        "shadow":     {"name": "暗影海岸",       "port": 37011, "terrain_mode": "hybrid_world", "biome": "shadow",     "pri": "shadow_primary.raw",          "aux": os.path.join(BASE_DIR, "world_assets_scraped", "world_20261122_everdark_37033.raw")},
        "drowned":    {"name": "浸没世界",       "port": 37002, "terrain_mode": "proc",         "biome": "drowned",    "pri": "adventure_live_primary.raw",  "aux": ""},
    }

    skip_pri_raw = os.environ.get("TROVE_PRIMARY_SYNTH", "1") == "1"
    skip_aux_raw = os.environ.get("TROVE_PROC_TERRAIN", "1") == "1"

    for key, info in world_manifest.items():
        pri_path = os.path.join(ASSETS_DIR, info["pri"]) if info.get("pri") else ""
        aux_rel = info.get("aux", "")
        if isinstance(aux_rel, (list, tuple)):
            aux_paths = [os.path.join(ASSETS_DIR, r) if not os.path.isabs(r) else r for r in aux_rel if r]
            aux_path = ";".join(aux_paths)
        else:
            aux_path = (os.path.join(ASSETS_DIR, aux_rel) if not os.path.isabs(aux_rel) else aux_rel) if aux_rel else ""
        t_mode = info.get("terrain_mode", "raw")
        pri_frames = []
        pri_plains = []
        aux_frames = []
        aux_b = b""
        if not skip_pri_raw and pri_path and os.path.exists(pri_path):
            pri_b = open(pri_path, 'rb').read()
            # 解成 (flag, 明文)：发送时现场加密，才能安全插入自造消息
            pri_plains = twn_stream.decrypt_frames(pri_b)
            if DROP_MOTION:
                try:
                    import world_replay
                    pri_plains, _st = world_replay.build_playout(pri_b, drop_motion=True)
                    log(f"[INIT] [{key}] 已剔除录制运动广播: 保留 {_st['kept']} 条 / "
                        f"丢弃 {_st['dropped']} 条 → 重建 {_st['rebuilt_frames']} 帧")
                except Exception as e:
                    log(f"[WARN] [{key}] 运动过滤失败，回退原样回放: {e}")
                    pri_plains = twn_stream.decrypt_frames(pri_b)
            pri_frames = pri_plains

        first_aux = aux_path.split(";")[0] if aux_path else ""
        if t_mode not in ("proc", "hybrid_hub", "hybrid_world") and not skip_aux_raw and first_aux and os.path.exists(first_aux):
            aux_b = open(first_aux, 'rb').read()
            aux_frames = slice_raw_frames(aux_b)

        aux_total, aux_distinct = _aux_chunk_stats(aux_b) if aux_frames else (0, 0)

        WORLD_DATA[key] = {
            "key": key,
            "name": info["name"],
            "port": info["port"],
            "terrain_mode": t_mode,
            "biome": info.get("biome", "highlands"),
            "aux_path": aux_path,
            "primary_frames": pri_frames,
            "primary_plains": pri_plains,
            "aux_frames": aux_frames
        }
        mode_tag = (
            f"混合主城[{info.get('biome', '')}]" if t_mode == "hybrid_hub"
            else (f"混合实测[{info.get('biome', '')}]" if t_mode == "hybrid_world"
                  else (f"程序化[{info.get('biome', '')}]" if t_mode == "proc" else f"体素流 {len(aux_frames)} 帧"))
        )
        w_prof = world_state.get_world_difficulty_profile(info["port"], key)
        log(f"[INIT] 挂载世界 [{key} - {info['name']}] (:{info['port']}, {w_prof['label']} · PR {w_prof['pr']}): {mode_tag}")

    primary_synth.WORLD_EVENT_ANNOUNCE_CB = announce_world_event
    club_edit_path = os.path.join(BASE_DIR, "data", "world_edits", "club_world_voxels.json")
    n_club_ovr = world_terrain.register_world_override_persistence(37014, club_edit_path)
    log(f"[INIT] 公会世界持久建造方块已加载: {n_club_ovr} 块 ({club_edit_path})")


def get_world_for_port(port):
    if port == 37010:
        return WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
    for w in WORLD_DATA.values():
        if w["port"] == port:
            return w
    return WORLD_DATA.get("adventure")


# =========================================================================
# 1. HTTP 认证服务 (:80)
# =========================================================================
def handle_http(conn, addr):
    try:
        conn.settimeout(5.0)
        buf = b''
        while b'\r\n\r\n' not in buf and len(buf) < 65536:
            chunk = conn.recv(8192)
            if not chunk: break
            buf += chunk
        if not buf: return

        idx = buf.find(b'\r\n\r\n')
        head = buf[:idx]
        rest = buf[idx + 4:]
        lines = head.decode('utf-8', 'replace').split('\r\n')
        req_line = lines[0]
        parts = req_line.split()
        method = parts[0] if parts else 'GET'
        path = parts[1] if len(parts) > 1 else '/'

        cl = 0
        for l in lines[1:]:
            if l.lower().startswith('content-length:'):
                try: cl = int(l.split(':', 1)[1].strip())
                except Exception: cl = 0

        while len(rest) < cl:
            chunk = conn.recv(65536)
            if not chunk: break
            rest += chunk

        now_ts = int(time.time())
        now_str = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now_ts))
        exp_ts = now_ts + 86400 * 365

        req_user = ""
        req_pw = ""
        req_ticket = ""
        if "?" in path:
            qs = urllib.parse.parse_qs(path.split("?", 1)[1])
            req_ticket = (qs.get("ticket") or [""])[0]
            req_user = (qs.get("user") or qs.get("username") or qs.get("email") or [""])[0]
            req_pw = (qs.get("password") or [""])[0]
        if rest:
            body_txt = rest.decode("utf-8", "replace").strip()
            if body_txt.startswith("{"):
                try:
                    jobj = json.loads(body_txt)
                    if isinstance(jobj, dict):
                        req_user = req_user or str(jobj.get("username") or jobj.get("user") or jobj.get("email") or "")
                        req_pw = req_pw or str(jobj.get("password") or "")
                        req_ticket = req_ticket or str(jobj.get("ticket") or "")
                except Exception:
                    pass
            else:
                try:
                    pqs = urllib.parse.parse_qs(body_txt)
                    req_user = req_user or (pqs.get("username") or pqs.get("user") or pqs.get("email") or [""])[0]
                    req_pw = req_pw or (pqs.get("password") or [""])[0]
                    req_ticket = req_ticket or (pqs.get("ticket") or [""])[0]
                except Exception:
                    pass

        acct, auth_ok = resolve_or_create_account(req_user, req_pw, req_ticket, peer_ip=addr[0])
        user = str(acct["username"])
        acct_id = int(acct["account_id"])
        acct_ticket = str(acct["ticket"])

        adv_host = _advertise_host(conn)
        adv_ls = f"{adv_host}:{LS_PORTS[0]}"

        ticket_data = {
            "ticket": acct_ticket,
            "account": {
                "accountId": acct_id,
                "email": user,
                "username": user,
                "displayName": user,
                "accountStatus": "ACTIVE",
                "accountCurrency": "USD",
                "accountModifiedDate": now_str,
                "channelHandle": "TROVELIVE",
            },
            "expiration": exp_ts,
            "ipAddress": adv_host,
            "loginDate": now_str,
            "ticketModifiedDate": now_str,
        }

        account_data = {
            "accountId": acct_id,
            "email": user,
            "username": user,
            "displayName": user,
            "accountStatus": "ACTIVE",
            "accountCurrency": "USD",
            "accountModifiedDate": now_str,
            "channelHandle": "TROVELIVE",
            "entitlements": [
                {
                    "accountEntitlementId": acct_id,
                    "entitlementId": 1,
                    "entitlementCode": "TROVELIVE",
                    "channel": "TROVELIVE",
                    "accountEntitlementStatus": "ACTIVE",
                    "entitlementAmount": 1,
                    "modifiedDate": now_ts,
                    "honorChannelSlot": True,
                }
            ],
        }

        xml_str = (
            f'<?xml version="1.0" encoding="UTF-8"?>'
            f'<authTicket>'
            f'<ticket loginDate="{now_str}" ticketModifiedDate="{now_str}" expiration="{exp_ts}" '
            f'mobileKeyAvailable="false" authenticatedWithMobileKey="false" ipAddress="{adv_host}" '
            f'ipSensitivity="0" platformServerId="0">'
            f'<loginDate>{now_str}</loginDate>'
            f'<ticketModifiedDate>{now_str}</ticketModifiedDate>'
            f'<expiration>{exp_ts}</expiration>'
            f'<mobileKeyAvailable>false</mobileKeyAvailable>'
            f'<authenticatedWithMobileKey>false</authenticatedWithMobileKey>'
            f'<ipAddress>{adv_host}</ipAddress>'
            f'<ipSensitivity>0</ipSensitivity>'
            f'<platformServerId>0</platformServerId>'
            f'{acct_ticket}'
            f'</ticket>'
            f'<account>'
            f'<accountId>{acct_id}</accountId>'
            f'<email>{user}</email>'
            f'<username>{user}</username>'
            f'<displayName>{user}</displayName>'
            f'<accountStatus>ACTIVE</accountStatus>'
            f'<accountCurrency>USD</accountCurrency>'
            f'<accountModifiedDate>{now_str}</accountModifiedDate>'
            f'<channelHandle>TROVELIVE</channelHandle>'
            f'<optInChannels></optInChannels>'
            f'<accountEntitlements></accountEntitlements>'
            f'</account>'
            f'</authTicket>'
        )

        if not auth_ok:
            err_payload = json.dumps({"Result": 1, "error": "Invalid credentials"}, ensure_ascii=False).encode("utf-8") if "format=json" in path else b'<?xml version="1.0" encoding="UTF-8"?><error>Invalid credentials</error>'
            err_ct = "application/json; charset=utf-8" if "format=json" in path else "text/xml; charset=utf-8"
            conn.sendall((f"HTTP/1.1 401 Unauthorized\r\nContent-Type: {err_ct}\r\nContent-Length: {len(err_payload)}\r\nConnection: close\r\n\r\n").encode("utf-8") + err_payload)
            log(f"[HTTP] {addr[0]}:{addr[1]} -> 401 密码校验失败 user={user}")
            return

        if "format=json" in path:
            d = {
                "Result": 0,
                "ServerAddress": adv_ls,
                "ticket": acct_ticket,
                "accountId": acct_id,
                "username": user,
                "authTicket": {"ticket": ticket_data, "account": account_data},
            }
            payload = json.dumps(d, ensure_ascii=False).encode('utf-8')
            ct_type = "application/json; charset=utf-8"
        else:
            payload = f"Signature: LOCAL\n{xml_str}".encode('utf-8')
            ct_type = "text/xml; charset=utf-8"

        resp = (
            f"HTTP/1.1 200 OK\r\n"
            f"Content-Type: {ct_type}\r\n"
            f"X-trionworlds-version: STABLE-103-461\r\n"
            f"Content-Length: {len(payload)}\r\n"
            f"Connection: close\r\n\r\n"
        ).encode('utf-8') + payload

        conn.sendall(resp)
        log(f"[HTTP] {addr[0]}:{addr[1]} → 200 OK ({len(payload)}B) user={user} aid={acct_id} ticket={acct_ticket} path={path}")
    except Exception as e:
        log(f"[HTTP] 异常: {e}")
    finally:
        try: conn.close()
        except Exception: pass


# =========================================================================
# 2. 登录服务器 (:6560 等)
# =========================================================================
ACTIVE_LS_CONNECTIONS = []

_PRIME_LEVEL_PORT = {
    0: 37020,   # rank0: 中世纪高原 / 新手和平丘陵
    1: 37030,   # rank1: 永冻界 (tundra)
    2: 37026,   # rank2: 诅咒峡谷 (cursedvale)
    3: 37027,   # rank3: 沙漠边境 (desert)
    4: 37025,   # rank4: 妖精森林世界 (adv2_live 实测妖精森林)
    5: 37023,   # rank5: 糖果世界 (candoria)
    6: 37024,   # rank6: 霓虹城世界 (neoncity)
    7: 37031,   # rank7: 侏罗纪丛林世界 (jurassic)
    8: 37022,   # rank8: 龙火山峰世界 (dragonfire)
    9: 37028,   # rank9: 蓬丘仙境世界 (spires)
    10: 37021,  # rank10: 断裂高地世界 (adv_live Uber-7)
    11: 37021,  # rank11: 主世界 永夜(11)
    12: 37021,  # rank12: 主世界 漆黑夜幕(12)
    13: 37021,  # rank13: 主世界 暗无天日(13)
    14: 37021,  # rank14: 主世界 深不可测(14)
    15: 37011,  # rank15: 无间邪影(15) ($atlas_maxuber_world)
}


def resolve_atlas_target_port(h: int, body_bytes: bytes, *, return_detail: bool = False):
    """Map LS WorldAtlas / WorldSelect request to target world server port."""
    raw = body_bytes or b""

    def _extract_twn_fields(buf, ints_out, strs_out, start=0, depth=0):
        pos = start
        n = len(buf)
        while pos < n:
            tag_b = buf[pos]
            pos += 1
            if tag_b == 0x0F:
                return pos
            fid = tag_b >> 3
            wt = tag_b & 7
            if wt == 0:
                ints_out.setdefault(fid, 0)
            elif wt == 1:
                ints_out.setdefault(fid, 1)
            elif wt == 2:
                u, pos = world_state.pc.uleb_dec(buf, pos)
                ints_out.setdefault(fid, world_state.pc.zz_dec(u))
            elif wt == 3:
                u, pos = world_state.pc.uleb_dec(buf, pos)
                ints_out.setdefault(fid, int(u))
            elif wt == 4:
                if pos + 4 > n:
                    break
                ints_out.setdefault(fid, struct.unpack_from("<I", buf, pos)[0])
                pos += 4
            elif wt == 5:
                if pos + 8 > n:
                    break
                pos += 8
            elif wt == 6:
                ln, pos = world_state.pc.uleb_dec(buf, pos)
                if ln < 0 or pos + ln > n:
                    break
                raw_s = buf[pos:pos + ln]
                pos += ln
                if ln >= 2 and all(32 <= b < 127 for b in raw_s):
                    strs_out.setdefault(fid, raw_s.decode("ascii", "ignore"))
            elif wt == 7:
                if pos + 4 > n or depth >= 3:
                    break
                pos = _extract_twn_fields(buf, ints_out, strs_out, start=pos + 4, depth=depth + 1)
            else:
                break
        return pos

    ints_by_fid: dict[int, int] = {}
    strs_by_fid: dict[int, str] = {}
    try:
        decoded_inner = False
        if len(raw) >= 2 and raw[0] == 0x0E:
            ln, p = world_state.pc.uleb_dec(raw, 1)
            if ln > 0 and p + ln <= len(raw):
                _extract_twn_fields(raw[p:p + ln], ints_by_fid, strs_by_fid)
                decoded_inner = True
        if not decoded_inner:
            _extract_twn_fields(raw, ints_by_fid, strs_by_fid)
    except Exception:
        pass

    # Match world/portal identifiers ONLY against clean ASCII string fields (never fid=9 binary cookie)
    text_fields = [
        v.lower()
        for k_f, v in sorted(strs_by_fid.items(), key=lambda kv: (0 if kv[0] == 5 else 1, kv[0]))
        if k_f != 9
    ]
    asc_str = " ".join(text_fields)
    if asc_str:
        for kw, p in (
            ("flood_lava", 37022), ("floodlava", 37022), ("igneous", 37022), ("dragon", 37022),
            ("adventure2portal_flood", 37002), ("adventure2_flood", 37002), ("drowned", 37002), ("pirate", 37002), ("treasure", 37002),
            ("adventure2portal_shadow", 37011), ("adventure2_shadow", 37011), ("shadowtower", 37011), ("everdark", 37011), ("shadow", 37011), ("stlobby", 37011),
            ("adventure2portal_magic", 37025), ("adventure2_magic", 37025), ("fae", 37025),
            ("adventure2portal_highlands", 37028), ("adventure2_highlands", 37028), ("cursed_skylands", 37028), ("skylands", 37028), ("skyrealm", 37028), ("spire", 37028),
            ("geode", 37029), ("delve", 37029),
            ("permafrost", 37030), ("tundra", 37030), ("frost", 37030),
            ("jurassic", 37031), ("dinosaur", 37031), ("jungle", 37031),
            ("candy", 37023), ("candoria", 37023),
            ("neon", 37024),
            ("undead", 37026), ("cursed", 37026),
            ("desert", 37027), ("frontier", 37027),
            ("club", 37014),
            ("novice", 37020), ("tutorial", 37020), ("peaceful", 37020),
            ("highlands", 37021), ("prime", 37021), ("giantlands", 37021), ("medieval", 37020),
            ("hub", 37012),
        ):
            if kw in asc_str:
                detail = f"decode str={kw} fids={ints_by_fid}"
                return (p, detail) if return_detail else p

    # Official Prime world enum in fid=0 (-3..-18 map cleanly to rank 0..15, including rank 0 where f4 is omitted)
    f0_val = ints_by_fid.get(0)
    if f0_val is not None and -18 <= f0_val <= -3:
        rank_from_f0 = -f0_val - 3
        p = _PRIME_LEVEL_PORT.get(rank_from_f0)
        if p is not None:
            detail = f"decode f0={f0_val}->rank={rank_from_f0} fids={ints_by_fid}"
            return (p, detail) if return_detail else p

    z_lvl = None
    m_zl = re.search(r"\b(?:a|rank|zonelevel_)(\d{1,2})\b", asc_str)
    if m_zl:
        z_lvl = int(m_zl.group(1))
    elif 4 in ints_by_fid and 0 <= ints_by_fid[4] <= 15:
        z_lvl = ints_by_fid[4]
    elif 3 in ints_by_fid and 0 <= ints_by_fid[3] <= 15:
        z_lvl = ints_by_fid[3]
    if z_lvl is not None and z_lvl in _PRIME_LEVEL_PORT:
        p = _PRIME_LEVEL_PORT[z_lvl]
        detail = f"decode zone_level={z_lvl} fids={ints_by_fid}"
        return (p, detail) if return_detail else p

    has_geode_hash = (h == 0x0630e40d) or (b"\x0d\xe4\x30\x06" in raw)
    has_atlas_hash = (h in (0x0354e120, 0x1ad3c2a0)) or (b"\x20\xe1\x54\x03" in raw) or (b"\xa0\xc2\xd3\x1a" in raw)
    if has_geode_hash:
        detail = f"geode hash fids={ints_by_fid}"
        return (37029, detail) if return_detail else 37029
    if has_atlas_hash:
        detail = f"generic atlas hash fids={ints_by_fid} strs={strs_by_fid!r}"
        return (37020, detail) if return_detail else 37020
    return (None, "") if return_detail else None


def serve_ls(conn, addr):
    tag = f"LS:{addr[1]}"
    dec = AES.new(KEY, AES.MODE_CFB, iv=IV, segment_size=128)
    enc = AES.new(KEY, AES.MODE_CFB, iv=IV, segment_size=128)

    # ★ 国服严格模式（TROVE_CN_LS_STRICT=1，默认关闭 → 461 路径完全不变）：
    #   国服登录链比 461 长（authTicket + 多轮 0x01fd6bcc），0.35s 就把
    #   「世界分配」抢在登录请求之前发出去，客户端会丢帧并直接退出。
    #   打开后：上行全量打点 + 超时从 0.35s 放宽到 8s，由客户端请求驱动。
    cn_ls_strict = os.environ.get('TROVE_CN_LS_STRICT', '0') == '1'
    # ★ TROVE_CN_LS_SEQ=1：按 login_20261109_1538.pcapng 解密出的真实 S2C 帧序
    #   #0 #1 #2 → #3 → #4 → #5 → #6 → #7 → #8 → #9(心跳)，且每帧只发一次。
    #   v26 现行逻辑把 #4 发了两遍、#6 排到最后，国服状态机会停住。
    cn_seq_mode = (cn_ls_strict and os.environ.get('TROVE_CN_LS_SEQ', '') == '1')
    # ★ TROVE_CN_LS_HB：LS 心跳间隔（默认 5.0s，461 不变）。
    #   国服客户端最后一次上行在 ~0.1s，3s 后即 rc=0 退出；
    #   若其 LS 空闲超时 <5s，首个心跳还没发就已经断了。
    try:
        ls_hb_interval = float(os.environ.get('TROVE_CN_LS_HB', '5.0'))
    except ValueError:
        ls_hb_interval = 5.0
    # ★ TROVE_CN_LS_SILENT：诊断开关，用于区分「LS 会话 3.7s 超时」与
    #   「服务端下发的某个帧触发了客户端退出」。默认 0，461 路径完全不变。
    #   0=正常 / 1=完全不发任何 S2C 帧 / 2=只发握手 #0..#2 /
    #   3=握手 + 配置应答 #3/#4，但不发世界分配 #5..#9 与心跳
    try:
        ls_silent = int(os.environ.get('TROVE_CN_LS_SILENT', '0'))
    except ValueError:
        ls_silent = 0
    # ★ TROVE_CN_LS_ALLOW：SILENT 模式下按帧号放行（逗号分隔，如 0,1,2,3,4,5）。
    #   用于逐帧二分「哪一帧触发了客户端退出」，仅在 ls_silent>=1 时生效。
    try:
        ls_allow = {int(x) for x in os.environ.get('TROVE_CN_LS_ALLOW', '').split(',')
                    if x.strip()}
    except ValueError:
        ls_allow = set()
    # ★ TROVE_CN_LS_F5_MODE：Frame#5 变体，用于拆出触发退出的那条记录。
    #   0=原样 / 1=去掉最后一条(世界地址) / 2=只发最后一条 /
    #   3=地址改 127.0.0.1:37010(等长) / 5=地址改 15 个 'x'(等长) /
    #   6=地址后所有字节清零 / 7=只清尾部 hash / 8=地址改 127.0.0.2:37021 /
    #   9=破坏字符串长度前缀(0f→10) / 10=该记录 msgId 改 0x0ab913fb
    try:
        ls_f5_mode = int(os.environ.get('TROVE_CN_LS_F5_MODE', '0'))
    except ValueError:
        ls_f5_mode = 0
    ls_t0 = time.time()
    ls_c2s_count = [0]
    ls_s2c_count = [0]
    ls_seen = []
    # ★ TROVE_CN_LS_CFG_REPLY=1（默认关闭，461 完全不受影响）：
    #   国服客户端把 39B 频道请求发了两遍（hash 0x76a1bf8c），说明 v26 回给它的是
    #   「世界分配突发」而不是它要的那条配置记录。打开后：按请求尾部的 13 <hash>
    #   在原 14 条 0x0add4d4e 记录里查表精确回包，并把世界分配延后 0.45s 再推。
    cfg_reply = os.environ.get('TROVE_CN_LS_CFG_REPLY', '') == '1'

    # ★ TROVE_CN_LS_DELAY=<秒>（默认 0，461 完全不受影响）：
    #   收到握手后先等这么久再发 LS 帧。用途：让外部探针有足够时间把 inline hook
    #   装进客户端，否则 0.1s 内就把 LS 跑完，任何「消息是否被派发」的观测都是在
    #   hook 装好之前发生的 → 结论全不可靠（2026-11-12 发现的探针时序缺陷）。
    try:
        ls_delay = float(os.environ.get('TROVE_CN_LS_DELAY', '0') or 0)
    except ValueError:
        ls_delay = 0.0

    def _iter_records():
        """把 LS_EXACT_FRAMES 里所有 0x0add4d4e 记录按 尾部署 hash 建索引。"""
        m = {}
        for _k, fr in LS_EXACT_FRAMES.items():
            off = 0
            while off + 4 <= len(fr):
                plen = struct.unpack_from('<I', fr, off)[0]
                if plen <= 8 or off + 4 + plen > len(fr):
                    break
                if struct.unpack_from('<I', fr, off + 4)[0] == 0x0add4d4e:
                    body = fr[off + 8:off + 4 + plen]
                    hp = body.rfind(b'\x13')
                    if 0 < hp and hp + 5 <= len(body):
                        m.setdefault(struct.unpack_from('<I', body, hp + 1)[0], body)
                off += 4 + plen
        return m

    cfg_recs = _iter_records() if cfg_reply else {}
    if cfg_reply:
        log(f"[{tag}] [LS_CFG] 记录索引 {len(cfg_recs)} 条: "
            + ', '.join('0x%08x' % h for h in sorted(cfg_recs)))
    world_sched = [False]

    def _req_hash(b):
        hp = b.rfind(b'\x13')
        if 0 < hp and hp + 5 <= len(b):
            return struct.unpack_from('<I', b, hp + 1)[0]
        return None

    def _sched_world(delay=0.45):
        if world_sched[0]:
            return
        world_sched[0] = True
        tw = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
        port = tw["port"] if tw else 37020

        def _go():
            try:
                log(f"[{tag}] [LS_CFG] 配置应答完毕 → 延迟推世界分配 :{port}")
                trigger_world_switch(port)
            except Exception as e:
                log(f"[{tag}] [LS_CFG] 世界分配异常: {e}")

        threading.Timer(delay, _go).start()

    buf = b''
    greeted = [False]   # 收到第一字节才算真客户端（探活连接一个字节都不发）
    conn.settimeout(0.5)
    stage = 0
    c2s_req_count = 0
    last_req_time = 0.0
    world_sent = False
    logged_in_once = False
    switch_seq = 0
    last_switch_ts = 0.0
    last_switch_port = None
    world_attempted = [False]   # 仅 SILENT 模式用于防止世界分配阶段重复执行
    last_hb = time.time()

    ls_send_lock = threading.Lock()

    def send_raw_frame(frame_bytes, flag=0, idx=None, force=False):
        if ls_silent >= 1 and not force:
            # 放行表 = TROVE_CN_LS_ALLOW ∪ level 内置帧（2: 握手 / 3: 配置）。
            # idx 由 send_f5 显式给出（Frame#5 改写后内容已变，无法按字节匹配）；
            # 其余帧按内容反查帧号。注入消息 / 未知帧一律抑制。
            permitted = set(ls_allow)
            if ls_silent >= 2:
                permitted.update((0, 1, 2))
            if ls_silent >= 3:
                permitted.update((3, 4))
            if idx is None:
                idx = next((k for k, v in LS_EXACT_FRAMES.items()
                            if frame_bytes == v), None)
            if idx not in permitted:
                if cn_ls_strict:
                    log(f"[{tag}] [LS_SILENT] 抑制 S2C 帧 #{idx} len={len(frame_bytes)} "
                        f"(level={ls_silent} allow={sorted(permitted)} "
                        f"head={frame_bytes[:10].hex()})")
                return
        with ls_send_lock:
            ct = enc.encrypt(frame_bytes)
            hdr = struct.pack('<IB', len(ct), flag)
            conn.sendall(hdr + ct)
            if cn_ls_strict:
                ls_s2c_count[0] += 1
                log(f"[{tag}] [LS_S2C] → 第 {ls_s2c_count[0]} 帧 len={len(frame_bytes)} "
                    f"flag={flag} head={frame_bytes[:10].hex()}")

    def apply_f5_variant(frame, addr_off, addr_len):
        """Frame#5 变体：按 ls_f5_mode 替换地址串 / 重组 4 条配置记录。
        Frame#5 = 4 条 [u32 plen][u32 msgId][body] + 15B padding；
        最后一条才是含 127.0.0.1:port 的世界地址记录。"""
        if ls_f5_mode in (3, 5) and addr_off != -1:
            repl = b'127.0.0.1:37010' if ls_f5_mode == 3 else b'x' * addr_len
            repl = repl[:addr_len].ljust(addr_len, b'x')
            frame = frame[:addr_off] + repl + frame[addr_off + addr_len:]
        if ls_f5_mode not in (1, 2, 6, 7, 8, 9, 10, 11, 12, 13, 14):
            return frame
        msgs, off = [], 0
        while off + 4 <= len(frame):
            plen = struct.unpack_from('<I', frame, off)[0]
            if plen <= 0 or off + 4 + plen > len(frame):
                break
            msgs.append(frame[off:off + 4 + plen])
            off += 4 + plen
        tail = frame[off:]                      # padding（末字节 = pad len）

        # ★ mode 6..10：只改最后一条（世界地址）记录的内部字节，帧长不变。
        #   Ghidra 实测：FUN_00c1e1d0 是 0x0ab913fb 的回调，读 param_3+8 错误码、
        #   +0xc 起 "IP:port" 交给 FUN_008f6ef0(getaddrinfo)、+0x20/+0x24，
        #   FUN_00bf1110 一直读到 +0x44。逐字段定位「合法地址后失败」的触发字节。
        if ls_f5_mode >= 6 and msgs:
            rec = bytearray(msgs[-1])
            a = rec.find(b'127.0.0.1:')
            note = ''
            if a >= 0:
                if ls_f5_mode == 6:
                    n = 0
                    for i in range(a + addr_len, len(rec) - 1):
                        rec[i] = 0
                        n += 1
                    note = f'地址后 {n}B 全部清零'
                elif ls_f5_mode == 7:
                    for i in range(a + addr_len, len(rec) - 6):
                        if rec[i] == 0x13:
                            for j in range(i + 1, min(i + 6, len(rec))):
                                rec[j] = 0
                            note = f'尾部 hash @{i} 清零'
                            break
                elif ls_f5_mode == 8:
                    repl = b'127.0.0.2:37021'[:addr_len].ljust(addr_len, b'0')
                    rec[a:a + addr_len] = repl
                    note = '地址改 127.0.0.2:37021'
                elif ls_f5_mode == 9:
                    p = rec.rfind(b'\x0e\x0f', 0, a)
                    if p >= 0:
                        rec[p + 1] = 0x10
                        note = f'字符串长度 @{p+1} 0f→10'
                elif ls_f5_mode == 10:
                    struct.pack_into('<I', rec, 4, 0x0ab913fb)
                    note = 'msgId 0x0add4d4e → 0x0ab913fb'
                elif ls_f5_mode in (11, 12, 13, 14):
                    # 地址后 15B 会话块精细二分：
                    #   11=前 6B 清零 / 12=后 9B 清零 / 13=只清首字节 /
                    #   14=15B 全改成 0x01（区分「清零」与「破坏数据内容」）
                    lo = a + addr_len
                    rng = (range(lo, lo + 6) if ls_f5_mode == 11 else
                           range(lo + 6, lo + 15) if ls_f5_mode == 12 else
                           range(lo, lo + 1) if ls_f5_mode == 13 else
                           range(lo, lo + 15))
                    for i in rng:
                        if i < len(rec) - 1:
                            rec[i] = 0 if ls_f5_mode != 14 else 1
                    note = ('地址后 %sB %s' %
                            ('前6' if ls_f5_mode == 11 else
                             '后9' if ls_f5_mode == 12 else
                             '首1' if ls_f5_mode == 13 else '全15',
                             '改成 0x01' if ls_f5_mode == 14 else '清零'))
            if note:
                msgs[-1] = bytes(rec)
                out = b''.join(msgs) + tail
                log(f"[{tag}] [LS_F5] mode={ls_f5_mode} {note}，"
                    f"帧长 {len(frame)} → {len(out)}")
                return out
            return frame

        if ls_f5_mode == 1 and len(msgs) >= 2:
            parts = msgs[:-1]                  # 去掉世界地址记录
        elif msgs:
            parts = msgs[-1:]                  # 只留世界地址记录
        else:
            parts = msgs
        out = b''.join(parts) + tail
        log(f"[{tag}] [LS_F5] mode={ls_f5_mode} 原 {len(msgs)} 条记录 → "
            f"保留 {len(parts)} 条，帧长 {len(frame)} → {len(out)}")
        return out

    def send_f5(target_port, world_id=-42321):
        """Frame#5：频道分配 + 世界服地址（支持任意长度 IP:Port 与 WORLD_PORT_OFFSET）。"""
        if 5 not in LS_EXACT_FRAMES:
            return False
        f5 = LS_EXACT_FRAMES[5]
        adv_host = _advertise_host(conn)
        wire_port = int(target_port) + WORLD_PORT_OFFSET
        new_str = f"{adv_host}:{wire_port}".encode("ascii")
        addr_off = f5.find(b"127.0.0.1:")
        if addr_off != -1 and len(new_str) == 15 and int(world_id) == -42321 and ls_f5_mode != 0:
            f5_patched = apply_f5_variant(f5[:addr_off] + new_str + f5[addr_off + 15:], addr_off, 15)
        else:
            plain_no_pad = twn_stream.strip_padding(f5)
            msgs = []
            pos_m = 0
            while pos_m + 4 <= len(plain_no_pad):
                sz_m = struct.unpack_from("<I", plain_no_pad, pos_m)[0]
                if sz_m < 4 or pos_m + 4 + sz_m > len(plain_no_pad):
                    break
                msgs.append(plain_no_pad[pos_m:pos_m + 4 + sz_m])
                pos_m += 4 + sz_m
            if len(msgs) >= 4:
                wid_int = int(world_id)
                wid_s = str(wid_int).encode("ascii")
                if wid_int != -42321 and len(wid_s) == 6:
                    for mi in (1, 2):
                        if b"-42321" in msgs[mi]:
                            msgs[mi] = msgs[mi].replace(b"-42321", wid_s)
                wid_enc = _twn_uleb_enc(_twn_zz_enc(wid_int))
                wa_dyn = (
                    b"\x0e" + _twn_uleb_enc(len(new_str)) + new_str
                    + b"\x12" + wid_enc
                    + bytes.fromhex("1e012a230a32013b200f")
                )
                # build_rpc_s2c() returns a padded standalone frame; MUST strip its padding
                # before concatenating into Frame#5, otherwise inner 00..pad bytes remain after
                # outer unpadding and permanently desync Trove.exe's StreamReader (0x00724f10)!
                msgs[-1] = twn_stream.strip_padding(build_rpc_s2c(0x0ab913fb, wa_dyn))
                raw_plain = b"".join(msgs)
                pad_len = 16 - (len(raw_plain) % 16)
                f5_patched = raw_plain + b"\x00" * (pad_len - 1) + bytes([pad_len])
                if ls_f5_mode != 0:
                    ao = f5_patched.find(new_str)
                    f5_patched = apply_f5_variant(f5_patched, ao, len(new_str))
            else:
                f5_patched = f5
        plain_out_len = len(twn_stream.strip_padding(f5_patched))
        log(f"[{tag}] [LS] Frame#5 世界地址已改写为 {adv_host}:{wire_port} "
            f"(logical=:{target_port}, wid={world_id}, len={len(f5)}->{len(f5_patched)}, plain={plain_out_len})")
        send_raw_frame(f5_patched, idx=5)
        time.sleep(0.01)
        return ls_f5_mode != 1

    def inject_wa(target_port=None, world_id=-42321, already_in_f5=False):
        # ★ TROVE_CN_LS_EXTRA=1（默认关闭）：把国服 LS 订阅表里、461 官服抓包
        #   从不出现的那几条消息各发一次（空属性包 body=\x0f），看客户端是否
        #   只是缺其中一条。0x0a2f0061 / 0x01ae72b3 / 0x0b3e6c85 来源：
        #   0x7b158b..0x7b2f00 订阅表全量还原（见 memory 2026-11-12 日志）。
        if os.environ.get('TROVE_CN_LS_EXTRA', '') == '1':
            for mid, nm in ((0x0a2f0061, 'CN_X1'), (0x01ae72b3, 'CN_X2'),
                            (0x0b3e6c85, 'CN_X3'), (0x010bd186, 'LS_LoginFinished'),
                            (0x005be008, 'LS_RecvLogin'), (0x087ed254, 'LS_UserAck')):
                send_raw_frame(build_msg(mid, b'\x0f'), force=True)
                log(f"[{tag}] [CN_EXTRA] → 0x{mid:08x} {nm} body=0f")
                time.sleep(0.02)
        # ★ 国服专用实验开关 TROVE_CN_LS_WA（默认关闭，461 路径完全不受影响）
        #   客户端截图实测停在 "$LoadingStatus_LS_WorldAssigned"；Ghidra 里
        #   FUN_00bb02d0 读 result/GS 地址并连接世界服。461 抓包里该消息零出现。
        cn_wa = os.environ.get('TROVE_CN_LS_WA', '0')
        if not cn_wa or cn_wa == '0':
            return
        eff_port = int(target_port) if target_port is not None else int((WORLD_DATA.get(DEFAULT_WORLD_KEY) or {}).get("port", 37012))
        wire_port = eff_port + WORLD_PORT_OFFSET
        adv_host = _advertise_host(conn)
        wa_addr = f"{adv_host}:{wire_port}".encode("ascii")
        wid_enc = _twn_uleb_enc(_twn_zz_enc(int(world_id)))
        wa_dyn = (
            b"\x0e" + _twn_uleb_enc(len(wa_addr)) + wa_addr
            + b"\x12" + wid_enc
            + bytes.fromhex("1e012a230a32013b200f")
        )
        if adv_host == "127.0.0.1" and WORLD_PORT_OFFSET == 0 and target_port is None and int(world_id) == -42321 and os.environ.get('TROVE_CN_LS_WA_BODY', '').strip():
            wa_body = bytes.fromhex(os.environ['TROVE_CN_LS_WA_BODY'].strip())
        else:
            wa_body = wa_dyn
        if cn_wa == '2':   # 完整套件
            for mid, name in ((0x010bd186, 'LS_LoginFinished'),
                              (0x087ed254, 'LS_UserAck'),
                              (0x005be008, 'LS_RecvLogin')):
                send_raw_frame(build_rpc_s2c(mid, b'\x01\x0f'), force=True)
                log(f"[{tag}] [CN_WA] → 0x0add4d4e(0x{mid:08x}) {name}")
                time.sleep(0.01)
        bodies_raw = os.environ.get('TROVE_CN_LS_WA_BODIES', '').strip()
        if bodies_raw:
            for k, hx in enumerate(bodies_raw.split(',')):
                hx = hx.strip()
                if not hx:
                    continue
                try:
                    b = bytes.fromhex(hx)
                except ValueError:
                    log(f"[{tag}] [CN_WA] bad body#{k}: {hx[:40]}")
                    continue
                send_raw_frame(build_rpc_s2c(0x0ab913fb, b), force=True)
                log(f"[{tag}] [CN_WA] #{k} → 0x0add4d4e(0x0ab913fb) len={len(b)} body={b.hex()}")
                time.sleep(0.02)
            return
        force_dup = os.environ.get('TROVE_CN_LS_WA_FORCE_DUP', '0') == '1'
        if (not already_in_f5) or ls_f5_mode == 1 or force_dup:
            if ls_f5_mode != 0 or cn_wa == 'force' or (not already_in_f5):
                send_raw_frame(build_rpc_s2c(0x0ab913fb, wa_body), force=True)
                log(f"[{tag}] [CN_WA] → 0x0add4d4e(0x0ab913fb) LS_WorldAssigned "
                    f"addr={adv_host}:{wire_port} (logical=:{eff_port}) wid={world_id} body={wa_body.hex()} (mode={cn_wa})")
        elif cn_wa == 'force':
            log(f"[{tag}] [CN_WA] 跳过重复 0x0ab913fb (Frame#5 已含干净 LS_WorldAssigned addr={adv_host}:{wire_port} wid={world_id})")

    def _resolve_atlas_target_port(h, body_bytes):
        p, detail = resolve_atlas_target_port(h, body_bytes, return_detail=True)
        if p is not None and detail:
            log(f"[{tag}] [LS-Atlas] {detail} -> :{p}")
        return p

    world_meta = {"world_port": int((WORLD_DATA.get(DEFAULT_WORLD_KEY) or {}).get("port", 37012))}
    ls_identity = {
        "account_id": 1,
        "username": _sanitize_username(os.environ.get("TROVE_PLAYER_NAME", "cn_player")),
        "ticket": "LOCALTICKET-0001",
    }

    def trigger_world_switch(target_port, seq=False):
        nonlocal world_sent, stage, logged_in_once, switch_seq, last_switch_ts, last_switch_port
        if ls_silent >= 1:
            if world_attempted[0]:
                return
            world_attempted[0] = True
            world_sent = True
            log(f"[{tag}] [LS_SILENT] 世界分配阶段 allow={sorted(ls_allow)} "
                f"(level={ls_silent})")
        else:
            now_sw = time.time()
            if logged_in_once and ls_silent == 0 and not seq and (now_sw - last_switch_ts) < 1.5:
                log(f"[{tag}] [LS] 防抖忽略重复世界调度 -> :{target_port} ({now_sw - last_switch_ts:.2f}s)")
                return
            stage = 3
            world_sent = True
            log(f"[{tag}] ★★★ 触发向世界服 127.0.0.1:{target_port} 进行世界调度！"
                + ("（严格帧序）" if seq else ""))
        if logged_in_once and ls_silent == 0 and not seq:
            last_switch_ts = time.time()
            last_switch_port = int(target_port)
            switch_seq += 1
            wid = -42321 - ((switch_seq - 1) % 50000 + 1)
            world_meta["world_port"] = int(target_port)
            w_obj_sw = get_world_for_port(int(target_port))
            with _LS_CHAT_LOCK:
                if tag in ONLINE_LS_CLIENTS:
                    ONLINE_LS_CLIENTS[tag]["world_port"] = int(target_port)
                    ONLINE_LS_CLIENTS[tag]["world_id"] = wid
                    ONLINE_LS_CLIENTS[tag]["world_name"] = (w_obj_sw or {}).get("name", f":{target_port}")
            f5_has_wa = send_f5(target_port, world_id=wid)
            inject_wa(target_port=target_port, world_id=wid, already_in_f5=f5_has_wa)
            return
        logged_in_once = True
        world_meta["world_port"] = int(target_port)
        w_obj_sw0 = get_world_for_port(int(target_port))
        with _LS_CHAT_LOCK:
            if tag in ONLINE_LS_CLIENTS:
                ONLINE_LS_CLIENTS[tag]["world_port"] = int(target_port)
                ONLINE_LS_CLIENTS[tag]["world_id"] = -42321
                ONLINE_LS_CLIENTS[tag]["world_name"] = (w_obj_sw0 or {}).get("name", f":{target_port}")
        if os.environ.get('TROVE_CN_LS_WA', '0') == '1':
            send_raw_frame(build_rpc_s2c(0x010bd186, b'\x01\x0f'), force=True)
            log(f"[{tag}] [CN_WA] → 0x0add4d4e(0x010bd186) LS_LoginFinished (Field0=1 SUCCESS)")
            time.sleep(0.01)
        if seq:
            # 真实抓包帧序：#5(世界地址) → #6 → #7 → #8 → #9(心跳)
            f5_has_wa = send_f5(target_port, world_id=-42321)
            for k in (6, 7, 8, 9):
                if k in LS_EXACT_FRAMES:
                    send_raw_frame(LS_EXACT_FRAMES[k]); time.sleep(0.01)
        else:
            # v26 原有顺序（461 已验证可用，保持不变）
            f5_has_wa = send_f5(target_port, world_id=-42321)
            if 7 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[7]); time.sleep(0.01)
            if 8 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[8]); time.sleep(0.01)
            if 6 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[6])
        inject_wa(target_port=target_port, world_id=-42321, already_in_f5=f5_has_wa)

    def _ls_entry_record():
        w_init = get_world_for_port(int(world_meta["world_port"]))
        return {
            "tag": tag,
            "trigger": trigger_world_switch,
            "send_fn": send_raw_frame,
            "peer_ip": _peer_ip(conn),
            "account_id": int(ls_identity.get("account_id", 1)),
            "username": str(ls_identity.get("username", "cn_player")),
            "world_port": int(world_meta["world_port"]),
            "world_id": -42321,
            "world_name": (w_init or {}).get("name", "主城"),
            "channels": {"$Channel_World#-42321", "$Channel_Say#-42321", "Global_ExperiencedPlayers#en"},
        }

    ACTIVE_LS_CONNECTIONS.append(trigger_world_switch)
    with _LS_CHAT_LOCK:
        ONLINE_LS_CLIENTS[tag] = _ls_entry_record()

    try:
        while True:
            try:
                ch = conn.recv(65536)
            except socket.timeout:
                now = time.time()
                idle = now - last_req_time
                idle_limit = 8.0 if cn_ls_strict else 0.35
                if stage >= 1 and not world_sent and idle > idle_limit:
                    if cn_ls_strict:
                        log(f"[{tag}] [LS] CN 严格模式静默 {idle:.1f}s 兜底触发"
                            f"（上行 {ls_c2s_count[0]} 条 / {len(ls_seen)} 种）")
                    target_world = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
                    target_port = target_world["port"] if target_world else 37020
                    trigger_world_switch(target_port)

                if world_sent and (now - last_hb > ls_hb_interval):
                    last_hb = now
                    if 9 in LS_EXACT_FRAMES:
                        send_raw_frame(LS_EXACT_FRAMES[9], flag=0)
                continue
            except OSError:
                break
            if not ch: break

            if not greeted[0]:
                greeted[0] = True
                log(f"[{tag}] 客户端连接登录服务器")

            buf += ch
            while len(buf) >= 5:
                ln, flag = struct.unpack_from('<IB', buf, 0)
                if ln == 0 or ln > 4 * 1024 * 1024:
                    buf = b''
                    break
                if len(buf) < 5 + ln: break
                ct = buf[5:5 + ln]
                buf = buf[5 + ln:]
                pt = dec.decrypt(ct)
                if flag & 1:
                    try: pt = zlib.decompressobj(15).decompress(pt) or pt
                    except zlib.error: pass

                if cn_ls_strict:
                    log(f"[{tag}] [LS_DBG] ← 帧 flag={flag} ctlen={ln} ptlen={len(pt)} "
                        f"head={pt[:14].hex()}")

                for mid, body in parse_inner_msgs(pt):
                    last_hb = time.time()
                    if cn_ls_strict:
                        log(f"[{tag}] [LS_BODY] 0x{mid:08x} "
                            f"[{len(body)}B] {body[:56].hex()} "
                            f"| {''.join(chr(c) if 32 <= c < 127 else '.' for c in body[:56])}")
                        ls_c2s_count[0] += 1
                        if mid not in ls_seen:
                            ls_seen.append(mid)
                            log(f"[{tag}] [LS_C2S] ← 新上行 0x{mid:08x} "
                                f"(len={len(body)}, 连接后 {time.time()-ls_t0:.2f}s, "
                                f"第 {ls_c2s_count[0]} 条)")
                        elif ls_c2s_count[0] <= 14:
                            log(f"[{tag}] [LS_C2S] ← 0x{mid:08x} (第 {ls_c2s_count[0]} 条)")
                    if mid == 0x0609c1e0:
                        stage = 1
                        last_req_time = time.time()
                        if ls_delay > 0:
                            log(f"[{tag}] [LS_DELAY] 握手后延迟 {ls_delay:.2f}s 再发 LS 帧")
                            time.sleep(ls_delay)
                        log(f"[{tag}] 握手成功，发送 Frame #0..#2...")
                        if 0 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[0]); time.sleep(0.01)
                        if 1 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[1]); time.sleep(0.01)
                        if 2 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[2])

                    elif mid == 0x0bfabba0:
                        matched_acct = resolve_account_from_twn_payload(body, peer_ip=_peer_ip(conn))
                        if matched_acct:
                            ls_identity.update(matched_acct)
                            with _LS_CHAT_LOCK:
                                if tag in ONLINE_LS_CLIENTS:
                                    ONLINE_LS_CLIENTS[tag]["account_id"] = int(ls_identity["account_id"])
                                    ONLINE_LS_CLIENTS[tag]["username"] = str(ls_identity["username"])
                        log(f"[{tag}] [CN_AUTH] ← 收到客户端 0x0bfabba0 (len={len(body)}) user={ls_identity['username']} aid={ls_identity['account_id']}")

                    elif mid == 0x01fd6bcc:
                        c2s_req_count += 1
                        last_req_time = time.time()
                        # Try parsing inner route ID (ULEB128 fid=2) & inner TWN payload (fid=0)
                        c_ints, c_bytes = _parse_flat_twn_fields(body)
                        c_route = int(c_ints.get(2) or 0)
                        c_inner = c_bytes.get(1) or c_bytes.get(0) or b""
                        matched_ls = resolve_account_from_twn_payload(body, peer_ip=_peer_ip(conn))
                        if matched_ls and int(matched_ls.get("account_id") or 0) != int(ls_identity.get("account_id") or 1):
                            ls_identity.update(matched_ls)
                            with _LS_CHAT_LOCK:
                                if tag in ONLINE_LS_CLIENTS:
                                    ONLINE_LS_CLIENTS[tag]["account_id"] = int(ls_identity["account_id"])
                                    ONLINE_LS_CLIENTS[tag]["username"] = str(ls_identity["username"])

                        chat_handled = False
                        if c_route == 0x0ec85f8c:
                            _, ci_b = _parse_flat_twn_fields(c_inner)
                            ch_name = ci_b.get(0, b"").decode("utf-8", "replace").strip()
                            ch_msg = ci_b.get(1, b"").decode("utf-8", "replace").strip()
                            if ch_msg:
                                chat_handled = _dispatch_ls_chat(tag, ch_name or "Global", ch_msg)
                            elif ch_name:
                                with _LS_CHAT_LOCK:
                                    if tag in ONLINE_LS_CLIENTS:
                                        ONLINE_LS_CLIENTS[tag]["channels"].add(ch_name)
                                log(f"[{tag}] [Chat] 频道订阅: {ls_identity['username']} -> {ch_name}")
                                if world_sent:
                                    ack_ch = ch_name.encode("utf-8")
                                    ack_alias = _channel_display_alias(ch_name).encode("utf-8")
                                    ack_body = b"\x06" + _twn_uleb_enc(len(ack_ch)) + ack_ch + b"\x0e" + _twn_uleb_enc(len(ack_alias)) + ack_alias + b"\x0f"
                                    send_raw_frame(build_rpc_s2c(0x0ec85f8c, ack_body), force=True)
                                    chat_handled = True
                        elif c_route == 0x0f10b6b5:
                            _, ci_b = _parse_flat_twn_fields(c_inner)
                            w_msg = ci_b.get(0, b"").decode("utf-8", "replace").strip()
                            if w_msg:
                                chat_handled = _dispatch_ls_chat(tag, "$Channel_World", w_msg)
                        elif c_route in (0x08380fe1, 0x0798c554):
                            _, ci_b = _parse_flat_twn_fields(c_inner)
                            w_tgt = (ci_b.get(5) or ci_b.get(1) or b"").decode("utf-8", "replace").strip()
                            w_msg = ci_b.get(7, b"").decode("utf-8", "replace").strip()
                            w_ch = (ci_b.get(9) or b"#WHISPER").decode("utf-8", "replace").strip()
                            if w_msg:
                                chat_handled = _dispatch_ls_chat(tag, w_ch, w_msg, explicit_target=w_tgt)
                        elif c_route == 0x00edabb2 and world_sent:
                            _, ci_b = _parse_flat_twn_fields(c_inner)
                            s0 = ci_b.get(0, b"").decode("utf-8", "replace").strip()
                            if s0.startswith("$") or s0.startswith("#"):
                                with _LS_CHAT_LOCK:
                                    if tag in ONLINE_LS_CLIENTS:
                                        ONLINE_LS_CLIENTS[tag]["channels"].discard(s0)
                                chat_handled = True
                            elif s0:
                                chat_handled = _dispatch_ls_chat(tag, "$Channel_World", s0)

                        if chat_handled:
                            continue

                        if cfg_reply:
                            h = _req_hash(body)
                            if h is not None and h in cfg_recs:
                                send_raw_frame(build_msg(0x0add4d4e, cfg_recs[h]))
                                log(f"[{tag}] [LS_CFG] ← 请求 hash 0x{h:08x} → 回记录 "
                                    f"len={len(cfg_recs[h])}")
                            elif c2s_req_count == 1 and 3 in LS_EXACT_FRAMES:
                                send_raw_frame(LS_EXACT_FRAMES[3])
                            elif 4 in LS_EXACT_FRAMES:
                                send_raw_frame(LS_EXACT_FRAMES[4])
                            _sched_world()
                        elif cn_seq_mode:
                            # 国服 5 条上行：25B 登录 / 10B / 16B zh-CN /
                            # 39B 频道 / 39B 频道。逐段回真实帧，不重发任何一帧。
                            if c2s_req_count == 1:
                                if 3 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[3])
                            elif c2s_req_count == 2:
                                if 4 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[4])
                            elif c2s_req_count == 3 and not world_sent:
                                target_world = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
                                target_port = target_world["port"] if target_world else 37020
                                trigger_world_switch(target_port, seq=True)
                            else:
                                if 9 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[9])
                        elif world_sent:
                            h = _req_hash(body)
                            atlas_port = _resolve_atlas_target_port(h, body)
                            if atlas_port is not None:
                                log(f"[{tag}] [LS-Atlas] ← 世界地图切界请求 (hash=0x{h or 0:08x}) -> :{atlas_port}")
                                trigger_world_switch(atlas_port)
                            else:
                                asc_u = "".join(chr(c) if 32 <= c < 127 else "." for c in body[:80])
                                log(f"[{tag}] [LS-Atlas-UNMAPPED] ← 0x01fd6bcc hash=0x{h or 0:08x} route=0x{c_route:08x} len={len(body)} hex={body[:64].hex()} | {asc_u}")
                                if os.environ.get('TROVE_CN_LS_WS_ALWAYS', '') == '1':
                                    target_world = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
                                    target_port = target_world["port"] if target_world else 37020
                                    log(f"[{tag}] [LS] 重复频道请求 → 重发世界分配帧 #5..#8")
                                    trigger_world_switch(target_port)
                                elif 9 in LS_EXACT_FRAMES:
                                    send_raw_frame(LS_EXACT_FRAMES[9])
                        elif c2s_req_count == 1:
                            if 3 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[3])
                        elif c2s_req_count in (2, 3):
                            if 4 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[4])
                        else:
                            target_world = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
                            target_port = target_world["port"] if target_world else 37020
                            trigger_world_switch(target_port)

                    elif mid == 0x06bc3345:
                        if not world_sent:
                            if 3 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[3])
                            if 4 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[4])
                            target_world = WORLD_DATA.get(DEFAULT_WORLD_KEY, WORLD_DATA.get("adventure"))
                            trigger_world_switch(target_world["port"] if target_world else 37020)

                    elif mid == 0x0e0cb65e:
                        send_raw_frame(build_msg(0x0e0cb65e, body))

                    elif mid == 0x0dfa778d:
                        if 9 in LS_EXACT_FRAMES: send_raw_frame(LS_EXACT_FRAMES[9])

    except Exception as e:
        log(f"[{tag}] 异常: {e}")
    finally:
        if trigger_world_switch in ACTIVE_LS_CONNECTIONS:
            ACTIVE_LS_CONNECTIONS.remove(trigger_world_switch)
        with _LS_CHAT_LOCK:
            ONLINE_LS_CLIENTS.pop(tag, None)
        if cn_ls_strict:
            log(f"[{tag}] [LS] 本次共收上行 {ls_c2s_count[0]} 条 / {len(ls_seen)} 种: "
                + ", ".join(f"0x{m:08x}" for m in ls_seen[:14]))
        log(f"[{tag}] 登录服务器连接断开" if greeted[0]
            else f"[{tag}] 端口探活/空连接（未发送任何帧），忽略")
        try: conn.close()
        except Exception: pass


# =========================================================================
# 3. 多世界服务器集群与自主战斗闭环逻辑
# =========================================================================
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
_CN_1044_LP_MIN_CIDS = frozenset({0x0, 0x17})
_CN_1044_LP_CORE_CIDS = frozenset({
    0x0, 0x1, 0x5, 0x6, 0x8, 0x11, 0x12, 0x13, 0x15, 0x17, 0x1b, 0x1c, 0x20,
    0x29, 0x2c, 0x2f, 0x30, 0x33, 0x35, 0x51, 0x54, 0x5c, 0x6a, 0x6d, 0x86,
    0x89, 0x91, 0x93, 0xa4, 0xa8, 0xc4, 0xc8,
})
# Exclude CID 296 (minigame_collect_ValleyofColors), 285 (2018 Shadow's Eve / Delve matchmaker), 338 (2018 login lootbox), 129 (ActiveBuffs: item/icons/equip_effect_pet / mysticism): post-2017 prefabs/icons missing in 1.0.1044
_CN_1044_LP_SAFE_CIDS = _CN_1044_VALID_CIDS - frozenset({296, 285, 338, 129})
_CN_1044_DROP_MIDS = frozenset({0x02a2ca22, 0x0c0f1766, 0x096a13a9})


def _twn_uleb_dec(buf, pos):
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _twn_uleb_enc(val):
    out = bytearray()
    while True:
        b = val & 0x7F
        val >>= 7
        if val:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _twn_zz_dec(v):
    return (v >> 1) ^ -(v & 1)


def _twn_zz_enc(n):
    return (n << 1) if n >= 0 else ((-n << 1) - 1)


def _filter_entity_blob(blob, allow_cids):
    """Strip unsupported/oversized components from a serialized TWN EntityBlob.

    Supports both full EntityBlobs ([prefab][eid][sublen][comps]) and
    direct component-list blobs ([cid, clen, cdata]* without header).
    """
    def _filter_comps(buf, start, end):
        kept = bytearray()
        total_cnt = 0
        kept_cnt = 0
        dropped = []
        p = start
        while p < end:
            v, p = _twn_uleb_dec(buf, p)
            cid = _twn_zz_dec(v)
            clen, p = _twn_uleb_dec(buf, p)
            cdata = buf[p:p + clen]
            p += clen
            total_cnt += 1
            if cid in allow_cids:
                kept += _twn_uleb_enc(_twn_zz_enc(cid))
                kept += _twn_uleb_enc(clen)
                kept += cdata
                kept_cnt += 1
            else:
                dropped.append(cid)
        return bytes(kept), total_cnt, kept_cnt, dropped

    # Try full EntityBlob header first ([prefab][eid][sub_len][sub] consumes 100%)
    try:
        p = 0
        v, p = _twn_uleb_dec(blob, p)
        prefab = _twn_zz_dec(v)
        v, p = _twn_uleb_dec(blob, p)
        eid = _twn_zz_dec(v)
        sub_len, p = _twn_uleb_dec(blob, p)
        if 0 <= sub_len and p + sub_len == len(blob):
            kept_b, tot, kept_cnt, dropped = _filter_comps(blob, p, len(blob))
            new_blob = (
                _twn_uleb_enc(_twn_zz_enc(prefab))
                + _twn_uleb_enc(_twn_zz_enc(eid))
                + _twn_uleb_enc(len(kept_b))
                + kept_b
            )
            return new_blob, prefab, eid, tot, kept_cnt, dropped
    except IndexError:
        pass

    # Fallback: direct component-list blob ([cid, clen, cdata]*)
    kept_b, tot, kept_cnt, dropped = _filter_comps(blob, 0, len(blob))
    return kept_b, -1, -1, tot, kept_cnt, dropped


def _rewrite_twn_blob_field(body, target_fid, transform_fn):
    """Rewrite a single wt=6 byte-field in a flat TWN message, preserving all other fields."""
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
            pass  # constant 0/1 inline in wire type; zero payload bytes
        elif wt in (2, 3):
            start = p
            _, p = _twn_uleb_dec(body, p)
            out += body[start:p]
        elif wt == 4:
            out += body[p:p + 4]
            p += 4
        elif wt == 5:
            out += body[p:p + 8]
            p += 8
        elif wt == 6:
            ln, p = _twn_uleb_dec(body, p)
            raw_field = body[p:p + ln]
            p += ln
            if fid == target_fid:
                new_field = transform_fn(raw_field)
                replaced = True
                out += _twn_uleb_enc(len(new_field))
                out += new_field
            else:
                out += _twn_uleb_enc(ln)
                out += raw_field
        else:
            if replaced:
                out[-1:] = body[p - 1:]
                return bytes(out), True
            return body, False
    return (bytes(out), replaced) if replaced else (body, False)


def adapt_cn_1044_primary_plains(plains):
    """Convert 461 S2C primary plains into 1.0.1044-safe uncompressed frames."""
    lp_mode = os.environ.get("TROVE_CN_LP_MODE", "min").lower()
    if lp_mode == "core":
        lp_allow = _CN_1044_LP_CORE_CIDS
    elif lp_mode == "safe1044":
        lp_allow = _CN_1044_LP_SAFE_CIDS
    else:
        lp_allow = _CN_1044_LP_MIN_CIDS
    drop_other_players = os.environ.get("TROVE_CN_DROP_OTHER_PLAYERS", "1") == "1"
    drop_services = os.environ.get("TROVE_CN_DROP_F35_SERVICES", "0") == "1"

    z_dec = zlib.decompressobj(15)
    asm_buf = bytearray()
    out_frames = []
    stats = {"dropped_msgs": 0, "sanitized_0c31": 0, "sanitized_svc": 0,
             "sanitized_lp": 0, "sanitized_other": 0, "zlib_stop_frame": None}

    for fi, (flag, pt) in enumerate(plains):
        body = twn_stream.strip_padding(pt)
        if flag & 1:
            try:
                chunk = z_dec.decompress(body) if body else b""
            except zlib.error:
                stats["zlib_stop_frame"] = fi
                break
        else:
            chunk = body

        asm_buf += chunk
        fi_msgs = []
        while len(asm_buf) >= 8:
            plen = struct.unpack_from("<I", asm_buf, 0)[0]
            if plen < 4 or plen > 4 * 1024 * 1024:
                del asm_buf[:]
                break
            if len(asm_buf) < 4 + plen:
                break
            mid = struct.unpack_from("<I", asm_buf, 4)[0]
            mbody = bytes(asm_buf[8:4 + plen])
            del asm_buf[:4 + plen]

            if mid in _CN_1044_DROP_MIDS:
                stats["dropped_msgs"] += 1
                continue
            if mid == 0x08a6c239:
                if drop_services:
                    stats["dropped_msgs"] += 1
                    continue
                def _fix_svc(rawb):
                    nb, *_ = _filter_entity_blob(rawb, _CN_1044_VALID_CIDS)
                    return nb
                mbody, ok = _rewrite_twn_blob_field(mbody, 1, _fix_svc)
                if ok:
                    stats["sanitized_svc"] += 1
            elif mid == 0x0e3e4612:
                if drop_other_players:
                    stats["dropped_msgs"] += 1
                    continue
                def _fix_other(rawb):
                    ub = zlib.decompressobj(15).decompress(rawb) if rawb[:2] == b"\x78\x01" else rawb
                    nb, *_ = _filter_entity_blob(ub, _CN_1044_VALID_CIDS)
                    return nb
                mbody, ok = _rewrite_twn_blob_field(mbody, 1, _fix_other)
                if ok:
                    stats["sanitized_other"] += 1
            elif mid == 0x0c31a170:
                def _fix_ent(rawb):
                    nb, *_ = _filter_entity_blob(rawb, _CN_1044_VALID_CIDS)
                    return nb
                mbody, ok = _rewrite_twn_blob_field(mbody, 1, _fix_ent)
                if ok:
                    stats["sanitized_0c31"] += 1
            elif mid == 0x08cb1808:
                lp_info = {}
                def _fix_lp(rawb):
                    nb, prefab, eid, tot, kept, dropped = _filter_entity_blob(rawb, lp_allow)
                    lp_info.update(prefab=prefab, eid=eid, tot=tot, kept=kept,
                                   dropped=len(dropped), old_len=len(rawb), new_len=len(nb))
                    return nb
                mbody, ok = _rewrite_twn_blob_field(mbody, 2, _fix_lp)
                if ok:
                    stats["sanitized_lp"] += 1
                    log(f"[CN-GS] F#{fi} 0x08cb1808(LocalPlayer) mode={lp_mode}: "
                        f"prefab={lp_info['prefab']} eid=0x{lp_info['eid']:x} "
                        f"comps {lp_info['kept']}/{lp_info['tot']} "
                        f"(blob {lp_info['old_len']}B -> {lp_info['new_len']}B)")

            fi_msgs.append((mid, mbody))

        out_frames.append((0, twn_stream.build_frame_plain(fi_msgs)))

    log(f"[CN-GS] 1.0.1044 流适配完成: {len(out_frames)} 帧 (raw={len(plains)}), "
        f"lp_mode={lp_mode}, drop_other={int(drop_other_players)}, drop_svc={int(drop_services)}, "
        f"dropped_msgs={stats['dropped_msgs']}, 0x0c31={stats['sanitized_0c31']}, "
        f"svc={stats['sanitized_svc']}, lp={stats['sanitized_lp']}, other={stats['sanitized_other']}, "
        f"zlib_stop={stats['zlib_stop_frame']}")
    return out_frames


def adapt_cn_1044_kiwid_blob(vox):
    """Downgrade a kiwid v29 chunk blob into 1.0.1044-accepted kiwid/kiwic v23 format."""
    return world_terrain.adapt_cn1044_kiwid_blob(vox, allow_cids=_CN_1044_VALID_CIDS)


def adapt_cn_1044_aux_frames(raw_aux_frames):
    """Decrypt 461 Aux raw frames, downgrade kiwid/kiwic v29 -> v23, and re-encrypt sequentially."""
    plains = twn_stream.decrypt_frames(b"".join(raw_aux_frames))
    decomp = zlib.decompressobj(15)
    cfb = twn_stream.CFB128Stream()
    out_frames = []
    stats = {"kiwid_conv": 0, "kiwid_err": 0, "dyn_cids_dropped": 0}

    for fl, pl in plains:
        body = twn_stream.strip_padding(pl)
        if fl & 1:
            body = decomp.decompress(body)
        msgs = twn_stream.parse_messages(body)
        if not msgs:
            plain_f = twn_stream.add_padding(b"")
            ct = cfb.encrypt(plain_f)
            out_frames.append(struct.pack("<IB", len(ct), 0) + ct)
            continue

        new_msgs = []
        for mid, mbody in msgs:
            if mid == 0x0744d098:
                def _fix_kiwid(blob2):
                    vox = zlib.decompressobj(15).decompress(blob2)
                    nvox, changed, dd = adapt_cn_1044_kiwid_blob(vox)
                    if changed:
                        stats["kiwid_conv"] += 1
                        stats["dyn_cids_dropped"] += dd
                    comp = zlib.compressobj(6, zlib.DEFLATED, 15)
                    return comp.compress(nvox) + comp.flush(zlib.Z_SYNC_FLUSH)
                try:
                    new_mbody, ok = _rewrite_twn_blob_field(mbody, 2, _fix_kiwid)
                    if ok:
                        mbody = new_mbody
                except Exception as e:
                    stats["kiwid_err"] += 1
                    if stats["kiwid_err"] <= 3:
                        log(f"[CN-AUX] ⚠ 0x0744d098 适配失败已保留原包: {e}")
            new_msgs.append((mid, mbody))

        plain_f = twn_stream.build_frame_plain(new_msgs)
        ct = cfb.encrypt(plain_f)
        out_frames.append(struct.pack("<IB", len(ct), 0) + ct)

    log(f"[CN-AUX] 1.0.1044 体素流适配完成: {len(out_frames)} 帧, "
        f"kiwid v29->v23={stats['kiwid_conv']} (err={stats['kiwid_err']}, "
        f"dyn_cids_dropped={stats['dyn_cids_dropped']})")
    return out_frames


def handle_primary_world(conn, tag, dec, server_port, initial_buf=b'', account_info=None):
    world_entry = get_world_for_port(server_port)
    if os.environ.get("TROVE_PRIMARY_SYNTH", "0") == "1":
        peer_ip_w = _peer_ip(conn)
        aid_w = int((account_info or {}).get("account_id") or 0)
        uname_w = str((account_info or {}).get("username") or "").lower()

        def _dispatch_self_ls(target_port: int):
            with _LS_CHAT_LOCK:
                cands = [
                    r["trigger"] for r in ONLINE_LS_CLIENTS.values()
                    if (aid_w and int(r.get("account_id") or 0) == aid_w)
                    or (uname_w and str(r.get("username") or "").lower() == uname_w)
                ]
                if not cands:
                    cands = [r["trigger"] for r in ONLINE_LS_CLIENTS.values() if r.get("peer_ip") == peer_ip_w]
            if not cands:
                cands = list(ACTIVE_LS_CONNECTIONS)
            for trig in cands:
                trig(int(target_port))

        def _go_home():
            _dispatch_self_ls(37012)

        def _switch_world(target_port):
            _dispatch_self_ls(int(target_port))

        return primary_synth.handle_primary_world_synth(
            conn,
            tag,
            dec,
            server_port,
            world_entry,
            initial_buf=initial_buf,
            log_fn=log,
            store_catalog=STORE_CATALOG,
            store_sanitizer=STORE_SANITIZER,
            homeworld_cb=_go_home,
            world_switch_cb=_switch_world,
            account_info=account_info,
        )
    world_name = world_entry["name"]
    plains = world_entry.get("primary_plains") or []
    cn_gs_diag = os.environ.get("TROVE_CN_GS_DIAG", "0") == "1"
    cn_gs_synth = os.environ.get("TROVE_CN_GS_SYNTH", "0") == "1"
    c2s_diag_counts = {}
    if cn_gs_synth and plains:
        if "_cn_1044_plains" not in world_entry:
            world_entry["_cn_1044_plains"] = adapt_cn_1044_primary_plains(plains)
        plains = world_entry["_cn_1044_plains"]

    cn_gate_ev = None
    if cn_gs_synth:
        cn_gate_ev = threading.Event()
        world_entry["_cn_gate_event"] = cn_gate_ev

    total = len(plains)
    log(f"[{tag}] ★★★ 识别为主连接 (0x0644cc1e)！开始进入世界 [{world_name}] (共 {total} 帧明文已就绪)...")

    stop_event = threading.Event()
    last_pos_log = [0.0]

    monsters = [
        {"id": 0x1001, "name": "剧毒蜂巢工蜂 (mob_bee)",      "max_hp": 3000, "hp": 3000, "alive": True},
        {"id": 0x1002, "name": "暗影齿轮刺客 (mob_sawblade)", "max_hp": 5500, "hp": 5500, "alive": True},
        {"id": 0x1003, "name": "深渊骨弓射手 (mob_skeleton)", "max_hp": 4000, "hp": 4000, "alive": True},
        {"id": 0x1004, "name": "地牢巨腹蛛 (mob_spider)",     "max_hp": 8000, "hp": 8000, "alive": True},
    ]
    loot_drops = {}

    # ★ v23：所有 S2C 字节都经过这一个写入器（唯一的 CFB 加密器）
    writer = twn_stream.WorldStreamWriter(conn, log)
    writer.start()

    def played():
        """已真正发出的「回放帧」数：writer.frames_sent 把注入帧也算进去了，必须扣掉。"""
        return max(0, writer.frames_sent - writer.injected)

    def plan_range(a, b, delay=0.0, last_delay=None):
        b = min(b, total)
        for i in range(a, b):
            d = last_delay if (last_delay is not None and i == b - 1) else delay
            writer.plan_frame(plains[i][0], plains[i][1], delay=d)

    # ★ v25：所有时序都跟着客户端走，绝不抢跑
    t_conn = [time.time()]
    c2s_seen = []              # 客户端上行出现过的 msgId（按首现顺序）
    c2s_count = [0]            # 上行消息总数
    last_c2s_t = [time.time()]  # 最近一次收到上行的时间

    # 阶段 0~3: hello 的直接应答，客户端一建连就能收
    if total >= 4:
        plan_range(0, 4, delay=0.10, last_delay=0.15)

    init_chunk = min(50, total)
    spawn_chunk = min(81, total)

    def world_ticker():
        # ① 等客户端把进场握手说完（通常是 0x0644cc1e / 0x0825831a / 0x010c177b /
        #    0x01aaf303 / 0x0f99ae77 / 0x0e7f02ac / 0x01fd6115 这 7 条）
        try:
            if GATE:
                t0 = time.time()
                if cn_gs_synth:
                    # CN 1.0.1044 须等 0x00c1d42a 注册完 0x019f2382 回调并置位 Game+0x2c=4
                    # (即收到 0x0f99ae77 / 0x0e7f02ac) 后再发 F#04，否则会卡在「世界：请求槽位中」
                    while (not stop_event.is_set()
                           and 0x0f99ae77 not in c2s_seen
                           and 0x0e7f02ac not in c2s_seen
                           and time.time() - t0 < 15.0):
                        time.sleep(0.02)
                    if not stop_event.is_set():
                        time.sleep(0.05)
                else:
                    while (not stop_event.is_set() and len(c2s_seen) < 3
                           and time.time() - t0 < 2.5):
                        time.sleep(0.05)
                log(f"[{tag}] [Gate] 客户端进场握手 {len(c2s_seen)} 种 / 等 "
                    f"{time.time() - t0:.2f}s → 开始下发世界初始化")
        finally:
            if cn_gate_ev is not None:
                cn_gate_ev.set()
        if stop_event.is_set():
            return

        # ② 世界实体初始配置（25fps，不再一次性灌完）
        for i in range(4, init_chunk):
            if stop_event.is_set():
                return
            writer.plan_frame(plains[i][0], plains[i][1], delay=0.04)
        log(f"[{tag}] → 世界实体初始配置已下发 ({max(0, init_chunk - 4)} 帧 @25fps)")

        # ③ 角色生成 / 世界激活
        for i in range(init_chunk, spawn_chunk):
            if stop_event.is_set():
                return
            writer.plan_frame(plains[i][0], plains[i][1], delay=0.04)
        log(f"[{tag}] → ★★★ 角色在世界 [{world_name}] 初始化帧已下发")

        # ④ 世界环境与物理流：客户端在说话就 25fps，静默就降到 3fps
        idx = spawn_chunk
        log(f"[{tag}] [Ticker] 世界广播启动 (跟随客户端：进世界后 25fps / 未进世界 5fps)...")
        last_report = time.time()
        while not stop_event.is_set() and idx < total:
            silent = time.time() - last_c2s_t[0]
            # 一旦客户端发过游戏 RPC（真的进世界了）就全速；否则静默期只给 5fps，绝不抢跑
            delay = 0.04 if (0x06a9613b in c2s_seen or silent < 0.5) else 0.20
            writer.plan_frame(plains[idx][0], plains[idx][1], delay=delay)
            idx += 1
            while not stop_event.is_set() and writer.pending() > 8:
                time.sleep(0.03)
            if time.time() - last_report >= 5.0:
                last_report = time.time()
                log(f"[{tag}] [Ticker] 已发 {played()}/{total} 帧 | 注入 {writer.injected} 条"
                    f" | 客户端上行 {c2s_count[0]} 条 | 已静默 {time.time() - last_c2s_t[0]:.1f}s")
        while not stop_event.is_set() and played() < total:
            time.sleep(0.2)
        # ★ 只有真的把 total 帧都发出去、且连接还活着，才敢说"广播完毕"
        if stop_event.is_set() or played() < total:
            log(f"[{tag}] [Ticker] ✗ 推送中止：连接已断开（已发 {played()}/{total} 帧）")
            return
        log(f"[{tag}] [Ticker] ★ 世界 [{world_name}] 全量 {total} 帧数据广播完毕，保持在线监听中...")
        while not stop_event.is_set():
            time.sleep(0.5)

    ticker_thread = threading.Thread(target=world_ticker, daemon=True)
    ticker_thread.start()

    def stall_watchdog():
        """25 秒还收不到第一条游戏 RPC = 客户端仍停在加载页，把现场一次性打清楚。"""
        deadline = time.time() + 25
        while time.time() < deadline and not stop_event.is_set():
            if 0x06a9613b in c2s_seen:
                return
            time.sleep(0.5)
        if stop_event.is_set() or 0x06a9613b in c2s_seen:
            return
        log(f"[{tag}] [Stall] ✗ 连接后 {time.time() - t_conn[0]:.0f}s 没有任何游戏 RPC → "
            f"客户端还停在加载页")
        log(f"[{tag}] [Stall]   已收到上行 {c2s_count[0]} 条: "
            + ", ".join(f"0x{m:08x}" for m in c2s_seen) + "  (0x06a9613b = 游戏 RPC)")
        log(f"[{tag}] [Stall]   已下发 {played()}/{total} 帧；"
            f"若上行停在 0x01fd6115 → 卡的就是「世界：正在请求位置」")

    threading.Thread(target=stall_watchdog, daemon=True).start()

    # 主监听循环：拦截并主控战斗技能、伤害结算、掉落物拾取、坐骑与回城
    player_id = [0]
    rpc_stats = {}

    # ★ v26：真实移动轨迹（MovementUpdate 参数 = [位置 Vector3, 速度 Vector3, double t, float dt]）
    #  v25 用「扫 body 里所有 float」的土办法，打出来的是速度/朝向，等于没测。
    pos_state = {
        "first": None, "last": None, "travel": 0.0, "samples": 0,
        "y_min": None, "y_max": None, "falling": False, "moved_ok": False,
    }

    def _vec3(v):
        try:
            return float(v[0]), float(v[1]), float(v[2])
        except Exception:
            return None

    def track_movement(rpc, now):
        pos = vel = None
        for atag, val in rpc.args:      # 注意：循环变量不能叫 tag，否则会把外层日志前缀 [W:端口] 覆盖掉
            if atag == rpc_codec.TAG_VECTOR3 and isinstance(val, (tuple, list)) and len(val) == 3:
                if pos is None:
                    pos = _vec3(val)
                elif vel is None:
                    vel = _vec3(val)
        if not pos:
            return
        st = pos_state
        st["samples"] += 1
        if st["first"] is None:
            st["first"] = pos
            log(f"[{tag}] [Player] ★ 首次上报坐标 ({pos[0]:.1f}, {pos[1]:.1f}, {pos[2]:.1f})"
                f" → 客户端已真正进入 [{world_name}]")
        if st["last"] is not None:
            dx, dy, dz = pos[0] - st["last"][0], pos[1] - st["last"][1], pos[2] - st["last"][2]
            horiz = (dx * dx + dz * dz) ** 0.5
            if 0.0 < horiz < 50.0:
                st["travel"] += horiz
        st["last"] = pos
        world_terrain.publish_player_position(server_port, _peer_ip(conn), pos[0], pos[1], pos[2])
        st["y_min"] = pos[1] if st["y_min"] is None else min(st["y_min"], pos[1])
        st["y_max"] = pos[1] if st["y_max"] is None else max(st["y_max"], pos[1])

        vy = vel[1] if vel else 0.0
        st["falling"] = vy < -15.0
        if st["travel"] >= 2.0 and not st["moved_ok"]:
            st["moved_ok"] = True
            log(f"[{tag}] [Player] ✓ 检测到水平移动：累计 {st['travel']:.1f} 米 → 人物能走！")

        if now - last_pos_log[0] > 3.0:
            last_pos_log[0] = now
            vtxt = f"速度 ({vel[0]:+.1f}, {vel[1]:+.1f}, {vel[2]:+.1f})" if vel else "速度 ?"
            extra = "  ⚠ 正在坠落" if st["falling"] else ""
            log(f"[{tag}] [Player] 坐标 ({pos[0]:.1f}, {pos[1]:.1f}, {pos[2]:.1f}) | {vtxt}"
                f" | 累计水平位移 {st['travel']:.1f}m | 采样 {st['samples']}{extra}")

    # ★ v26：交互防抖。v25 一场 2321 条 BeginInteraction（峰值 273/秒）把回放帧挤掉了
    inter_state = {"target": 0, "t": 0.0, "dup": 0, "dup_target": 0, "sent": 0,
                   "window": [], "dropped": 0, "last_summary": 0.0}

    def interaction_should_send(target, now):
        st = inter_state
        # ① 同一目标 0.8s 内重复 = 客户端在每帧重发，合并掉
        if target == st["target"] and now - st["t"] < 0.8:
            st["dup"] += 1
            st["dup_target"] = target
            return False
        # ② 全局 8 条/秒上限，保护回放帧不被注入帧饿死
        st["window"] = [x for x in st["window"] if now - x < 1.0]
        if len(st["window"]) >= 8:
            st["dropped"] += 1
            return False
        st["window"].append(now)
        st["target"], st["t"] = target, now
        st["sent"] += 1
        return True

    def interaction_summary(now):
        st = inter_state
        if (st["dup"] or st["dropped"]) and now - st["last_summary"] > 2.0:
            st["last_summary"] = now
            log(f"[{tag}] [RPC] ⏱ 交互去抖：合并同目标重复 {st['dup']} 条"
                f"（最近目标 0x{st['dup_target']:x}）/ 因限流丢弃 {st['dropped']} 条"
                f" / 实际下发 {st['sent']} 条")
            st["dup"] = st["dropped"] = 0

    def _norm_eid(raw_eid: int) -> int:
        if raw_eid >= 0x0E000000 and (raw_eid >> 24) == 0x0E:
            try:
                v, _ = primary_codec.uleb_dec(int(raw_eid).to_bytes(4, "little")[:3], 0)
                return v
            except Exception:
                pass
        return raw_eid

    rpg_state = {"hp": 1800, "max_hp": 1800, "energy": 100, "xp": 0, "level": 1, "flasks": 15}

    def handle_interaction_rpc(rpc):
        """P1：把客户端上行交互/商城/角色/战斗 RPC 变成真实 S2C 下发（v26 带去抖与限流）。"""
        if rpc.sender:
            player_id[0] = rpc.sender
        sender = rpc.sender or player_id[0]
        lp_eid = _norm_eid(sender)
        now = time.time()

        if rpc.name == 'BeginOrQueueInteraction':
            prefab_str = ''
            for t, v in rpc.args:
                if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray)):
                    prefab_str = v.decode('ascii', 'replace')
                    break
            if any(k in prefab_str for k in ('abilities/', 'basic_attack', 'basic_shoot', 'friend_cannon', 'boomerang', 'charge_shot')):
                return False  # 交给战斗伤害分支处理
            target = rpc_codec.extract_target_id(rpc)
            if not target:
                log(f"[{tag}] [RPC] BeginOrQueueInteraction 未取到目标实体，跳过")
                return True
            if not interaction_should_send(target, now):
                interaction_summary(now)
                return True
            writer.inject_rpc(rpc_codec.build_begin_interaction(sender, target),
                              label='BeginInteraction')
            log(f"[{tag}] [RPC] ▶ 玩家按 E 交互 → 已下发 BeginInteraction "
                f"(发起=0x{lp_eid:x} 目标=0x{target:x}/{target})")
            return True

        elif rpc.name == 'EndOrQueueInteraction':
            if now - inter_state["t"] < 0.3:
                return True
            inter_state["target"] = 0
            writer.inject_rpc(rpc_codec.build_end_interaction(sender), label='EndInteraction')
            log(f"[{tag}] [RPC] ■ 交互结束 → 已下发 EndInteraction")
            return True

        elif rpc.name == 'Loot':
            loot_id = rpc_codec.extract_target_id(rpc)
            drop = loot_drops.get(loot_id, {"flux": 88, "glim": 210, "name": "野外战利品"})
            writer.inject_rpc(primary_synth.build_on_queued_text_item_rpc(lp_eid, "$prefabs_item_crafting_warpseed_item_name", 1), label='LootToast')
            writer.inject_rpc(primary_synth.build_play_claim_effect_rpc(lp_eid), label='LootFX')
            log(f"[{tag}] [Loot] 💎 拾取 (0x{loot_id or 0:x}) → 原晶 +{drop['flux']} / 锻造石 +{drop['glim']}")
            return True

        elif rpc.name == 'RequestProductList':
            book = ''
            for t, v in rpc.args:
                if t == rpc_codec.TAG_STRING and isinstance(v, (bytes, bytearray)):
                    book = v.decode('ascii', 'replace')
                    break
            raw = STORE_SANITIZER.get_book_rpc(book, rpc_codec) if STORE_SANITIZER else STORE_CATALOG.get(book)
            if raw:
                rewritten = primary_synth.rewrite_rpc_sender(raw, lp_eid)
                writer.inject_rpc(rewritten, label=f'ProductBook:{book}')
                log(f"[{tag}] [Shop] 🛒 客户端请求商品目录 [{book}] → 已下发 {len(rewritten) // 1024} KB (lp=0x{lp_eid:x})")
            else:
                writer.inject_rpc(primary_synth.build_empty_product_book_rpc(lp_eid, book), label=f'ProductBook:{book}:empty')
                log(f"[{tag}] [Shop] ⚠ 客户端请求商品目录 [{book}]，已回空目录响应")
            return True

        elif rpc.name == 'RequestPaymentMethods':
            writer.inject_rpc(primary_synth.build_handle_payment_methods_rpc(lp_eid), label='PaymentMethods')
            return True

        elif rpc.name == 'RequestBalanceUpdate':
            writer.inject([
                (0x0C814638, primary_codec.encode_component_delta(
                    lp_eid, [primary_codec.Component(83, world_state.build_store_currency_comp83_delta(9999, 9999))]
                )),
                (0x06A9613B, primary_synth.build_handle_payment_methods_rpc(lp_eid)),
                (0x06A9613B, primary_synth.build_on_login_bonus_rpc(lp_eid)),
            ], label='BalanceUpdate')
            return True

        elif rpc.name == 'UpdateFeaturedProduct':
            deal_ids = STORE_SANITIZER.deal_ids if STORE_SANITIZER else []
            writer.inject([
                (0x0C814638, primary_codec.encode_component_delta(
                    lp_eid, [primary_codec.Component(83, world_state.build_store_currency_comp83_delta(9999, 9999))]
                )),
                (0x06A9613B, primary_synth.build_handle_payment_methods_rpc(lp_eid)),
                (0x06A9613B, primary_synth.build_on_login_bonus_rpc(lp_eid)),
                (0x06A9613B, primary_synth.build_handle_deals_expirations_rpc(lp_eid, deal_ids)),
            ], label='FeaturedMeta')
            rc = STORE_SANITIZER.get_book_rpc('DAILY_DEALS', rpc_codec) if STORE_SANITIZER else STORE_CATALOG.get('DAILY_DEALS')
            if rc:
                writer.inject_rpc(primary_synth.rewrite_rpc_sender(rc, lp_eid), label='Featured:DAILY_DEALS')
            return True

        elif rpc.name in ('RequestPurchase', 'OnBuy', 'PurchaseListing', 'PurchaseProduct', 'BuyProduct'):
            writer.inject_rpc(primary_synth.build_handle_purchase_update_rpc(lp_eid, failed=False), label='PurchaseOK')
            writer.inject_rpc(primary_synth.build_play_claim_effect_rpc(lp_eid), label='PurchaseClaimFX')
            return True

        elif rpc.name == 'UseItemInSlot':
            rpg_state["hp"] = min(rpg_state["max_hp"], rpg_state["hp"] + int(rpg_state["max_hp"] * 0.45))
            rpg_state["energy"] = 100
            writer.inject_rpc(primary_synth.build_set_health_local_rpc(lp_eid, rpg_state["hp"]), label='FlaskHP')
            writer.inject_rpc(primary_synth.build_set_energy_local_rpc(lp_eid, 100), label='FlaskEN')
            writer.inject_rpc(primary_synth.build_play_claim_effect_rpc(lp_eid), label='FlaskFX')
            return True

        elif rpc.name == 'RequestImmediateRespawn':
            rpg_state["hp"] = rpg_state["max_hp"]
            rpg_state["energy"] = 100
            writer.inject_rpc(primary_synth.build_set_health_local_rpc(lp_eid, rpg_state["hp"]), label='RespawnHP')
            writer.inject_rpc(primary_synth.build_set_energy_local_rpc(lp_eid, 100), label='RespawnEN')
            writer.inject_rpc(primary_synth.build_on_player_resurrect_rpc(lp_eid), label='RespawnResurrect')
            return True
        return False

    buf = initial_buf
    conn.settimeout(0.5)
    dec_z = [None]
    try:
        while not stop_event.is_set():
            try: ch = conn.recv(65536)
            except socket.timeout: continue
            except OSError: break
            if not ch: break

            buf += ch
            while len(buf) >= 5:
                ln, flag = struct.unpack_from('<IB', buf, 0)
                if ln == 0 or ln > 4 * 1024 * 1024:
                    buf = b''
                    break
                if len(buf) < 5 + ln: break
                ct = buf[5:5 + ln]
                buf = buf[5 + ln:]
                pt = dec.decrypt(ct)
                payload = twn_stream.strip_padding(pt)
                if flag & 1:
                    # 客户端偶尔也会压缩（实测只在连接开头的 #3/#4 帧），
                    # 不处理会让这两帧的 2.4KB 世界同步块丢失。
                    if dec_z[0] is None:
                        dec_z[0] = zlib.decompressobj(15)
                    try:
                        payload = dec_z[0].decompress(payload)
                    except zlib.error:
                        payload = b''

                for mid, body in parse_inner_msgs(payload):
                    c2s_count[0] += 1
                    last_c2s_t[0] = time.time()
                    if mid not in c2s_seen:
                        c2s_seen.append(mid)
                        log(f"[{tag}] [C2S] ← 新上行 0x{mid:08x} (len={len(body)}, "
                            f"连接后 {time.time() - t_conn[0]:.2f}s, 第 {c2s_count[0]} 条)")
                        if mid == 0x06a9613b:
                            log(f"[{tag}] ★★★ 客户端已真正进入世界（首条游戏 RPC，"
                                f"连接后 {time.time() - t_conn[0]:.2f}s）")
                    if cn_gs_diag and mid != 0x06a9613b:
                        cnt = c2s_diag_counts.get(mid, 0) + 1
                        c2s_diag_counts[mid] = cnt
                        if cnt <= 3:
                            hx = body[:64].hex()
                            ac = ''.join(chr(x) if 32 <= x < 127 else '.' for x in body[:64])
                            log(f"[{tag}] [CN-GS-DIAG] C2S 0x{mid:08x} #{cnt} (len={len(body)}, "
                                f"played={played()}/{total}): {hx} | {ac}")
                    if mid == 0x06a9613b:
                        rpc = rpc_codec.parse(body)
                        proj_hit = False
                        if rpc.ok:
                            rpc_stats[rpc.name] = rpc_stats.get(rpc.name, 0) + 1
                            if rpc.name in ('BeginOrQueueInteraction', 'EndOrQueueInteraction',
                                            'Loot', 'RequestProductList', 'RequestPaymentMethods',
                                            'RequestBalanceUpdate', 'UpdateFeaturedProduct',
                                            'RequestPurchase', 'OnBuy', 'PurchaseListing',
                                            'PurchaseProduct', 'BuyProduct', 'UseItemInSlot',
                                            'RequestImmediateRespawn'):
                                if handle_interaction_rpc(rpc):
                                    continue
                            if rpc.name == 'ReceiveItemRPCFromClient':
                                m_name, n_coords, n_aux = world_terrain.handle_client_block_rpc(
                                    server_port, _peer_ip(conn), body, sender_eid=rpc.sender
                                )
                                if m_name and n_aux > 0:
                                    log(f"[{tag}]   方块交互 {m_name}: {n_coords} 坐标 -> 推送 {n_aux} 条 Aux 体素更新")
                                if m_name == 'SetProjectileOrigin':
                                    proj_hit = True

                        asc = ''.join(chr(x) if 32 <= x < 127 else '.' for x in body)

                        is_attack = proj_hit
                        skill_name = "弹道射击" if proj_hit else ""
                        base_dmg = random.randint(1800, 2600) if proj_hit else 0

                        if "basic_shoot_always_charge" in asc:
                            is_attack = True
                            skill_name = "枪械师聚气蓄力重炮"
                            base_dmg = random.randint(3800, 5600)
                        elif "basic_shoot" in asc:
                            is_attack = True
                            skill_name = "枪械师开火速射"
                            base_dmg = random.randint(1400, 2200)
                        elif "friend_cannon" in asc:
                            is_attack = True
                            skill_name = "神龙巨炮轰鸣"
                            base_dmg = random.randint(6800, 9500)
                        elif "basic_attack" in asc:
                            is_attack = True
                            skill_name = "挥舞武器普攻"
                            base_dmg = random.randint(1600, 2500)
                        elif "boomerang" in asc:
                            is_attack = True
                            skill_name = "飞弹回旋镖"
                            base_dmg = random.randint(2400, 3600)

                        if is_attack:
                            lp_eid = _norm_eid(player_id[0])
                            living = [m for m in monsters if m["alive"]]
                            if living:
                                target = living[0]
                                is_crit = random.random() < 0.35
                                final_dmg = int(base_dmg * 2.2) if is_crit else base_dmg
                                crit_text = " 【⚡暴击!!】" if is_crit else ""
                                target["hp"] = max(0, target["hp"] - final_dmg)
                                t_eid = target.get("eid", lp_eid + 0x100)
                                writer.inject_rpc(primary_synth.build_queue_combat_text_rpc(lp_eid, t_eid, final_dmg, crit=is_crit), label='CombatText')
                                writer.inject_rpc(primary_synth.build_damage_received_rpc(t_eid, lp_eid, crit=is_crit), label='DamageRecv')
                                log(f"[{tag}] [Combat] 💥 {skill_name} 命中目标【{target['name']}】！造成 {final_dmg} 点伤害{crit_text} (剩余血量: {target['hp']}/{target['max_hp']})")

                                if target["hp"] <= 0:
                                    target["alive"] = False
                                    writer.inject_rpc(primary_synth.build_play_dying_effects_rpc(t_eid), label='MobDyingFX')
                                    writer.inject_rpc(primary_synth.build_grant_experience_rpc(lp_eid, 48), label='GrantXP')
                                    writer.inject_rpc(primary_synth.build_on_queued_text_item_rpc(lp_eid, "$prefabs_item_crafting_warpseed_item_name", 1), label='DropToast')
                                    log(f"[{tag}] [Combat] ☠ 【{target['name']}】已被彻底消灭！触发官服掉落机制！")
                                    new_loot_id = 0x5000 + len(loot_drops) + 1
                                    flux_amt = random.randint(50, 180)
                                    glim_amt = random.randint(120, 350)
                                    loot_drops[new_loot_id] = {"flux": flux_amt, "glim": glim_amt, "name": target["name"]}
                                    log(f"[{tag}] [Loot] ✨ 地面生成高阶战利品金币箱 (Loot EntityID=0x{new_loot_id:06x})！靠近按 [E] 拾取")
                            else:
                                log(f"[{tag}] [Combat] 💥 {skill_name} 释放！前方区域怪物已全部清空，正在重生地宫魔物...")
                                for m in monsters:
                                    m["hp"] = m["max_hp"]
                                    m["alive"] = True

                        elif "ability_dodge" in asc:
                            log(f"[{tag}] [Combat] 💨 玩家翻滚闪避 ability_dodge！")

                        elif "Loot" in asc:
                            loot_id = struct.unpack_from('<I', body, 7)[0] if len(body) >= 11 else 0
                            drop = loot_drops.get(loot_id, {"flux": 88, "glim": 210, "name": "野外战利品"})
                            log(f"[{tag}] [Loot] 💎 玩家按下 [E] 拾取战利品 (0x{loot_id:06x}) 成功！获得: 原晶 (Flux) +{drop['flux']}, 锻造石 (Glim) +{drop['glim']}！已存入背包！")

                        elif "FinishTeleport" in asc:
                            tp_x, tp_y, tp_z = 0.0, 0.0, 0.0
                            if len(body) >= 20:
                                try:
                                    for boff in range(len(body) - 12):
                                        fx, fy, fz = struct.unpack_from('<fff', body, boff)
                                        if 10.0 < abs(fx) < 10000.0 and 10.0 < fy < 300.0:
                                            tp_x, tp_y, tp_z = fx, fy, fz
                                            break
                                except Exception: pass
                            log(f"[{tag}] [Teleport] 🌌 玩家传送完成！当前世界坐标: [{tp_x:.1f}, {tp_y:.1f}, {tp_z:.1f}]")

                        elif "SetClientMounted" in asc:
                            is_mount = (b"\x01" in body[-4:])
                            act = "骑乘神龙坐骑出战" if is_mount else "下马步行"
                            log(f"[{tag}] [Mount] {act}")

                        elif "EnableWingsMovement" in asc:
                            log(f"[{tag}] [Wings] 🪽 展开滑翔翼！进入空中自由滑翔形态")
                        elif "DisableWingsMovement" in asc:
                            log(f"[{tag}] [Wings] 🪽 收起滑翔翼！平稳降落至地面")

                        elif "ability_homeworld" in asc:
                            log(f"[{tag}] [Teleport] ★ 玩家按下 [H] 回城键！正在启动无缝切回主城广场...")
                            for trigger in ACTIVE_LS_CONNECTIONS:
                                trigger(37012)

                        elif rpc.name == 'MovementUpdate':
                            track_movement(rpc, time.time())

                    elif mid == 0x0825831a:
                        pass
                    elif mid in (0x01aaf303, 0x0f99ae77, 0x0e7f02ac, 0x01fd6115):
                        pass

    except Exception as e:
        log(f"[{tag}] 主连接异常: {e}")
    finally:
        stop_event.set()
        writer.close()
        uptime = time.time() - t_conn[0]
        log(f"[{tag}] [C2S] 本次共收上行 {c2s_count[0]} 条 / {len(c2s_seen)} 种: "
            + ", ".join(f"0x{m:08x}" for m in c2s_seen[:14]))
        log(f"[{tag}] 世界 [{world_name}] 主连接断开 (回放 {played()}/{total} 帧 / 注入 {writer.injected} 条)")
        # ── 会话体检：一眼看出这场到底玩到了什么程度 ──────────────────
        top = sorted(rpc_stats.items(), key=lambda kv: -kv[1])[:6]
        log(f"[{tag}] ══ 会话体检 (在线 {uptime:.0f}s) ══")
        log(f"[{tag}]   回放帧 {played()}/{total}（{'完整' if played() >= total else '被中断'}）"
            f" | 注入 {writer.injected} 条 | 上行 {c2s_count[0]} 条 / {len(c2s_seen)} 种")
        if top:
            log(f"[{tag}]   客户端 RPC 排行: "
                + ", ".join(f"{n}×{c}" for n, c in top))
        st = pos_state
        if st["first"]:
            f0 = st["first"]
            l0 = st["last"]
            log(f"[{tag}]   坐标 首 ({f0[0]:.1f}, {f0[1]:.1f}, {f0[2]:.1f}) → "
                f"末 ({l0[0]:.1f}, {l0[1]:.1f}, {l0[2]:.1f}) | 累计水平位移 {st['travel']:.1f}m")
            log(f"[{tag}]   高度区间 {st['y_min']:.1f} → {st['y_max']:.1f}"
                + ("  ⚠ 有坠落（落差 > 20）" if (st['y_max'] - st['y_min']) > 20 else "  ✓ 站得住"))
            log(f"[{tag}]   移动判定: " + ("✓ 能走（位移 > 2m）" if st["moved_ok"]
                                        else "✗ 没测到水平位移 —— 可能是原地没动，也可能被卡住"))
        else:
            log(f"[{tag}]   ✗ 整场没有 MovementUpdate → 客户端没上报过位置")
        if inter_state["sent"]:
            log(f"[{tag}]   交互: 下发 {inter_state['sent']} 条 BeginInteraction（已去抖）")


AUX_MAX_CHUNKS_PER_FRAME = 8
AUX_MAX_FRAME_PLAIN_BYTES = 48000


def _aux_max_frame_plain_bytes() -> int:
    return AUX_MAX_FRAME_PLAIN_BYTES


def pack_aux_msg_batches(
    msgs: list[tuple[int, bytes]],
    *,
    max_msgs: int = AUX_MAX_CHUNKS_PER_FRAME,
    max_bytes: int = AUX_MAX_FRAME_PLAIN_BYTES,
) -> list[list[tuple[int, bytes]]]:
    """Split Aux messages into client-safe frames (<=8 msgs and <=48KB plaintext, matching 461 official limits)."""
    batches: list[list[tuple[int, bytes]]] = []
    cur: list[tuple[int, bytes]] = []
    cur_bytes = 0
    for mid, body in msgs:
        msg_bytes = 8 + len(body)
        if cur and (len(cur) >= max_msgs or (cur_bytes + msg_bytes + 16) > max_bytes):
            batches.append(cur)
            cur = []
            cur_bytes = 0
        cur.append((mid, body))
        cur_bytes += msg_bytes
    if cur:
        batches.append(cur)
    return batches


def handle_aux_world(conn, tag, dec, server_port, initial_buf=b''):
    world_entry = get_world_for_port(server_port)
    world_name = world_entry["name"]
    t_mode = world_entry.get("terrain_mode", "raw")
    biome_key = str(world_entry.get("biome") or world_terrain.WORLD_BIOME_BY_PORT.get(server_port, "highlands"))
    is_hybrid_hub = (t_mode == "hybrid_hub")
    is_hybrid_world = (t_mode == "hybrid_world")
    proc_terrain = is_hybrid_hub or is_hybrid_world or (t_mode == "proc") or (
        server_port != 37012
        and os.environ.get("TROVE_PROC_TERRAIN", "0") == "1"
        and t_mode != "raw"
    )
    peer_ip = _peer_ip(conn)
    tracker = None

    stop_event = threading.Event()
    # idx=已下发帧数, acks=客户端回报的区块确认数, chunks=程序化区块下发数
    state = {"idx": 0, "acks": 0, "chunks": 0}
    _send_proc_aux = None

    if proc_terrain:
        saved_sp = world_terrain.get_session_spawn(server_port, peer_ip)
        if saved_sp is not None:
            spawn_x, spawn_z = saved_sp
        elif server_port in world_terrain.WORLD_SPAWNS_BY_PORT:
            spawn_x, spawn_z = world_terrain.WORLD_SPAWNS_BY_PORT[server_port]
        elif world_name == "adv_live":
            spawn_x, spawn_z = world_terrain.DEFAULT_SPAWN_X, world_terrain.DEFAULT_SPAWN_Z
        else:
            spawn_x, spawn_z = (world_entry.get("_proc_spawn")
                                or world_terrain.infer_spawn_from_aux(world_entry.get("aux_frames")))
            world_entry["_proc_spawn"] = (spawn_x, spawn_z)

        captured_init054 = None
        captured_map = None
        aux_p = world_entry.get("aux_path") or ""
        stream_r, unload_r = (14, 22) if world_state.comp40_is_intl() else (11, 18)
        if is_hybrid_hub or is_hybrid_world or (aux_p and os.environ.get("TROVE_HYBRID_CAPTURED", "1") == "1"):
            hub_aux_p = aux_p or os.path.join(ASSETS_DIR, "adventure2_live_aux.raw")
            if isinstance(hub_aux_p, str) and ";" in hub_aux_p:
                hub_aux_arg = [p.strip() for p in hub_aux_p.split(";") if p.strip()]
            else:
                hub_aux_arg = hub_aux_p
            captured_init054, captured_map = world_terrain.load_captured_chunk_map(hub_aux_arg)
            tracker = world_terrain.create_session_tracker(
                world_name, server_port, peer_ip, spawn_x=spawn_x, spawn_z=spawn_z, biome=biome_key,
                captured_chunks=captured_map, init_radius=4, stream_radius=stream_r, unload_radius=unload_r,
            )
        else:
            tracker = world_terrain.create_session_tracker(
                world_name, server_port, peer_ip, spawn_x=spawn_x, spawn_z=spawn_z, biome=biome_key,
                init_radius=4, stream_radius=stream_r, unload_radius=unload_r,
            )
        total = -1
        proc_cfb = twn_stream.CFB128Stream()
        proc_send_lock = threading.Lock()
        cap_cnt = len(captured_map) if captured_map else 0
        mode_desc = "混合无限主城" if is_hybrid_hub else ("混合实测无限" if is_hybrid_world else "自主程序化")
        log(f"[{tag}] ★★★ 识别为辅助体素流 (0x05dc5cbf)！启用世界 [{world_name}] "
            f"{mode_desc}地形流式引擎 "
            f"(biome={biome_key}, cap={cap_cnt} | 出生点 ~({spawn_x:.0f}, {spawn_z:.0f}))...")

        def _send_proc_aux(msgs):
            if not msgs or stop_event.is_set():
                return
            with proc_send_lock:
                if stop_event.is_set():
                    return
                frame = world_terrain.encrypt_aux_messages(proc_cfb, msgs)
                twn_stream.sendall_resilient(conn, frame, stop_event=stop_event, max_wait=30.0)
                state["idx"] += 1

        def aux_chunk_streamer():
            if stop_event.is_set():
                return
            try:
                _send_proc_aux([(0x054AC0C3, captured_init054 or world_terrain.build_aux_init_0x054ac0c3())])

                t_sync0 = time.time()
                world_terrain.wait_primary_world_ready(
                    server_port, peer_ip, stop_event=stop_event, timeout=5.0
                )
                if stop_event.wait(0.05):
                    return
                sync_dt = time.time() - t_sync0
                t0 = time.time()

                effective_cap = (
                    tracker.cache.captured_chunks
                    if tracker.cache.captured_chunks is not None
                    else captured_map
                )
                if is_hybrid_hub and effective_cap:
                    scx = world_terrain.snap_chunk(spawn_x)
                    scz = world_terrain.snap_chunk(spawn_z)
                    coord_set = set(effective_cap.keys()) | set(tracker.initial_coords())
                    init_coords = sorted(
                        coord_set,
                        key=lambda c: ((c[0] - scx) ** 2 + (c[1] - scz) ** 2, abs(c[0] - scx), abs(c[1] - scz)),
                    )[:81]
                else:
                    init_coords = tracker.initial_coords()[:81]
                _send_proc_aux([(0x0688C5F2, world_terrain.build_manifest_0x0688c5f2(init_coords))])

                # Phase A: immediate 25 chunks around player feet (minimal batch latency, <=48KB safe frame)
                inner_coords = init_coords[:25]
                outer_coords = init_coords[25:]
                for bi in range(0, len(inner_coords), 5):
                    if stop_event.is_set():
                        return
                    batch = inner_coords[bi:bi + 5]
                    msgs = [
                        (0x0744D098, world_terrain.get_chunk_msg_body_with_overrides(tracker.cache, server_port, cx, cz))
                        for cx, cz in batch
                    ]
                    msgs.extend(world_terrain.get_override_deltas(server_port, batch))
                    for sub_msgs in pack_aux_msg_batches(
                        msgs, max_msgs=5, max_bytes=_aux_max_frame_plain_bytes()
                    ):
                        _send_proc_aux(sub_msgs)
                    tracker.mark_sent(batch)
                    state["chunks"] += len(batch)

                # Phase B: client-safe <=8-chunk & <=48KB bursts matching 461 official frame limits
                for bi in range(0, len(outer_coords), AUX_MAX_CHUNKS_PER_FRAME):
                    if stop_event.is_set():
                        return
                    batch = outer_coords[bi:bi + AUX_MAX_CHUNKS_PER_FRAME]
                    msgs = [
                        (0x0744D098, world_terrain.get_chunk_msg_body_with_overrides(tracker.cache, server_port, cx, cz))
                        for cx, cz in batch
                    ]
                    msgs.extend(world_terrain.get_override_deltas(server_port, batch))
                    for sub_msgs in pack_aux_msg_batches(
                        msgs, max_msgs=AUX_MAX_CHUNKS_PER_FRAME, max_bytes=_aux_max_frame_plain_bytes()
                    ):
                        _send_proc_aux(sub_msgs)
                    tracker.mark_sent(batch)
                    state["chunks"] += len(batch)

                reinforce_coords = [
                    c for c in inner_coords[:5]
                    if not world_terrain.chunk_has_overrides(server_port, c[0], c[1])
                ]
                if not stop_event.is_set() and reinforce_coords:
                    r_msgs = [
                        (0x0744D098, world_terrain.get_chunk_msg_body_with_overrides(tracker.cache, server_port, cx, cz))
                        for cx, cz in reinforce_coords
                    ]
                    r_msgs.extend(world_terrain.get_override_deltas(server_port, reinforce_coords))
                    for sub_msgs in pack_aux_msg_batches(
                        r_msgs, max_msgs=5, max_bytes=_aux_max_frame_plain_bytes()
                    ):
                        _send_proc_aux(sub_msgs)

                log(f"[{tag}] → 程序化出生点周边初始 {len(init_coords)} 区块已下发 "
                    f"({state['idx']} 帧, 等主服就绪 {sync_dt:.2f}s / 推送 {time.time() - t0:.2f}s, "
                    f"含出生点核心 {len(reinforce_coords)} 块加固)")
                # Sync initial Aux ack channel right after first chunk burst (matches official Aux fr[5])
                _send_proc_aux([(0x0D5E6671, b"\x0f")])
                last_sync_t = time.monotonic()

                def _send_aux_sync():
                    nonlocal last_sync_t
                    now_m = time.monotonic()
                    dt = max(0.05, min(2.0, now_m - last_sync_t))
                    last_sync_t = now_m
                    _send_proc_aux([(0x0D5E6671, b"\x05" + struct.pack("<d", dt) + b"\x0f")])

                while not stop_event.is_set():
                    tracker.dirty_ev.wait(timeout=0.05)
                    tracker.dirty_ev.clear()
                    batches_since_sync = 0
                    while not stop_event.is_set():
                        pending_aux = tracker.pop_pending_aux()
                        if pending_aux:
                            for sub_msgs in pack_aux_msg_batches(
                                pending_aux, max_msgs=24, max_bytes=_aux_max_frame_plain_bytes()
                            ):
                                _send_proc_aux(sub_msgs)
                            batches_since_sync += 1
                        chunk_msgs, unload_msgs = tracker.next_stream_batch(batch_size=12, allow_unload=True)
                        if not pending_aux and not chunk_msgs and not unload_msgs:
                            break
                        if chunk_msgs:
                            for sub_msgs in pack_aux_msg_batches(
                                chunk_msgs,
                                max_msgs=AUX_MAX_CHUNKS_PER_FRAME,
                                max_bytes=_aux_max_frame_plain_bytes(),
                            ):
                                _send_proc_aux(sub_msgs)
                            state["chunks"] += len(chunk_msgs)
                            batches_since_sync += 1
                        if unload_msgs:
                            for sub_msgs in pack_aux_msg_batches(
                                unload_msgs,
                                max_msgs=16,
                                max_bytes=16384,
                            ):
                                _send_proc_aux(sub_msgs)
                            batches_since_sync += 1
                        if chunk_msgs or unload_msgs:
                            if batches_since_sync >= 2:
                                _send_aux_sync()
                                batches_since_sync = 0
                            if chunk_msgs:
                                time.sleep(0.004)
                        elif GATE:
                            time.sleep(0.002)
                    if not stop_event.is_set():
                        if batches_since_sync > 0 or (time.monotonic() - last_sync_t) >= 0.25:
                            _send_aux_sync()
            except Exception as e_aux_s:
                log(f"[{tag}] [AuxStreamErr] {e_aux_s!r}")
                stop_event.set()
    else:
        if os.environ.get("TROVE_CN_GS_SYNTH", "0") == "1":
            if "_cn_1044_aux_frames" not in world_entry:
                world_entry["_cn_1044_aux_frames"] = adapt_cn_1044_aux_frames(world_entry["aux_frames"])
            aux_frames = world_entry["_cn_1044_aux_frames"]
        else:
            aux_frames = world_entry["aux_frames"]

        total = len(aux_frames)
        log(f"[{tag}] ★★★ 识别为辅助体素流 (0x05dc5cbf)！开始为世界 [{world_name}] 推送地形体素 (共 {total} 帧)...")

        def aux_chunk_streamer():
            """按官服安全节奏快速下发，兼顾初期防穿地与主城远景快速成型。"""
            init_n = min(100, total)
            t0 = time.time()
            time.sleep(0.8)
            for fi in range(init_n):
                if stop_event.is_set():
                    return
                try:
                    twn_stream.sendall_resilient(conn, aux_frames[fi], stop_event=stop_event, max_wait=30.0)
                except Exception:
                    stop_event.set()
                    return
                state["idx"] = fi + 1
                time.sleep(0.02)
            log(f"[{tag}] → 出生点周边初始区块包已下发 "
                f"(Frames #0..#{init_n - 1}, {init_n} 帧, 耗时 {time.time() - t0:.1f}s)")

            cur = init_n
            while not stop_event.is_set() and cur < total:
                try:
                    end = min(cur + 10, total)
                    for fi in range(cur, end):
                        twn_stream.sendall_resilient(conn, aux_frames[fi], stop_event=stop_event, max_wait=30.0)
                    cur = end
                    state["idx"] = cur
                except Exception:
                    break
                time.sleep(0.025)
            if cur >= total and not stop_event.is_set():
                log(f"[{tag}] [AuxStream] ★ 世界 [{world_name}] 全量 {total} 帧体素地形已按节奏下发完毕")

    streamer_thread = threading.Thread(target=aux_chunk_streamer, daemon=True)
    streamer_thread.start()

    # 监听体素确认（客户端每消费一批区块就会回 0x0d5e6671，是判断地形是否真的上屏的唯一实测信号）
    cn_gs_diag = os.environ.get("TROVE_CN_GS_DIAG", "0") == "1"
    aux_diag_counts = {}
    buf = initial_buf
    conn.settimeout(30.0)
    last_report = time.time()
    aux_dec_z = None
    first_pass = len(buf) >= 5
    try:
        while not stop_event.is_set():
            if first_pass:
                first_pass = False
                ch, eof = b'', False
            else:
                try:
                    readable, _, _ = select.select([conn], [], [], 0.5)
                    if not readable:
                        ch, eof = b'', False
                    else:
                        ch = conn.recv(65536)
                        eof = not ch
                except socket.timeout:
                    ch, eof = b'', False
                except OSError:
                    break
            if eof:
                break

            if ch:
                buf += ch
            if len(buf) >= 5:
                while len(buf) >= 5:
                    ln, flag = struct.unpack_from('<IB', buf, 0)
                    if ln == 0 or ln > 4 * 1024 * 1024:
                        buf = b''
                        break
                    if len(buf) < 5 + ln:
                        break
                    ct = buf[5:5 + ln]
                    buf = buf[5 + ln:]
                    pt = dec.decrypt(ct)

                    body = twn_stream.strip_padding(pt)
                    if flag & 1:
                        if aux_dec_z is None:
                            aux_dec_z = zlib.decompressobj(15)
                        try:
                            body = aux_dec_z.decompress(body)
                        except zlib.error:
                            continue
                    for mid, msg in twn_stream.parse_messages(body):
                        if mid == 0x0d5e6671:
                            state["acks"] += 1
                        if cn_gs_diag and (mid != 0x0d5e6671 or state["acks"] == 1):
                            cnt = aux_diag_counts.get(mid, 0) + 1
                            aux_diag_counts[mid] = cnt
                            if cnt <= 3:
                                log(f"[{tag}] [CN-AUX-DIAG] C2S 0x{mid:08x} #{cnt} (len={len(msg)}): "
                                    f"{msg[:48].hex()}")

            now = time.time()
            if now - last_report >= 3.0:
                last_report = now
                if proc_terrain:
                    log(f"[{tag}] [Aux] 客户端区块确认 {state['acks']} 条 / "
                        f"已动态下发 {state['chunks']} 块 ({state['idx']} 帧, 缓存 {tracker.cache.stats()})")
                else:
                    log(f"[{tag}] [Aux] 客户端区块确认 {state['acks']} 条 / "
                        f"已下发 {state['idx']}/{total} 帧")
    except Exception as e:
        log(f"[{tag}] Aux 结束: {e}")
    finally:
        stop_event.set()
        if tracker is not None:
            world_terrain.unregister_session_tracker(server_port, peer_ip, tracker)


def serve_world(conn, addr, server_port):
    tag = f"W:{addr[1]}"
    log(f"[{tag}] 客户端连接世界服端口 :{server_port}")
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 4 * 1024 * 1024)
        conn.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
    except OSError:
        pass

    dec = AES.new(KEY, AES.MODE_CFB, iv=IV, segment_size=128)
    enc = AES.new(KEY, AES.MODE_CFB, iv=IV, segment_size=128)
    conn.settimeout(5.0)
    buf = b''
    first_mid = None
    first_plain = b''
    remaining_buf = b''

    try:
        # 只窥探第一帧用于分流（主连接 / 体素流）。
        # 实测全部抓包的首帧 flag 都是 0（未压缩），所以这里不需要 zlib 状态。
        t0 = time.time()
        common_sent = False
        cn_gscommon = os.environ.get('TROVE_CN_GSCOMMON', '1') == '1'
        timed_out = False
        while True:
            if len(buf) >= 5:
                ln, flag = struct.unpack_from('<IB', buf, 0)
                if ln == 0 or ln > 4 * 1024 * 1024:
                    remaining_buf = b''
                    break
                if len(buf) >= 5 + ln:
                    ct = buf[5:5 + ln]
                    remaining_buf = buf[5 + ln:]
                    first_plain = twn_stream.strip_padding(dec.decrypt(ct))
                    for mid, body in twn_stream.parse_messages(first_plain):
                        first_mid = mid
                        break
                    break
            if len(buf) > 1024 * 1024:
                # 首帧异常巨大：把已收到的都交给后续处理，别丢字节
                remaining_buf = buf
                break
            # ★ 国服诊断：客户端连上后沉默（等服务器先说话？）→ 可选在 1.5s 后主动发
            #   0x0c66af4f Common（客户端连接前就注册了它的处理器；461 因立即发 Hello 不会触发）。
            if (cn_gscommon and not common_sent and not buf
                    and time.time() - t0 >= 1.5):
                try:
                    ct2 = enc.encrypt(build_msg(0x0c66af4f, b'\x01\x0f'))
                    conn.sendall(struct.pack('<IB', len(ct2), 0) + ct2)
                    common_sent = True
                    log(f"[{tag}] ★ 已主动下发 0x0c66af4f Common（沉默 {time.time()-t0:.1f}s，CN 模式）")
                except OSError:
                    pass
            try:
                ch = conn.recv(4096)
            except socket.timeout:
                timed_out = True
                break
            if not ch:
                break
            buf += ch

        if first_mid == 0x0644cc1e:
            hello = ''.join(chr(x) if 32 <= x < 127 else '.' for x in first_plain[5:72])
            peer_w = _peer_ip(conn)
            w_acct = resolve_account_from_twn_payload(first_plain, peer_ip=peer_w)
            if w_acct is None:
                w_acct, _ = resolve_or_create_account("", "", "", peer_ip=peer_w)
            log(f"[{tag}] [Hello] 客户端登录身份: {hello} -> 账号={w_acct.get('username')} (aid={w_acct.get('account_id')})")
            handle_primary_world(conn, tag, dec, server_port, remaining_buf, account_info=w_acct)
        elif first_mid == 0x05dc5cbf:
            handle_aux_world(conn, tag, dec, server_port, remaining_buf)
        else:
            # ★ 端口探活：拉起器/监控脚本 connect 后立刻 close，一个字节都不发。
            #   这种连接不是客户端，绝不能拿 3440 帧去喂它（会刷出「只发出 1 帧」的假故障）。
            if first_mid is None and not first_plain:
                extra = ''
                if buf:
                    extra = f"，但收到 {len(buf)}B 原始字节: {buf[:64].hex(' ')}"
                if timed_out:
                    extra += f" [等待超时 {time.time()-t0:.1f}s]"
                log(f"[{tag}] 端口探活/空连接（未发送任何完整帧{extra}），忽略")
                return
            mid_str = f"0x{first_mid:08x}" if first_mid is not None else "None"
            head = first_plain[:48].hex()
            log(f"[{tag}] 未知首帧 mid={mid_str} head={head}，默认作为主连接处理")
            handle_primary_world(conn, tag, dec, server_port, remaining_buf)

    except Exception as e:
        log(f"[{tag}] 连接异常: {e}")
    finally:
        try: conn.close()
        except Exception: pass


def listener(port, handler, name, *args):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    try:
        s.bind(('0.0.0.0', port))
        s.listen(64)
        log(f"[{name}] 成功监听端口 :{port}")
    except Exception as e:
        log(f"[{name}] 绑定端口 :{port} 失败: {e}")
        return

    while True:
        try:
            conn, addr = s.accept()
            threading.Thread(target=handler, args=(conn, addr, *args), daemon=True).start()
        except Exception as e:
            log(f"[{name}] accept 异常: {e}")
            break


def main():
    log("=" * 66)
    log("Trove CN 1.0.1044 国服私服核心驱动 v26 (无 XIGNCODE / 全动态世界引擎)")
    log("=" * 66)

    load_config_and_assets()

    threading.Thread(target=listener, args=(HTTP_PORT, handle_http, 'HTTP'), daemon=True).start()

    for p in LS_PORTS:
        threading.Thread(target=listener, args=(p, serve_ls, f'LS_{p}'), daemon=True).start()

    for p in WORLD_PORTS:
        threading.Thread(
            target=listener, args=(p + WORLD_PORT_OFFSET, serve_world, f'WORLD_{p + WORLD_PORT_OFFSET}', p), daemon=True
        ).start()

    def _boot_prewarm():
        t_pw = time.perf_counter()
        try:
            world_terrain._get_world_structures()
            store_pw = primary_synth.get_template_store()
            is_intl_pw = world_state.comp40_is_intl()
            if is_intl_pw:
                world_state.load_intl461_valid_assets()
                world_state._load_client461_blueprint_path_map()
                cols_pw = world_state.get_all_client461_collections()
                store_pw.build_local_player_msg(
                    67.5, 86.1, 64.5, class_id=11, unlocked_collections=cols_pw,
                )
            else:
                world_state.load_cn1044_valid_assets()
                world_state._get_cn1044_zh_loc_map()
            if os.environ.get("TROVE_BOOT_PREWARM", "1") == "1":
                target_keys = list(WORLD_DATA.keys()) if is_intl_pw else [DEFAULT_WORLD_KEY]
                for w_key_pw in target_keys:
                    w_ent_pw = WORLD_DATA.get(w_key_pw)
                    if not w_ent_pw:
                        continue
                    if w_key_pw == "hub_live" and w_ent_pw.get("aux_path"):
                        _, cap_hub = world_terrain.load_captured_chunk_map(w_ent_pw["aux_path"])
                        sx_h, sz_h = world_terrain.WORLD_SPAWNS_BY_PORT.get(37012, (67.5, 64.5))
                        world_terrain.prewarm_world_spawn(
                            w_ent_pw.get("name", "实测真官服主城"), 37012, sx_h, sz_h, biome="hub_outer",
                            captured_chunks=cap_hub, radius=2, max_workers=4,
                        )
                        continue
                    if w_ent_pw.get("terrain_mode") != "proc":
                        continue
                    p_d = int(w_ent_pw.get("port", 37020))
                    b_d = str(w_ent_pw.get("biome", "highlands"))
                    sx_d, sz_d = world_terrain.WORLD_SPAWNS_BY_PORT.get(
                        p_d, (world_terrain.DEFAULT_SPAWN_X, world_terrain.DEFAULT_SPAWN_Z)
                    )
                    cc_pw = world_terrain.get_world_chunk_cache(
                        w_ent_pw.get("name", w_key_pw), sx_d, sz_d, biome=b_d,
                    )
                    cc_pw.prewarm_coords(
                        world_terrain.spiral_chunk_coords(
                            world_terrain.snap_chunk(sx_d), world_terrain.snap_chunk(sz_d), 2
                        ),
                        max_workers=4,
                    )
                    if hasattr(cc_pw.generator, "get_dungeon_sites_near"):
                        dngs_pw = cc_pw.generator.get_dungeon_sites_near(
                            float(cc_pw.generator.spawn_x), float(cc_pw.generator.spawn_z), radius=1400.0
                        )
                        cc_pw.generator._cached_worldmap_dngs = dngs_pw
            log(f"[PREWARM] 服务端静态资产与初始区块预热完成 ({time.perf_counter() - t_pw:.2f}s)")
        except Exception as e_pw:
            log(f"[WARN] 预热线程异常: {e_pw}")

    threading.Thread(target=_boot_prewarm, name="boot-prewarm", daemon=True).start()

    log("=" * 66)
    log(
        f"全部服务已上线！协议={os.environ.get('TROVE_COMP40_FORMAT', '1044')} | "
        f"HTTP=:{HTTP_PORT} | LS={LS_PORTS} | 世界偏移=+{WORLD_PORT_OFFSET} | 默认=[{DEFAULT_WORLD_KEY}]"
    )
    log("可用世界端口:")
    for k, v in WORLD_DATA.items():
        log(
            f"  • :{v['port'] + WORLD_PORT_OFFSET} (逻辑 :{v['port']}) -> [{v['name']}] "
            f"(主流 {len(v['primary_frames'])} 帧 / 体素流 {len(v['aux_frames'])} 帧)"
        )
    log("=" * 66)
    log("★ 准备就绪！双击【启动国服私服_一键畅玩.bat】进入游戏！")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        log("服务器正常退出")


if __name__ == '__main__':
    main()
