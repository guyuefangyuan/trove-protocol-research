#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
start_cn1044_game.py — 宝藏世界国服 1.0.1044 独立私服一键启动器

特性:
  1. 独立目录运行: 客户端位于同级 Client1044\\Trove.exe（无 XIGNCODE3），与 461 国际服彻底隔离。
  2. 零二进制补丁: 不修改 Trove.exe 或 PlatFormSDK.dll，也不挂载任何 Win32 模拟点击脚本。
  3. 全功能国服环境: 自动配置 TROVE_COMP40_FORMAT=1044 + 程序化无限地形 + 动态世界实体/副本。
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(BASE_DIR)
CLIENT_DIR = os.environ.get("TROVE_CN1044_DIR", "").strip() or os.path.join(ROOT_DIR, "Client1044")
CLIENT_EXE = os.path.join(CLIENT_DIR, "Trove.exe")
SERVER_SCRIPT = os.path.join(BASE_DIR, "trove_server_v26.py")
CONFIG_FILE = os.path.join(BASE_DIR, "world_config.json")
LOG_FILE = os.path.join(BASE_DIR, "server26.log")

PYTHON_EXE = sys.executable
PORTS = [80, 6560, 6562, 20253, 37002, 37008] + list(range(37010, 37032))

CN_ENV = {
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
}


