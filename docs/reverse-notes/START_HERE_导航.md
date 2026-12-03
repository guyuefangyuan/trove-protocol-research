# 《宝藏世界 / Trove》完全逆向 — 快速导航

> 目标：获取全部源码/资源，便于本地架设服务器游玩
> 状态：**资源已全量解包 ✅** ｜ **可修改回写 ✅** ｜ **真实客户端已连上本地服务器 ✅**

---

## 🚀 想马上玩本地服务器？

```powershell
pwsh -File "<WORKSPACE>\trove_本地游玩.ps1"
```

脚本会自动：检查/启动服务端 → 验证反作弊剥离 → 注入重定向配置 → 启动游戏 → 实时显示日志。

### ⚠️ 登录时最关键的一点

**你的系统输入法是中文（微软拼音），会抢走键盘输入。** 请：

1. 按一下 **`Shift`** 键切到英文输入
2. 鼠标点『用户名』框 → 输入任意用户名
3. 鼠标点『密码』框 → 输入任意密码
4. 点『登录』

> 最省事的办法：**什么都不输入，直接点『登录』按钮**（用户名框已有默认值）。

**还原一切**：
```powershell
pwsh -File "<WORKSPACE>\trove_一键启动.ps1" -Restore
```

---

## 📚 文档地图

| 文档 | 内容 |
|---|---|
| **`README_逆向总报告.md`** | ★ **总报告**（先看这个）|
| `_netdump/M3_LOCAL_SERVER_BREAKTHROUGH.md` | ★ 真实客户端接入的完整证据链 |
| **`_netdump/R2_PROTOCOL_DEPTH.md`** | ★ **auth 协议深度还原 + UI 输入边界**（第2轮）|
| **`_netdump/R3_CREDS_AND_AUTH.md`** | ★★ **凭据配置注入 + 完整 auth 请求实测**（第3轮）|
| **`_netdump/R4_NET_ARCH.md`** | ★★ **网络层架构：ConnectEx/IOCP + 宽谱监听实测**（第4轮）|
| **`_netdump/R5_FINAL_SUMMARY.md`** | ★★★ **第5轮总结：443游戏协议帧打通** |
| **`_netdump/R5_AUTH_CHAIN_COMPLETE.md`** | ★★★ auth 协议完整链路（Ghidra 反编译）|
| `_netdump/R5_GAME_PROTOCOL_FRAMES.md` | 游戏协议帧抓包分析 |
| `_netdump/R5_AUTH_PROTOCOL_REVERSED.md` | auth 协议逆向详解 |
| `_netdump/R5_CORRECTION_AND_GHIDRA.md` | 更正说明 + Ghidra 能力 |
| `trove_tools/TFI_FORMAT.md` | `.tfa`/`.tfi` 格式规范（字节级验证）|
| `trove_tools/TROVE_EXE_ANALYSIS.md` | EXE 静态分析（PE/保护/导入/导出）|
| `_netdump/BINFAB_FORMAT.md` | `.binfab` 配置格式（含 24 个分解表产出清单）|
| `_netdump/GAMEPLAY_API.md` | 119 个核心 gameplay 类 API |
| `_netdump/NET_LAYER.md` | 网络层完整分析（41 KB）|
| `_netdump/LOGIN_PROTOCOL.md` | 登录协议 |
| `_netdump/M2_MSG_DISPATCH.md` | 消息分发表 |
| `_netdump/CONFIG_MOD_CLOSURE.md` | 配置修改闭环实测 |
| `_netdump/UI_ASSET_MAP.md` | UI 类 → SWF 映射 |
| `_netdump/ENGINE_ARCHITECTURE.md` | 引擎架构 |
| `_netdump/HASH_ALGORITHM.md` | 名字哈希算法 |
| `_netdump/REPACK_GUIDE.md` | 重打包指南 |

---

## 🛠 核心工具

