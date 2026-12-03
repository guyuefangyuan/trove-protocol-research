[English](README.md) | **简体中文**

# Trove Protocol Research — CN 1.0.1044 & Intl 1.0.461

> 宝藏世界（Trove）**国服 `1.0.1044`** 与 **国际服 `1.0.461`** 网络协议逆向分析、架构文档与双端兼容 Python 服务端研究归档。

本项目系统性整理了 Trove 专有二进制协议（HTTP Auth + LoginServer TWN/RC4/AES + GameServer Primary/Aux 双连接分流 + `kiwid v23` 体素分块编码 + Entity Component & Framed/Legacy GameRPC），并提供可直接运行验证的双端服务端原型、轻量世界结构数据模板，以及面向 61 篇 IDA 取证审计的 Go 语言 Evidence-Gated RPC Schema 原型。

---

## CN 1.0.1044 vs Intl 1.0.461 协议核心差异

| 维度 | 国服 CN `1.0.1044` (`TROVE_COMP40_FORMAT=1044`) | 国际服 Intl `1.0.461` (`TROVE_COMP40_FORMAT=461`) |
|---|---|---|
| **运行形态** | 32 位客户端（无 XIGNCODE），零二进制补丁直连 | 64 位客户端（`Trove_x64`），支持多生态世界流 |
| **HTTP 登录认证** | `:80` (`POST /auth/v1_2` 等)，本地签发 Ticket | `:80` Glyph Auth Ticket 模拟 |
| **LoginServer (LS)** | `:6560` / `:6562` / `:20253`，严格 Frame5/WorldAuth 握手机制（`ls_exact_frames.json`） | `:6560` / `:6562` 标准频道登录与世界分配 |
| **GameServer (GS)** | `:37002`–`:37031` 单端口分流 Primary（状态/RPC）与 Aux（体素流） | 同左，17 个世界预设端口（`world_config.json`） |
| **TWN / 帧加密** | 先去 padding 再 zlib 解压；全零帧为带外 Keepalive（不推进流密码状态） | 同左 |
| **Component 差异** | `CID=40` 与资产白名单采用 1044 原生校验（`cn1044_valid_assets.json`）；移除缺失蓝图/配件；禁用 `0x02A2CA22` | 支持 `461` 完整 `CID=40`/`CID=202`、`pure_captured_lp_131.json` 及 `intl461_valid_assets.json` |
| **`ComponentDelta`** | Wire ID `0x0C814638`，严禁写入冗余字段 `flag3` | 同左 |
| **坐骑与技能槽位** | `CID=160` 技能按各自 `CID=130` 声明映射至 `CID=66` 槽位 `24`/`29`/`35`；`CID=738` 截断为 `0x1e`；全正偶数 zigzag UID | 同左（跨 505 CN + 1,209 Intl 坐骑蓝图一致） |
| **体素地形协议** | `kiwid v23` + `kiwic` Chunk 编码，支持纯程序化合成（`TROVE_PROC_TERRAIN=1`） | 同左，额外兼容实测混成世界 |

---

## 仓库目录结构

```text
trove-protocol-research/
├── README.md                        # 英文主说明页
├── README.zh-CN.md                  # 本文件：简体中文总览、双端对比与快速启动
├── LICENSE                          # MIT 开源许可（研究代码与文档）
├── .gitignore                       # 严格屏蔽客户端专有文件、抓包、缓存与存档
├── deploy/                          # Linux systemd 双端部署模板
│   ├── trove-cn1044.service.example
│   └── trove-intl461.service.example
├── docs/                            # 全部逆向与协议研究文档（见 docs/README.md）
│   ├── README.md                    # 中英双语文档索引
│   ├── PROTOCOL_OVERVIEW.en.md      # 英文协议与双端架构技术总览
│   ├── 01_双端协议与服务端架构交接_CN1044_INTL461.md
│   ├── 02_国服1044攻关全记录_CN_1044_PROGRESS.md
│   ├── 03_LATEST_BREAKTHROUGHS_202612.en.md
│   ├── 03_最新突破_龙坐骑与三星副本与地图生态_202612.md
│   ├── 04_协议重建与客户端卡点_合并技术档案.md
│   ├── 05_历史抓包全量分析与本地服务端实现指南.md
│   ├── 06_抓包重建协议笔记.md
│   ├── cn1044-ls-deepdive/          # 国服 LoginServer 多轮静态逆向记录
│   ├── reverse-notes/               # 逆向总报告、框架笔记与复刻路线图
│   └── protocol-fixes/              # 61 篇 RPC Schema 审计记录
├── rpc-server-go/                   # Go 1.22 Evidence-Gated RPC Schema 原型与 TWN 探针（含中英文档）
└── server/                          # 双端 Python 服务端源码、工具与轻量世界模板
    ├── trove_server_v26.py          # 主入口：HTTP + LS + GS(Primary/Aux) 多线程服务端
    ├── primary_synth.py             # 主通道世界状态合成、GameRPC 响应与战斗/技能处理
    ├── world_state.py               # 实体状态机、18 职业、装备掉落、坐骑与 3★ 副本结算
    ├── world_terrain.py             # 16 生态无棋盘格地形、`kiwid v23` 编码与分片档案自动拼装
    ├── world_designs.py             # 地标建筑、抓包副本拼装与体素修饰工具
    ├── primary_codec.py             # Component / ULEB128 / ZigZag 底层编解码
    ├── rpc_codec.py                 # Framed / Legacy GameRPC 参数解析与构造
    ├── twn_codec.py / twn_stream.py # TWN 帧分包、zlib 与流密码状态机
    ├── world_replay.py              # 录包过滤与运动消息剥离
    ├── start_cn1044_game.py         # 国服 1.0.1044 本地启动脚本与环境注入
    ├── world_config.json            # 17 个预设世界名称、端口与生态配置
    ├── ls_exact_frames.json         # LS 握手精准帧模板
    ├── tools/                       # 结构提取、地标合并、地形补丁与地图可视化工具
    └── data/                        # ~15 MB 合法蓝图白名单、目录、Templates 与 world_structures.json.gz.part00..part14
```

