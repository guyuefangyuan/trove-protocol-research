# Documentation Index / 研究文档索引

**Languages / 语言说明**:
- English summaries & technical overviews are provided for core architecture, recent breakthroughs, the Go RPC prototype, and the 61 protocol-audit specs (`docs/protocol-fixes/`).
- Historical engineering logs and early reverse-engineering diaries (`01`, `02`, `04`–`06`, `cn1044-ls-deepdive/`, `reverse-notes/`) are preserved in their original Simplified Chinese with high-signal English synthesis in [`PROTOCOL_OVERVIEW.en.md`](PROTOCOL_OVERVIEW.en.md).

---

## English Technical Guides (英文技术指南)

1. [**`PROTOCOL_OVERVIEW.en.md`**](PROTOCOL_OVERVIEW.en.md) — **Start here (EN)**. Concise architectural handbook covering HTTP Auth + LoginServer + GameServer Primary/Aux port demultiplexing, TWN/AES framing invariants, CN `1.0.1044` vs Intl `1.0.461` Component/RPC differences, and the 12 Hard Rules.
2. [**`03_LATEST_BREAKTHROUGHS_202612.en.md`**](03_LATEST_BREAKTHROUGHS_202612.en.md) — December 2026 breakthroughs: dragon mount `CID=130`/`CID=66`/`CID=738` & even ZigZag UID crash fixes, 1★ vs 3★ wing mini-boss seal DR & `3/3` perfect-clear rewards, and 16-biome checkerboard removal.
3. [**`protocol-fixes/`**](protocol-fixes/) — 61 fine-grained RPC Schema & IDA forensic gate audits (primarily in English) backing [`rpc-server-go/`](../rpc-server-go/).
4. [**`../rpc-server-go/README.md`**](../rpc-server-go/README.md) — Evidence-Gated Go RPC server architecture, wire proofs, fuzz testing, and [`SCHEMA.md`](../rpc-server-go/docs/SCHEMA.md).

---

## 中文核心架构与进度档案（按阅读顺序建议）

1. [01_双端协议与服务端架构交接_CN1044_INTL461.md](01_双端协议与服务端架构交接_CN1044_INTL461.md)（[English Overview](PROTOCOL_OVERVIEW.en.md)）  
   **优先必读**。涵盖国服 `1.0.1044` 与国际服 `1.0.461` 拓扑架构、端口分工、Component CID 映射表、TWN/AES 加密规则、以及 12 条避坑硬规则。
2. [02_国服1044攻关全记录_CN_1044_PROGRESS.md](02_国服1044攻关全记录_CN_1044_PROGRESS.md)  
   国服 `1.0.1044` 从 HTTP Auth、LoginServer、Frame5/WorldAuth、进世界卡点、`CID=202` 到全职业换装的完整排错历程。
3. [03_最新突破_龙坐骑与三星副本与地图生态_202612.md](03_最新突破_龙坐骑与三星副本与地图生态_202612.md)（[English](03_LATEST_BREAKTHROUGHS_202612.en.md)）  
   **2026-12 最新补充**。记录龙坐骑 `CID=130`/`CID=66`/`CID=738` 与正偶数 ZigZag UID 修复、1★ vs 3★ 双翼副 Boss 封印减伤与 3/3 完美宝箱机制、以及全量抓包副本/16 生态无棋盘格地形渲染。
4. [04_协议重建与客户端卡点_合并技术档案.md](04_协议重建与客户端卡点_合并技术档案.md)  
   早期至中期的协议字段、序列化编码、客户端卡点排查与状态机汇总。
5. [05_历史抓包全量分析与本地服务端实现指南.md](05_历史抓包全量分析与本地服务端实现指南.md)  
   抓包解包分析方法与局部状态合成原理指南。
6. [06_抓包重建协议笔记.md](06_抓包重建协议笔记.md)  
   基于真实流量统计提炼的协议线格式与字段规律笔记。

---

## Deep-Dive Archives / 专题深挖目录

| Directory | Contents | Language |
|---|---|---|
| [`cn1044-ls-deepdive/`](cn1044-ls-deepdive/) | CN `1.0.1044` LoginServer static RE, Frame5 triggers, timeouts & send ordering (8 notes) | 中文 |
| [`reverse-notes/`](reverse-notes/) | Asset unpacking, world protocol framework, [CN 1044 Pack Guide](reverse-notes/CN1044_PACK_README.md) & [Remake Roadmap](reverse-notes/复刻路线图.md) (5 notes) | 中文 |
| [`protocol-fixes/`](protocol-fixes/) | 61 IDA-verified RPC Schema & gate audit records feeding [`rpc-server-go/`](../rpc-server-go/) | English |
