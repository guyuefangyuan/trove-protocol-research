# troveserver — evidence-gated RPC server

一个用 Go 重写的 Trove RPC 服务端，规则**全部来自** `../protocol-fixes/` 里的 61 篇协议审计记录
（1.0.1110 客户端 IDA 取证，2026-09-15 ~ 09-17）。

它的目标不是"把功能做全"，而是把这些记录里**已经被证实的东西**写成可执行代码，
并且让**没被证实的东西不可能被悄悄实现**。

```
70 条路由 = 14 条真实实现 + 10 条 schema 通过后拒绝 + 9 条单向消费
          + 32 条无 schema 只校验上下文 + 5 条服务端通知（拒收上报）
```

## 设计：四类门禁

每条路由在 `schema/registry.go` 里只允许落在五种行为之一。没有第六种。

| Gate | 含义 | 记录依据 |
|---|---|---|
| `implemented` | schema 通过 → 执行**已证实**的服务端事务 | 有完整请求 + 状态机 + 回包证据 |
| `reject` | schema 通过 → 回 `OnError(1)`（`00 02`） | 请求形状已证实，但费用/权限/回包未证实 |
| `one-way` | schema 通过 → 静默消费，不回包 | 客户端构造器证明是空体或 fire-and-forget |
| `context-only` | **不解析任何字段**，只校验上下文后拒绝 | 连字段布局都没证实 |
| `server-to-client` | 客户端发来同名请求 → 直接拒收上报 | 这是服务端通知，不该由客户端发起 |

`context-only` 这一档是关键：审计记录明确写了
`LEGACY_REJECTION_ARGUMENT_READ_CLEANUP_20260915.md` ——
在没有 schema 的路由上读字段，会把畸形输入变成默认零值，让日志**看起来像是读懂了**。
所以这些路由连解码都不做。

## 目录

```
protocol/     线格式：字段类型、legacy 消息链、framed 信封、TWN 帧
schema/       70 条路由的声明表（61 篇文档的机器可读形态）
store/        权威状态：玩家、库存、商城托管状态机
handlers/     14 条 implemented 路由的具体实现 + 门禁工具
server/       分发引擎 + TWN 会话层（一连接一协程，带超时与上限）
cmd/troveserver/  CLI：stdio / tcp / twn / dump
cmd/twnprobe/     诊断客户端：用真 socket 验证 twn 模式、标定 msgId
docs/         自动生成的 registry.json 与 SCHEMA.md
```

## 快速开始

需要 Go 1.22+。本机 Go 在 `<TOOLS_DIR>\go`。

```bash
cd <WORKSPACE>/trove-rpc-server

export PATH="<TOOLS_DIR>/go/bin:$PATH"
export GOCACHE="<TOOLS_DIR>/gocache"

go test ./...          # 全部通过
go build -o bin/troveserver.exe ./cmd/troveserver
```

### 看注册表

```bash
./bin/troveserver.exe -transport=dump | head -40
```

`docs/SCHEMA.md` 是同一份数据生成的表格，适合直接读。

### 用 stdio 驱动（最方便验证协议行为）

每行一条命令，每行输出一条 JSON：

```bash
printf '%s\n' \
'fields RequestPaymentMethods' \
'fields RequestPurchase s:starter s:classes n:999' \
'fields RequestAdventure n:7' \
'fields giveitem' \
| ./bin/troveserver.exe -transport=stdio 2>/dev/null
```

```json
{"outcome":"implemented","responses":[{"name":"HandlePaymentMethods","body_hex":"08011e"}]}
{"outcome":"implemented","responses":[{"name":"HandlePurchaseUpdate","body_hex":"080320021e"}]}
{"outcome":"rejected","reason":"schema mismatch: want 2, got 1"}
{"outcome":"rejected","reason":"client-originated arbitrary grant; accepting it would bypass authoritative inventory"}
```

命令语法：

```
fields <Method> [n:<int>] [u:<uint32>] [s:<text>] [o:<hex8>]
legacy <Method> [bodyHex]
framed <component> <Method> [argsHex]
```

### 真帧

```bash
# 需要 name<->msgId 表（见下方"已知缺口"）
./bin/troveserver.exe -transport=twn -listen :6560 -msgids msgids.json

# 简单长度前缀 TCP，给外部传输层用
./bin/troveserver.exe -transport=tcp -listen :9000
```

twn 模式的两个安全检查：

- `-msgids` 文件里**一条映射都没有**时直接拒绝启动（`exit 2`）。空表意味着每帧都
  不可路由，静默启动只会让人以为服务端在跑。
- 每条连接默认 `-twn-timeout=2m` 的空闲超时；一个连上却不说话的 peer 不会一直占
  着协程。