---

## 核心已实现系统

- **双协议热切换**：通过环境变量 `TROVE_COMP40_FORMAT=1044` 或 `461` 切换国服/国际服组件编解码与资源白名单校验。
- **零原包抓包即可启动**：开启 `TROVE_PRIMARY_SYNTH=1` 与 `TROVE_PROC_TERRAIN=1` 后，基于 `server/data/` 内的结构化模板及自动拼装的 15 片 `world_structures.json.gz.part00..part14`（由 `world_terrain.py::_world_structures_part_paths()` 在运行时自动拼接）生成无限体素世界与 55 组抓包副本，不依赖 `.raw` 抓包或 `.tfa` 客户端包。
- **完整角色与坐骑系统**：18 职业外观/技能配置、时装/徽章/药瓶、龙坐骑与翅膀滑翔状态同步、双头龙多炮槽位 (`24`/`29`/`35`) 精准映射与全正偶数 ZigZag UID 分配。
- **1★ 与 3★ 副本闭环**：53 组抓包地牢 + 2 组配方地牢与 16 大生态 172 座地标；3★ 副本强制生成 2 名翼殿副 Boss 并赋予主 Boss `30%`/`60%` 封印减伤；3/3 完美清剿产出 `rarity_boost=1` 高稀有度装备、混沌宝箱与锻造之眼，支持定时重置刷新。
- **地图与基石/公会建造**：支持 Cornerstone 基石认领、公会领地体素挖掘/放置持久化、采集矿石与商店购买流。
- **Go 证据门禁原型**：`rpc-server-go/` 基于 `docs/protocol-fixes/` 的 61 篇审计文档实现 70 条门禁路由与 `twnprobe` socket 诊断工具（详见 [rpc-server-go/README.zh-CN.md](rpc-server-go/README.zh-CN.md) / [rpc-server-go/README.md](rpc-server-go/README.md)）。

---

## 快速开始

### 环境要求
- **Python 3.10+**（纯标准库即可运行核心服务端 `server/`，无需第三方复杂依赖）
- （可选）**Go 1.22+**（用于运行与测试 `rpc-server-go/`）

### 启动 Python 双端服务端（无客户端离线合成模式）

#### 国服 1.0.1044 模式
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

#### 国际服 1.0.461 模式
```bash
cd server
PYTHONUTF8=1 TROVE_COMP40_FORMAT=461 TROVE_PRIMARY_SYNTH=1 TROVE_PROC_TERRAIN=1 python3 trove_server_v26.py
```

> 注：若在本地配合真实客户端测试（Windows 下端口 `:80` 可能需要管理员权限），需由用户自行提供合法取得的对应版本客户端，并将路径通过 `TROVE_CN1044_DIR` / `TROVE_CLIENT461_DIR` 环境变量传入或放置于同级 `Client1044/` 目录；服务端本身默认以合成模板运行。更多部署模板见 `deploy/`。

### 运行 Go 协议原型测试
```bash
cd rpc-server-go
go test ./...
```

---

## 免责与合规声明 (Disclaimer)

1. 本仓库仅用于**网络协议逆向研究、互操作性学术分析与停服老版本游戏保存技术学习**。
2. 仓库内**不包含**任何受版权保护的 Trove / 宝藏世界官方客户端二进制可执行文件（`.exe` / `.dll`）、引擎包（`.tfa` / `.tfi`）、音视频素材、原始网络抓包文件（`.raw` / `.pcapng`）、用户隐私凭据或玩家真实存档。
3. 如需在本地运行联调测试，使用者须确保自身仅使用合法获得的客户端副本，并严格遵守当地法律法规与相关软件许可条款。作者不对任何未经授权的商业分发或违规使用承担责任。
