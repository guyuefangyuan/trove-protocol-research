**English** | [简体中文](README.zh-CN.md)

# Trove Protocol Research — CN 1.0.1044 & Intl 1.0.461

> Reverse-engineering documentation, wire-format specifications, and a dual-protocol Python research server for **Trove** (宝藏世界) **Chinese Edition `1.0.1044`** and **International Edition `1.0.461`**.

This repository documents Trove's proprietary binary protocol suite—HTTP Auth, LoginServer (TWN/RC4/AES), GameServer Primary/Aux connection demultiplexing on a single port, `kiwid v23` / `kiwic` voxel chunk encoding, Entity Components, and Framed/Legacy GameRPC—alongside a runnable dual-protocol Python research server, lightweight structural templates (~15 MB), and an evidence-gated Go RPC Schema prototype derived from 61 IDA forensic audits.

---

## CN 1.0.1044 vs Intl 1.0.461 Protocol Comparison

| Area | CN `1.0.1044` (`TROVE_COMP40_FORMAT=1044`) | Intl `1.0.461` (`TROVE_COMP40_FORMAT=461`) |
|---|---|---|
| **Client Build** | 32-bit client (no XIGNCODE), connects with zero binary patching | 64-bit client (`Trove_x64`), multi-biome world streams |
| **HTTP Auth** | `:80` (`POST /auth/v1_2`, etc.), local ticket issuance | `:80` Glyph Auth Ticket emulation |
| **LoginServer (LS)** | `:6560` / `:6562` / `:20253`, strict Frame5 / WorldAuth handshake (`ls_exact_frames.json`) | `:6560` / `:6562` channel login & world assignment |
| **GameServer (GS)** | `:37002`–`:37031` single-port demux for Primary (state/RPC) and Aux (voxel stream) | Same, with 17 world ports defined in `world_config.json` |
| **TWN Framing** | Strip trailing padding **before** zlib inflate; all-zero frame = out-of-band keepalive (does not advance CFB state) | Same |
| **Components & Assets** | Strict 1044 whitelist (`cn1044_valid_assets.json`), missing blueprints stripped, `0x02A2CA22` disabled | Full 461 `CID=40` / `CID=202`, `pure_captured_lp_131.json`, `intl461_valid_assets.json` |
| **`ComponentDelta`** | Wire ID `0x0C814638`; field `flag3` must **never** be emitted (causes silent frame drop) | Same |
| **Mounts & Abilities** | `CID=160` mount abilities mapped via each blueprint's `CID=130` slot (`24`/`29`/`35`) into `CID=66`; `CID=738` stripped to `0x1e`; strictly positive even ZigZag UIDs | Identical rules audited across 505 CN + 1,209 Intl mounts |
| **Voxel Terrain** | `kiwid v23` + `kiwic` chunk encoding with procedural terrain synthesis (`TROVE_PROC_TERRAIN=1`) | Same + hybrid captured worlds |

---

## Repository Layout

```text
trove-protocol-research/
├── README.md                        # Primary English overview (this file)
├── README.zh-CN.md                  # Simplified Chinese README
├── LICENSE                          # MIT License (research code & docs)
├── .gitignore                       # Blocks proprietary client binaries, captures, caches, saves
├── deploy/                          # Linux systemd service templates (CN 1044 & Intl 461)
│   ├── trove-cn1044.service.example
│   └── trove-intl461.service.example
├── docs/                            # Technical archives & protocol deep dives (see docs/README.md)
│   ├── README.md                    # Bilingual documentation index
│   ├── PROTOCOL_OVERVIEW.en.md      # English protocol & architecture handbook
│   ├── 03_LATEST_BREAKTHROUGHS_202612.en.md  # Dragon mounts, 3-star dungeons & 16-biome fixes (EN)
│   ├── 01_双端协议与服务端架构交接_CN1044_INTL461.md
│   ├── 02_国服1044攻关全记录_CN_1044_PROGRESS.md
│   ├── 03_最新突破_龙坐骑与三星副本与地图生态_202612.md
│   ├── 04_协议重建与客户端卡点_合并技术档案.md
│   ├── 05_历史抓包全量分析与本地服务端实现指南.md
│   ├── 06_抓包重建协议笔记.md
│   ├── cn1044-ls-deepdive/          # CN 1.0.1044 LoginServer static RE notes (8 files, ZH)
│   ├── reverse-notes/               # Reverse-engineering reports, roadmap & pack guide (5 files, ZH)
│   └── protocol-fixes/              # 61 fine-grained RPC schema & gate audit notes (EN)
├── rpc-server-go/                   # Go 1.22 evidence-gated RPC prototype & twnprobe (EN + ZH READMEs)
└── server/                          # Dual-protocol Python server, tools & runtime data templates
    ├── trove_server_v26.py          # Entry point: multi-threaded HTTP + LS + GS (Primary/Aux)
    ├── primary_synth.py             # World state synthesis, GameRPC handlers & combat loop
    ├── world_state.py               # Entity state machine, 18 classes, loot, mounts & 3★ dungeons
    ├── world_terrain.py             # 16-biome procedural terrain, kiwid v23 chunks & split-part loader
    ├── world_designs.py             # Landmarks, dungeon assembly & voxel decorators
    ├── primary_codec.py             # Entity / Component / ULEB128 / ZigZag codec
    ├── rpc_codec.py                 # Framed / Legacy GameRPC encoder & parser
    ├── twn_codec.py / twn_stream.py # TWN frame splitting, zlib & stream cipher state
    ├── world_replay.py              # Capture filtering & motion broadcast stripping
    ├── start_cn1044_game.py         # CN 1.0.1044 local launcher & environment helper
    ├── world_config.json            # 17 world presets (ports, biomes, descriptions)
    ├── ls_exact_frames.json         # Captured LoginServer handshake templates
    ├── tools/                       # Structure extractors, landmark mergers & map renderers
    └── data/                        # ~15 MB whitelists, catalogs, templates & world_structures.json.gz.part00..part14
```

