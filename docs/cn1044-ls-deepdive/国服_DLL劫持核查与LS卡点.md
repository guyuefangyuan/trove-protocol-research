# 国服「必须 DLL 劫持改 IP」核查 & 真正卡点

> 2026-11-12 15:33–15:56 实测。针对外部作者的说法：
> 「客户端得加 dll 劫持改写客户端的 ip 指向，不然会连到别人的服务器上去」
> （其截图文件：`trove_cn.cfg` / `Trove_local.cfg` / `Trove_new.exe` / `trove_patch.dll` 135 KB / `trove_patch.log` 47 MB）

---

## 一、结论：对我们这份国服 1.0.1044 客户端，**不需要**

「会连到外部服务器」这个风险点，在我们这条链路上不存在。三条独立证据：

**1）静态：exe 里根本没有写死服务器地址**
`_addr_scan.py` 扫 `Trove.exe`（13,706,240 B）全部可打印字符串：

| 项 | 结果 |
|---|---|
| IPv4 字符串 | 只有 `1.2.0.4`（版本号）、`192.168.1.1`、以及 `d:\kiwi\...` 编译路径 —— **0 个服务器 IP** |
| 域名 | `example.com` / `openssl.org` / `steamcommunity.com` / `popcornfx.com` 等第三方版权 URL，`trovegame.com` 命中 **0** |
| 认证 URL | `{0}/auth/v1_2` —— 是**拼接模板**，`{0}` 来自配置 |
| 配置键 | `AuthServer`、`GameServer`、`ChannelId`、`CredentialsSection` 都在 exe 内 |

即：地址来源 = cfg，不是硬编码。DLL 劫持改写 `connect()` 的目标 IP 在这里没有对象可改。

**2）运行时：客户端连的就是本机**
`server26.log` 15:21 / 15:23 两次：

```
[LS:62773] 客户端连接登录服务器
[LS:62773] 握手成功，发送 Frame #0..#2...
[LS:62773] ★★★ 触发向世界服 127.0.0.1:37021 进行世界调度！
```

本轮用 `_cn_conn_probe.py` / `_cn_eula_connect.py` 在客户端整个生命周期每秒抓 `netstat -ano`，
**`external_remote_ips = []`**，一条公网连接都没有。

**3）世界服地址由服务端下发，且已经是本地**
`ls_exact_frames.json` 的 Frame#5（208 B）里是 `127.0.0.1:37010`（频道 `$Channel_World#-42321` / `$Channel_Say#-42321`），
v26 的 `trigger_world_switch()` 把它改写成 `127.0.0.1:37021`，本轮日志确认：

```
[LS] Frame#5 世界地址已改写为 127.0.0.1:37021（帧长 208 → 208）
```

cfg 管不到这条地址，但它也**不是官服域名**——早期版本已改写过，
所以「不改 DLL 就会连到郭炜炜的服务器」在这份抓包资产上不成立。

---

## 二、那位作者要解决的「门」是对的，只是叫错了名字

`trove_patch.dll` + `Trove_new.exe` 干的大概率是 **360 平台 SDK（Matrix）认证门**，
而不是 IP 重定向：国服客户端默认要求 `Matrix\PlatFormSDK.dll` 提供登录券，
缺了就在启动阶段 `exit=1`。`trove_patch.log` 47 MB 更像是 hook 的逐调用日志。

**我们这边早就有等价方案，只是做成静态字节补丁，不需要额外 DLL**
（`国服版本\start_cn_private_game.py` → `ensure_patches()`，本轮 `_cn_patch_status.py` 核对 **10/10 全部生效**）：

| 文件 | 补丁 | 状态 |
|---|---|---|
| `Trove.exe` 0x8fc6f7 | `74 4a → eb 4a` 360 票据绕过 | ✅ |
| `Trove.exe` 0x707426 / 0x7ae9bf | 条件跳转改 NOP/JMP | ✅ |
| `Trove.exe` 0x0cbc50 等 4 处 | 语言包校验熔断 | ✅ |
| `Trove.exe` 0x8b1f36 / 0x8b2047 / 0x735ed3 | EULA 报错熔断 | ✅ |
| `Matrix\PlatFormSDK.dll` 0x6430 | 模拟登录券 shellcode（返回 `mocktoken1044`） | ✅ |
| 同 DLL 0x1d580 | 清零 | ✅ |

原始文件备份：`Trove.exe.orig_sdk` / `Trove.exe.orig2` / `PlatFormSDK.dll.orig`。

> 结论：DLL 劫持（运行时 hook）与静态字节补丁（离线改文件）是同一件事的两条路。
> 我们已走通后者，再引入 `trove_patch.dll` 属于重复造轮子，且多一层版本耦合。

---

## 三、国服现在真正卡在哪（本轮新定位）