def set_current_world(world_key: str) -> bool:
    if not os.path.exists(CONFIG_FILE):
        return False
    try:
        cfg = json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
        if world_key in cfg.get("available_worlds", {}):
            cfg["default_world"] = world_key
            json.dump(cfg, open(CONFIG_FILE, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            return True
    except Exception:
        pass
    return False


def get_world_info() -> tuple[str, str, int]:
    key = "adv_live"
    if os.path.exists(CONFIG_FILE):
        try:
            cfg = json.load(open(CONFIG_FILE, "r", encoding="utf-8"))
            key = cfg.get("default_world", "adv_live")
            info = cfg.get("available_worlds", {}).get(key, {})
            return key, info.get("name_zh", key), int(info.get("port", 37021))
        except Exception:
            pass
    return key, "断裂高地 (主世界)", 37021


def apply_cn_env(target_port: int) -> None:
    for k, v in CN_ENV.items():
        os.environ[k] = v
    wa_addr = f"127.0.0.1:{int(target_port)}".encode("ascii")
    os.environ.setdefault("TROVE_CN_LS_WA_PORT", str(int(target_port)))
    os.environ.setdefault("TROVE_CN_LS_WA_BODY", f"0e{len(wa_addr):02x}{wa_addr.hex()}12a195051e012a230a32013b200f")


def _upsert_ini_key(content: str, section: str, key: str, value: str) -> str:
    hdr = f"[{section}]"
    pat_sec = re.compile(rf"(?ms)^\[{re.escape(section)}\][^\[]*")
    m_sec = pat_sec.search(content)
    if not m_sec:
        sep = "\n\n" if content.strip() else ""
        return content.rstrip() + f"{sep}{hdr}\n{key} = {value}\n"
    block = m_sec.group(0)
    pat_key = re.compile(rf"(?m)^[ \t]*{re.escape(key)}[ \t]*=.*$")
    if pat_key.search(block):
        new_block = pat_key.sub(f"{key} = {value}", block, count=1)
    else:
        lines = block.splitlines(keepends=True)
        lines.insert(1, f"{key} = {value}\n")
        new_block = "".join(lines)
    return content[:m_sec.start()] + new_block + content[m_sec.end():]


def ensure_cn_client_cfg(target_port: int) -> None:
    """将 %APPDATA%\\Trove 与 Client1044 下的配置文件同步为纯净国服 1.0.1044 单机设置。"""
    appdata_cfg = os.path.join(os.environ.get("APPDATA", ""), "Trove", "Trove.cfg")
    game_cfg = os.path.join(CLIENT_DIR, "Trove.cfg")
    local_cfg = os.path.join(CLIENT_DIR, "Trove_local.cfg")

    updates = [
        ("Display", "Fullscreen", "false"),
        ("Display", "WindowMode", "0"),
        ("Display", "Width", "1280"),
        ("Display", "Height", "720"),
        ("Display", "X", "80"),
        ("Display", "Y", "50"),
        ("Display", "Language", "zh-CN"),
        ("Startup", "PlayIntroMovies", "0"),
        ("Auth", "ServerAddress", "127.0.0.1:80"),
        ("Auth", "ChannelId", "131"),
        ("Auth", "ChannelName", "TROVELIVE"),
        ("Auth", "UserName", "localplayer"),
        ("Auth", "CredentialsSection", "Credentials"),
        ("AuthServer", "Address", "127.0.0.1"),
        ("AuthServer", "Port", "6560"),
        ("GameServer", "Address", "127.0.0.1"),
        ("GameServer", "Port", str(int(target_port))),
        ("User", "LicenseRevision", "2015-07-07"),
        ("User", "UserName", "localplayer"),
        ("User", "ShowLoginScreen", "false"),
        ("User", "ShowFakeLoginScreen", "false"),
        ("User", "CredentialsSection", "Credentials"),
        ("Credentials", "Username", "localplayer"),
        ("Credentials", "Password", "localplayer"),
        ("Credentials", "Ticket", "LOCALTICKET-0001"),
        ("Credentials", "Signature", "LOCAL"),
        ("Qihoo360", "UseAsyncTokenRetrieval", "false"),
        ("Rendering", "device", "directx"),
        ("Rendering", "preset", "medium"),
        ("Rendering", "Bloom", "false"),
        ("Rendering", "SSAO", "false"),
        ("Rendering", "DrawDistance", "210"),
        ("Rendering", "ShaderComplexity", "0.8"),
        ("Logging", "MinPriority", "1"),
    ]

    for cfg_path in (appdata_cfg, game_cfg, local_cfg):
        try:
            os.makedirs(os.path.dirname(cfg_path), exist_ok=True)
            content = ""
            if os.path.exists(cfg_path):
                content = open(cfg_path, "r", encoding="utf-8", errors="ignore").read()
            for sec, k, v in updates:
                content = _upsert_ini_key(content, sec, k, v)
            open(cfg_path, "w", encoding="utf-8").write(content.strip() + "\n")
        except Exception as e:
            print(f"      ⚠ 写入配置 {cfg_path} 失败: {e}")

    lic_src = os.path.join(CLIENT_DIR, "License_cn.txt")
    if os.path.exists(lic_src):
        for dst_dir in (CLIENT_DIR, os.path.join(CLIENT_DIR, "languages", "zh-CN")):
            os.makedirs(dst_dir, exist_ok=True)
            for fn in ("License.txt", "$License_Filename"):
                dst = os.path.join(dst_dir, fn)
                if not os.path.exists(dst):
                    try:
                        shutil.copy2(lic_src, dst)
                    except Exception:
                        pass
    print(f"      ✓ 已同步国服配置 (Language=zh-CN, Auth=127.0.0.1:6560, GameServer=:{target_port})")


def is_port_listening(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.3)
            return s.connect_ex(("127.0.0.1", int(port))) == 0
    except Exception:
        return False


def wait_ports(ports: list[int], timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if all(is_port_listening(p) for p in ports):
            return True
        time.sleep(0.4)
    return False


def _listening_pids() -> set[str]:
    pids: set[str] = set()
    try:
        out = subprocess.run(
            ["netstat", "-ano"], capture_output=True, text=True,
            encoding="mbcs", errors="replace", timeout=15,
        ).stdout
    except Exception:
        return pids
    wanted = {str(p) for p in PORTS}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP" or parts[3].upper() != "LISTENING":
            continue
        if parts[1].rsplit(":", 1)[-1] in wanted:
            pids.add(parts[4])
    return pids


def _is_python_pid(pid: str) -> bool:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, encoding="mbcs", errors="replace", timeout=10,
        ).stdout
        return "python" in out.lower()
    except Exception:
        return False


def cleanup_old_servers() -> list[str]:
    killed: list[str] = []
    for pid in _listening_pids():
        if pid in ("0", "4") or not _is_python_pid(pid):
            continue
        subprocess.run(["taskkill", "/F", "/PID", pid], capture_output=True)
        killed.append(pid)
    return killed


def kill_old_cn_client() -> list[str]:
    killed: list[str] = []
    for name in ("Trove.exe", "CrashHandler.exe"):
        if subprocess.run(["taskkill", "/F", "/IM", name], capture_output=True).returncode == 0:
            killed.append(name)
    return killed


def read_log() -> str:
    try:
        return open(LOG_FILE, "r", encoding="utf-8", errors="replace").read()
    except Exception:
        return ""


def main() -> int:
    drop_motion = "--drop-motion" in sys.argv
    check_only = "--check-only" in sys.argv
    for arg in sys.argv[1:]:
        if not arg.startswith("-") and set_current_world(arg.lower()):
            print(f"[配置] 默认目标世界已切换为: [{arg.lower()}]")

    w_key, w_name, w_port = get_world_info()
    apply_cn_env(w_port)

    print("=" * 70)
    print("      宝藏世界 (Trove CN 1.0.1044) 独立私服一键启动器")
    print("=" * 70)
    print(f"      • 目标世界: 【{w_name}】 ({w_key}, :{w_port})")
    print(f"      • 客户端  : {CLIENT_EXE}")
    print(f"      • 服务端  : {SERVER_SCRIPT}")
    print(f"      • 协议模式: TROVE_COMP40_FORMAT={os.environ['TROVE_COMP40_FORMAT']} | 无 XIGNCODE3")
    print("=" * 70)

    if check_only:
        assert os.path.isfile(CLIENT_EXE), f"Missing CN client: {CLIENT_EXE}"
        assert not os.path.exists(os.path.join(CLIENT_DIR, "XIGNCODE")), "Unexpected XIGNCODE directory in Client1044!"
        assert os.path.isfile(SERVER_SCRIPT), f"Missing server script: {SERVER_SCRIPT}"
        assert os.path.isfile(CONFIG_FILE), f"Missing config: {CONFIG_FILE}"
        print("[CHECK-ONLY] 国服 1.0.1044 独立目录、客户端与服务端环境自检通过。")
        return 0

    if not os.path.isfile(CLIENT_EXE):
        print(f"      ✗ 未找到国服客户端: {CLIENT_EXE}")
        input("\n按回车键退出...")
        return 1
    if not os.path.isfile(SERVER_SCRIPT):
        print(f"      ✗ 未找到服务端脚本: {SERVER_SCRIPT}")
        input("\n按回车键退出...")
        return 1

    print("[0/4] 清理旧客户端与旧服务端进程...")
    old_cli = kill_old_cn_client()
    old_srv = cleanup_old_servers()
    if old_cli:
        print("      • 已结束旧客户端:", ", ".join(old_cli))
    if old_srv:
        print("      • 已结束旧服务端 PID:", ", ".join(old_srv))
    time.sleep(0.5)

    print("[1/4] 启动国服 1.0.1044 独立服务端...")
    if os.path.exists(LOG_FILE):
        try:
            prev = LOG_FILE + ".prev"
            if os.path.exists(prev):
                os.remove(prev)
            os.replace(LOG_FILE, prev)
        except Exception:
            pass

    srv_cmd = [PYTHON_EXE, SERVER_SCRIPT]
    if drop_motion:
        srv_cmd.append("--drop-motion")
    subprocess.Popen(
        srv_cmd, creationflags=subprocess.CREATE_NEW_CONSOLE,
        cwd=BASE_DIR, env=os.environ.copy(),
    )
    ready = wait_ports([6560, w_port], timeout=25.0)
    print(f"      ✓ 服务端已上线 (80 / 6560 / {w_port})" if ready else "      ⚠ 服务端仍在启动预热中，继续后续步骤")

    print("[2/4] 同步国服客户端配置（无反作弊补丁 / 无模拟点击）...")
    ensure_cn_client_cfg(w_port)

    print("[3/4] 启动国服 1.0.1044 客户端 (Trove.exe)...")
    try:
        proc = subprocess.Popen([CLIENT_EXE], cwd=CLIENT_DIR)
        print(f"      ✓ 客户端已启动 (PID: {proc.pid})")
    except Exception as e:
        print(f"      ✗ 启动客户端失败: {e}")
        input("\n按回车键退出...")
        return 1

    print("\n[4/4] 监控进场里程碑（最多等待 60 秒）...")
    milestones = [
        ("登录服 :6560 连接", ["LS_", "识别为登录服", "0x0add4d4e", "LS_LoginFinished"]),
        ("世界服连接与进场握手", ["客户端连接世界服端口", "[C3-SYNTH Gate]", "[Gate] 客户端进场握手"]),
        ("WorldConfig / 实体下发", ["[C3-SYNTH] 已下发 WorldConfig", "世界实体初始配置已下发"]),
        ("辅助体素流与地形下发", ["识别为辅助体素流", "程序化出生点周边初始", "客户端区块确认"]),
        ("角色真正进入 3D 世界", ["★★★ 客户端已真正进入世界", "[Move] 坐标="]),
        ("玩家位移或交互响应", ["检测到水平移动", "BeginInteraction", "[Combat]", "SetClass"]),
    ]

    def _has_any(pats, s):
        return any(p in s for p in pats)

    seen = set()
    t0 = time.time()
    while time.time() - t0 < 60.0:
        if proc.poll() is not None and not seen:
            print(f"      ✗ 客户端提前退出 (exit={proc.returncode})")
            break
        txt = read_log()
        for label, pats in milestones:
            if label not in seen and _has_any(pats, txt):
                seen.add(label)
                print(f"        + {label}")
        if "★★★ 客户端已真正进入世界" in txt and ("检测到水平移动" in txt or "客户端区块确认" in txt):
            time.sleep(2.0)
            break
        time.sleep(1.0)

    print("\n" + "=" * 70)
    txt = read_log()
    for label, pats in milestones:
        print(f"  [{'✓' if _has_any(pats, txt) else ' '}] {label}")
    print("=" * 70)
    print(f"服务端在独立窗口继续运行，日志: {LOG_FILE}")
    try:
        input("\n按回车键关闭本监控窗口（不影响游戏与服务端运行）...")
    except (EOFError, KeyboardInterrupt):
        pass
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (EOFError, KeyboardInterrupt):
        sys.exit(0)