### 用真 socket 验证（不需要游戏客户端）

```bash
./bin/twnprobe.exe -addr 127.0.0.1:6560 -ids 1 -body 08011e
# msgId=0x00000003 len=3 body=08011e

./bin/twnprobe.exe -addr 127.0.0.1:6560 -ids 1 -compress   # 走 flag&1 的 zlib 路径
```

`twnprobe` 是标定工具：把若干 msgId 打进一帧，把回来的每条消息按 `msgId/长度/body`
打印出来。服务端日志也会把未映射的 msgId 连同 body 一起记下来，两边对照就能把
`msgids.json` 填起来。

## 线格式（都有字节级证据）

原生的类型标识由 `ECONOMY_FRAMED_NATIVE_TAG_AND_STEAM_COMPLETION_SCHEMA_20260916.md` 定死：
`0x9BD3D0` 先 **ZigZag 编码类型号**，再写值。

| kind | 含义 | 线上 tag | 值编码 |
|---|---|---|---|
| 0 | signed numeric | `00` | ZigZag + ULEB128 |
| 1 | plain uint32 | `02` | ULEB128 |
| 3 | eight raw bytes | `06` | 恰好 8 字节，**不当 id 解释** |
| 4 | UTF-8 string | `08` | 长度 + 原始字节 |

三条被文档原文引用的报文，现在由测试 `TestVerifiedByteExactBodies` 钉住：

```
OnError body              = 00 02                 (type 0, ZigZag(1))
HandlePurchaseUpdate      = 08 03 20 02 1E        (type 4, len 3)
HandlePaymentMethods      = 08 01 1E              (type 4, len 1)
```

注意 `OnError` 是 **numeric(1)** 而不是 `UInt(1)`：`UInt(1)` 会编成 `02 01`，
客户端不认。文档写的是 "`protocol.UInt(1)`, encoded as bytes `00 02`"，
以字节为准。

TWN 帧（`protocol/twn.go`）：`[u32 len][u8 flag][AES-128-CFB]`，
每方向一条连续 CFB 流，`flag&1` 走持久 zlib，明文末字节是 padding 长度、解压前先剥。

帧层有两条**契约**，都是踩过坑之后钉下来的：

- **一帧返回它自己那段压缩字节解出的全部数据**。早期实现用固定 200µs 睡眠去等解压，
  大载荷会被截成任意前缀返回，上层消息链随即静默丢掉尾巴。现在解压泵用
  `blocked` 条件精确判断"没活了"，与帧大小无关。
- **全零密文帧是带外 keepalive**：不推进 cipher 流、不产生明文。若把它当成加密帧推进状态，
  后续帧会永久错位。

另外 `MaxFrameSize = 8 MiB`、`MaxInflateBuffer = 64 MiB`、`MaxMessagesPerFrame = 4096`
三个上限都是防"一个小帧撑爆内存/CPU"的硬边界，超了按协议违规断开。

## 实现了什么

| RPC | 行为 |
|---|---|
| `RequestProductList` | 回 `HandleProductBookResponse`，一个 type-4 产品书字节串（默认空书 `1E`，可用 `-product-book <hex>` 注入） |
| `RequestPurchase` / `RequestSteamPurchase` | 回 status-1 `HandlePurchaseUpdate`；不扣费、不建单、不发权益 |
| `RequestPaymentMethods` | 回空 `MTXPaymentMethods`（`08 01 1E`） |
| `RequestStoreURL` | 只有管理员配了绝对 http(s) URL 才回；请求里的 URL 永不回声 |
| `SellItem` / `OnSell` | 托管完整物品快照，`creating→active`；回 `OnAddListingSuccess [opaque8, string, string]` |
| `OnBuy` | 预留行 → 扣 credits → 发物品 → 记订单；失败回 `OnPurchaseListingFailure` |
| `OnClaim` / `OnClaimAll` | `sold→claimed` 并给卖家入账，逐行一个 typed 回调 |
| `CancelListingInternal` | token 原样回声；numeric **只**通过显式 local-index 映射解析，没有映射就报失败 |
| `TakeFrom` / `GiveTo` | 五字段单件转移，按方法名绑定（A 的 body 不能喂给 B） |
| `RequestImmediateRespawn` | 服务端权威重生：回出生点、满血、清移动状态 |

商城状态机：`creating → active → sold → claimed`，`active → cancelled`。
回滚用 `RunPlayerMutation` 快照，失败精确还原。

## 没做，而且故意没做

下面这些**不是遗漏**，是审计记录要求保持 fail-closed：

- **升级 / 宝石**（`Upgrade`、`UpgradeItem`、`UpgradeGems`、`GemForge` …）：
  请求形状部分证实，但费用表、随机池、持久化字段、成功回包都没证实。
  `Upgrade`/`UpgradeItem` 接受两种已验证构造器形状，校验完就拒。