---

## Key Implemented Systems

- **Dual-Protocol Runtime Switching**: Toggle CN `1.0.1044` vs Intl `1.0.461` component layouts and blueprint asset validation via `TROVE_COMP40_FORMAT=1044|461`.
- **Standalone Startup Without Raw Captures or `.tfa` Files**: With `TROVE_PRIMARY_SYNTH=1` and `TROVE_PROC_TERRAIN=1`, the server synthesizes entities and infinite 16-biome voxel worlds directly from `server/data/`. `world_terrain.py` automatically reassembles the 15 split chunks (`world_structures.json.gz.part00`..`part14`) in memory at startup—no manual merge required.
- **Full Classes, Costumes & Dragon Mount Fixes**: 18 playable classes, flasks/emblems/wings gliding, accurate `CID=130` -> `CID=66` slot routing (`24`/`29`/`35`) for multi-headed dragon cannons, `CID=738` (`SCID=369`) stripping to `0x1e`, and strictly positive even ZigZag UIDs (`_alloc_even_uid`).
- **1-Star vs 3-Star Dungeon Progression**: 53 captured dungeons + 2 recipe dungeons + 172 biome landmarks (`e_*.blueprint`); 3-star dungeons spawn 2 wing mini-bosses (`dngminiboss`) granting `30%`/`60%` boss seal damage reduction, wing mini-boss chests without premature POI completion, and `3/3` perfect-clear boss chests (5x `rarity_boost=1` gear, 3x Chaos Chest, 3x Forging Eye) with timed resets.
- **Voxel Building & Economy**: Cornerstone claiming, persistent Club World mining/building, ore nodes, and store catalog/purchase flows.
- **Evidence-Gated Go RPC Prototype**: `rpc-server-go/` implements 70 strict evidence-gated routes backed by [`docs/protocol-fixes/`](docs/protocol-fixes/) alongside a `twnprobe` calibration tool ([`rpc-server-go/README.md`](rpc-server-go/README.md)).

---

## Quickstart

### Prerequisites
- **Python 3.10+** (pure Python stdlib runs `server/` with zero third-party packages required)
- *(Optional)* **Go 1.22+** (to build and test `rpc-server-go/`)

### Run the Dual-Protocol Python Server (Synthesized Offline Mode)

#### CN `1.0.1044` Mode
**PowerShell (Windows):**
```powershell
cd server
$env:PYTHONUTF8 = "1"
$env:TROVE_COMP40_FORMAT = "1044"
$env:TROVE_PRIMARY_SYNTH = "1"
$env:TROVE_PROC_TERRAIN = "1"
python trove_server_v26.py
```

**Bash (Linux):**
```bash
cd server
PYTHONUTF8=1 TROVE_COMP40_FORMAT=1044 TROVE_PRIMARY_SYNTH=1 TROVE_PROC_TERRAIN=1 python3 trove_server_v26.py
```

#### Intl `1.0.461` Mode
```bash
cd server
PYTHONUTF8=1 TROVE_COMP40_FORMAT=461 TROVE_PRIMARY_SYNTH=1 TROVE_PROC_TERRAIN=1 python3 trove_server_v26.py
```

> Note: If testing locally with a compatible client (binding port `:80` on Windows may require elevated privileges), users must provide their own legally obtained client binaries and point `TROVE_CN1044_DIR` / `TROVE_CLIENT461_DIR` to the client folder (or place `Client1044/` beside `server/`). See `deploy/` for systemd templates.

### Run Go Evidence-Gated Prototype Tests
```bash
cd rpc-server-go
go test ./...
```

---

## Further Reading (English Entry Points)
- [Documentation Index (EN / 中文)](docs/README.md)
- [English Protocol & Dual-Server Architecture Overview](docs/PROTOCOL_OVERVIEW.en.md)
- [Latest Research Breakthroughs: Dragon Mounts, 3★ Dungeons & 16 Biomes (2026-12)](docs/03_LATEST_BREAKTHROUGHS_202612.en.md)
- [Go Evidence-Gated RPC Server (`rpc-server-go`)](rpc-server-go/README.md)

---

## Disclaimer & Legal Notice

1. This repository is published strictly for **network protocol research, interoperability analysis, and game preservation study**.
2. It contains **zero** copyrighted Trove executables (`.exe` / `.dll`), proprietary client asset archives (`.tfa` / `.tfi`), audio/video files, raw network packet captures (`.raw` / `.pcapng`), private credentials, or user save data.
3. Users running interoperability tests must supply their own legally obtained client software and comply with all applicable laws and license agreements.