### 资源层
| 工具 | 用途 |
|---|---|
| `trove_tools/trove_extract.py` | ★ 全量解包 `.tfa`/`.tfi` → 真实资产 |
| `trove_repack_full.py` | ★ 重打包（任意尺寸替换）|
| `trove_asset_index.py` | 建立资产索引（140,415 条真实文件名）|
| `trove_reindex.py` | 索引重建 |
| `trove_binfab2.py` | `.binfab` 解析器 |

### 服务端 / 协议层
| 工具 | 用途 |
|---|---|
| `trove_server_v5.py` | ★★★ **本地完整服务端**（80/443/20253，4阶握手闭环）|
| `test_client_sim.py` | ★★★ **端到端自动化仿真测试**（Auth+TLS游戏服验证）|
| `trove_server_v4.py` | 本地服务端 v4 归档 |
| `trove_noxign.py` | XIGNCODE3 剥离（check/apply/restore/verify）|
| `trove_hash.py` | 名字哈希精确实现 |
| `trove_autologin.ps1` | 自动填表登录 |
| `trove_e2e.ps1` | 端到端验证 |

### 一键脚本
| 脚本 | 用途 |
|---|---|
| `trove_本地游玩.ps1` | ★★ **推荐** 启动+输入法助手+实时日志 |
| `trove_creds.py` | ★ 凭据配置注入（预填用户名）|
| `trove_netmap.py` | ★ 网络层地图（sockets / cfg / verify）|
| `trove_honeypot.py` | ★ 宽谱监听器（16 端口连通性诊断）|
| `trove_一键启动.ps1` | 一键启动/还原（-Restore 还原）|
| `一键启动.bat` / `一键启动本地服务器.bat` | 批处理入口 |
| `还原系统代理.ps1` | 还原系统代理 |

---

## 📦 已解包资源（`extracted/`）

| 类型 | 数量 | 大小 |
|---|---|---|
| RIFF/WAVE 音频 | 3,082 | 51.3 MB |
| PNG 贴图 | 1,762 | 71.9 MB |
| DDS 贴图 | 915 | 174.5 MB |
| SWF 界面 | 50 | 20.1 MB |
| `.blueprint` 蓝图 | 50 | 103 KB |
| `.binfab` 预制体 | 22 | 18 KB |
| TTF 字体 | 19 | 4.2 MB |
| Wwise `.bnk` 音库 | 9 | 1.6 MB |
| **合计** | **5,910** | **314.1 MB** |

**资产索引**：`_asset_index.json`（25 MB，140,415 条，含真实文件名）

---

## ✅ 已达成能力

1. **全量解包** — 3310/3310 个 `.tfa` 零失败解压
2. **任意修改回写** — 贴图 / UI / 配置三类资产均已游戏内验证
3. **引擎理解** — 反射系统、1,196 个虚表、1,196 个类契约、63 个消息 ID
4. **反作弊剥离** — XIGNCODE3 已禁用，游戏正常启动
5. **★ 真实客户端接入本地服务器** — 客户端真实发出 `POST /auth/v1_2` 并接受本地响应

---

## 🔬 三个关键发现

1. **`.tfa` 就是 zlib** —— 零加密、零容器包装。
2. **auth 走 80 端口明文 HTTP** —— 不是 443 TLS。只监听 443 会永远看不到请求。
3. **零权限重定向** —— 利用游戏自带 `%APPDATA%\Trove\Trove.cfg` 的
   `[AuthServer]`/`[GameServer]` 段，免管理员、免改 hosts、免改二进制。

---

## 📁 目录说明

| 目录 | 内容 |
|---|---|
| `Trove/` | 游戏本体归档副本 |
| `extracted/` | 解包出的真实资产 |
| `_netdump/` | 网络协议与引擎分析产物（**文档主要在此**）|
| `trove_tools/` | 资源格式工具与文档 |
| `_serverlog/` | 服务端运行日志（`v4_*` 为本轮）|
| `_round1_debug/` | 本轮调试脚本归档 |
| `_<xxx>/` | 各轮反编译/分析中间产物 |