- **世界/PVP 切换**（`RequestAdventure`、`RequestSpecificWorld`、`RequestPVPSession` …）：
  归 framed world-destination 生命周期所有，legacy 路由不建世界状态。
- **支付/Steam 订单**：本地没有订单可完成，`Finalize`/`Cancel` 只做单向消费。
- **`giveitem` / `inventory_transfermultipleitems`**：客户端调试/输入动作，没有网络 schema。
- **`OnInvited` / `OnEnterWorld` / `OnJoinWorld` / `OnJoinMember` / `JoinPlayer`**：
  服务端通知，客户端发来一律拒收。

## 已知缺口（要和真客户端跑之前必须补）

1. **name ↔ msgId 表**。审计记录证实的是方法名和参数 schema，没有数值 msgId。
   `-transport=twn` 因此要求 `-msgids msgids.json`（`{"SellItem": 12345}`），
   没配、或配了但一条映射都没有，就拒绝启动而不是瞎猜。
   `msgids.example.json` 是**注释模板**（`_` 开头的键被跳过），不含任何真实映射。
   标定办法见上文 `twnprobe`：服务端日志会打印未映射 msgId 的 body，对照即可定位。
2. **framed 信封排列**。文档只说 "component + method 名 + entity + typed args"，
   没钉死字节顺序。实现集中在 `protocol/framed.go` 一个函数里，
   拿到抓包后改一处即可，handler 不受影响。
3. **版本差异**。61 篇记录基于 **1.0.1110**；国服是 **1.0.1044**。
   两者的方法名与 schema 高度可能一致，但 VA 完全不同，
   记录里的地址（`0x96B640`、`0xBB0AF0` …）在 1044 上不成立。
4. **`RequestImmediateRespawn` 的组件更新方法名**。记录说"发送 vitals 和 position
   组件更新"，但没给方法名。默认只做状态变更、不发包；
   要用的话通过 `server_config` 的 `respawn.vitals_method` / `respawn.position_method` 指定。

## 测试

```
go test ./... -race          # 全绿
go vet ./...                 # 全绿
```

当前语句覆盖率（`-coverpkg=./...` 口径）**76.0%**，各包：

| 包 | 覆盖 |
|---|---|
| `protocol` | 84.8% |
| `server` | 83.8% |
| `schema` | 73.6% |
| `store` | 71.0% |
| `cmd/troveserver` | 62.6% |
| `handlers` | 48.5%（其余分支经 `server` 间接覆盖） |

覆盖的是**边界**而不是行数：

- `protocol`：三条文档原文报文字节相等、ZigZag tag、四种类型往返、截断/越界/未知类型
  全部报错；**TWN 帧层**覆盖 padding 全余数、跨帧 zlib、压缩帧解出多兆字节仍完整返回、
  零帧 keepalive、超大帧/截断帧拒绝
- `schema`：表自洽、≥60 条、27 条显式 schema 逐条钉死、`Upgrade`/`UpgradeItem` 双形状、component 83 绑定
- `server`：未注册方法不执行、客户端不能发服务端通知、context-only 不解析字段、
  9 组错误 schema 全部在 handler 之前被拒、商城全生命周期、token 回声、零字段门、framed 组件路由；
  **TWN 会话**用 `net.Pipe` 跑完整链路（AES → 消息链 → msgId → 门禁 → 回包），
  另加空闲超时、超大帧、截断帧、未映射 msgId 不中断连接
- `store`：托管状态机、禁止自购、绑定物品不可挂单、local-index 映射必须显式、
  `RunPlayerMutation` 精确回滚、堆叠拆合
- `handlers`：五个 legacy 门禁助手、五字段转移的全部越界分支、typed 失败不叠加 OnError、
  购买错误码表、`ProductBook` 任何异常都退化到空书
- `cmd`：命令解析、TLV 收发、stdio 全流程 JSON、拒绝路径补 `OnError`、dump 结构

### 模糊测试

四个解码器都直接贴着 socket，因此"任意字节不 panic / 不挂死 / 不无限分配"是硬要求：

```bash
go test ./protocol -run=^$ -fuzz=FuzzDecodeFields -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzSplitMessages -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzSplitFramed  -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzReadFrame    -fuzztime=30s
```

已跑约 4000 万次执行。两条**已修**的问题就来自这里：

- 非法的 kind 值（如 `ff 37 30`）经 `uint8` 截断后被当成合法类型 —— 现在先按 int64 校验；
- 超长（overlong）LEB128 会被接受，同一数值有两种线上形态 —— 现在拒绝。