用 `_cn_full_attempt.py` 以 CN 模式完整跑（`TROVE_CN_GSCOMMON=1` + `TROVE_CN_LS_STRICT=1`，
服务端 v26、补丁、合法 INI、客户端一次拉起），结果：

```
[LS_C2S] ← 新上行 0x0609c1e0 (len=25, 连接后 0.01s, 第 1 条)   ← Hello
          握手成功，发送 Frame #0..#2...
[LS_C2S] ← 新上行 0x01fd6bcc (len=25, 连接后 0.06s, 第 2 条)   ← 登录请求
[LS_C2S] ← 0x01fd6bcc (第 3 条)
[LS_C2S] ← 0x01fd6bcc (第 4 条)
[LS_C2S] ← 0x01fd6bcc (第 5 条)
          ★★★ 触发向世界服 127.0.0.1:37021 进行世界调度！
          [LS] Frame#5 世界地址已改写为 127.0.0.1:37021
[LS_C2S] ← 0x01fd6bcc (第 6 条)
... 3 秒后 [LS] 登录服务器连接断开；客户端 exit rc=0（正常退出）
```

- **不是抢跑**：客户端 0.06s 内把 6 条登录请求全发完了，8s 兜底没触发。
- **没有 `/auth/v1_2`**：cfg 里写了 `Ticket = LOCALTICKET-0001`，国服客户端跳过 HTTP 认证直接连 LS。
- **没连 GS 主连接**：拿到 `127.0.0.1:37021` 之后，`识别为主连接` 一次都没出现。
- 原因：v26 的 `serve_ls()` 对每条 `0x01fd6bcc` 只回录制帧 `#3`/`#4`，第 4 条就发世界分配；
  按《国服发包顺序分析.md》阶段 1 表，真实官服是**逐段回 `0x0add4d4e` bundle**
  （服务器列表 3 条 → 票据段 2 条 → 频道分配 4 条含世界地址 → 敏感词表 2×1201B → 心跳 5s），
  会话数据不全，客户端不进入 `World_Connecting`。

**下一步（P0）**：按该表重建 LS 应答顺序 —— 每条 `0x01fd6bcc` 回对应 `0x0add4d4e` 段，
最后才发 Frame#5 世界地址；再补 `0x024eca24` 心跳 / `0x0e0cb65e` echo。
GS 侧 `TROVE_CN_GSCOMMON=1` 已就绪（沉默 1.5s 主动发 `0x0c66af4f` Common）。

---

## 四、如果仍想做「防外连」兜底（不必用 DLL）

| 方案 | 做法 | 适用 |
|---|---|---|
| hosts | 把 `*.trovegame.com` 等历史域名指到 `127.0.0.1` | 只防域名，防不了硬编码 IP |
| 防火墙出站规则 | 对 `Trove.exe` 禁止除 `127.0.0.1` 外的出站 | **最简单彻底**，无需改二进制 |
| 自研最小 hook DLL | 劫持 `ws2_32!connect` / `WSAConnect` / `getaddrinfo`，把目标改成 `127.0.0.1` | 只有确实出现硬编码外部 IP 时才值得做 |

本项目已选第 2 条思路的等价物：地址全部由 cfg + 服务端帧控制，且实测 `external=[]`。
若那位作者的客户端是**另一个构建**（例如 1.0.1110 或国际版改写版），
把 47 MB `trove_patch.log` 或 `trove_patch.dll` 拿来，逆它的导出表/字符串就能确认它 hook 的到底是 `connect` 还是 `PlatFormSDK` 的取票接口。

---

## 五、本轮新增/改动文件

| 文件 | 作用 |
|---|---|
| `_addr_scan.py` / `_addr_scan.json` | exe 硬编码地址静态扫描 |
| `_cn_conn_probe.py` / `_cn_conn_probe{,2}.json` | 客户端全生命周期 netstat 连接去向 |
| `_cn_eula_connect.py` / `_cn_eula_connect.json` | EULA 点击尝试 + 连接记录 |
| `_cn_patch_status.py` / `.json` | 10 处字节补丁 + SDK 登录券核对 |
| `_ls_frame_dump.py` | LS Frame#5 世界地址导出 |
| `_cn_full_attempt.py` / `.json` | CN 模式一键完整尝试与日志监控 |
| `trove_server_v26.py`（改） | 新增 `TROVE_CN_LS_STRICT`（LS 打点 / 不抢跑）、Frame#5 改写确认日志、CN 汇总；默认行为不变 |
| `start_cn_private_game.py`（改） | 拉起服务端时带上 `TROVE_CN_LS_STRICT=1` |

现场：v26 服务端仍在跑（CN 模式），80/6560/20253/37021/37025 监听中；
`Matrix` 目录保持原状；`%APPDATA%\Trove\Trove.cfg` 已由启动器写成合法 INI。
