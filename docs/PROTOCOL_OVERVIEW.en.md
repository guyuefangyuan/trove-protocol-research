**English** | [简体中文交接原文](01_双端协议与服务端架构交接_CN1044_INTL461.md)

# Trove Dual-Protocol Technical Overview (CN 1.0.1044 & Intl 1.0.461)

> Concise English architectural reference synthesized from [`01_双端协议与服务端架构交接_CN1044_INTL461.md`](01_双端协议与服务端架构交接_CN1044_INTL461.md) and [`02_国服1044攻关全记录_CN_1044_PROGRESS.md`](02_国服1044攻关全记录_CN_1044_PROGRESS.md).
> Where documentation and code diverge, **runnable server source in `server/` is authoritative**.

---

## 1. The 12 Hard Protocol & Implementation Rules

1. **Identify the protocol target explicitly**: CN `1.0.1044` and Intl `1.0.461` (`TROVE_COMP40_FORMAT=1044|461`) have incompatible `CID=40` / `CID=202` layouts and blueprint whitelists; never mix flags or raw captures between versions.
2. **Never guess a `msgId`**: Identical integer values represent different routing layers in LoginServer (`outer msgId` vs `0x0add4d4e` inner `f2` route ID) vs GameServer.
3. **Never send Intl 461's `0x02A2CA22` (`ChannelKeyBundle`) to CN `1.0.1044`**: CN `1.0.1044` freezes or terminates immediately (`_CN_1044_DROP_MIDS` drops `0x02A2CA22`, `0x0C0F1766`, and `0x096A13A9`).
4. **Keep `CID=202` (equipped abilities/utilities) whole-class consistent**: Mixing primary skills and bullet/effect references across different classes causes client crashes.
5. **Never emit field 3 (`flag3`) inside `ComponentDelta` (`0x0C814638`)**: Live captures show 0/70,895 frames include `flag3`; emitting that extra byte causes the client to silently discard the entire frame.
6. **Zero binary client patches on CN `1.0.1044`**: The current CN `1.0.1044` server line runs against an unmodified `1.0.1044` client (`PlatFormSDK.dll` / `Trove.exe` untouched).
7. **TWN decrypt -> strip padding -> zlib inflate order**: Always strip trailing block padding (indicated by the last decrypted byte, `1..16`) **before** feeding bytes into the persistent zlib decompressor; reversing the order yields `invalid stored block lengths`.
8. **All-zero cipher frames are out-of-band keepalives**: Do not advance the continuous AES-128-CFB stream or feed zlib on all-zero keepalive frames, or every subsequent frame will desync.
9. **Continuous per-direction cipher & zlib streams**: One `AES-128-CFB` (`CFB128`, segment size 128) cipher instance and one `zlib` stream persist across the entire socket lifetime per direction.
10. **Keep LS `outer msgId` and inner `f2` route layers strictly separated** (Section 4.3).
11. **Strictly align mount `CID=160` -> `CID=130` -> `CID=66` slots (`24`/`29`/`35`) and use positive even ZigZag UIDs** (see [`03_LATEST_BREAKTHROUGHS_202612.en.md`](03_LATEST_BREAKTHROUGHS_202612.en.md)).
12. **Verify against `server/` code first**: Earlier notes record historical milestones; `server/*.py` holds the latest integrated behavior.

---

## 2. Process & Port Topology

```text
  Trove Client
       │
       ├──① HTTP Auth (:80)       POST /auth/v1_2  -> returns Ticket + ServerAddress
       │
       ├──② LoginServer (:6560 / :6562 / :20253)
       │      TWN/AES handshake, word-filter table, channel join & world IP:port allocation
       │
       └──③+④ GameServer (Same TCP port, e.g. :37012 / :37021, demuxed by first packet)
              ├─ Aux Connection    First C2S packet = 0x05DC5CBF  -> kiwid v23 voxel chunks
              └─ Primary Connection All other initial packets       -> world spawn, Entity/Component & GameRPC
```

Default world ports are configured in [`../server/world_config.json`](../server/world_config.json) (e.g., `:37012` `hub_live`, `:37014` `club`, `:37017` `hub`, `:37020` `adventure`, `:37021` `adv_live`, `:37022–:37031` biome worlds).

---

## 3. Three-Layer Wire Stack (`twn_stream.py`, `primary_codec.py`, `rpc_codec.py`)

### 3.1 TWN Transport Frame
```text
Frame = [u32 cipherLen (LE)] [u8 flag] [cipherLen bytes ciphertext]
```
- **Cipher**: `AES-128-CFB` (`segment_size = 128`), continuous stream per direction.
  - Known Key: `cbf2fc0534484d93ac55d48bed1c1f00`
  - Known IV: `9aa9eff54c9443e59eed553f1200c100`
- **Compression (`flag & 1`)**: Plaintext uses a continuous `zlib` stream (`wbits = 15`).
- **Padding**: Decrypted block length is a multiple of 16 bytes; the last byte encodes pad count (`1..16`), which is stripped before `zlib` decompression.

### 3.2 Inner Message Chain & Entity Framing
```text
Frameless Inner Stream = [u32 plen (LE)] [u32 msgId (LE)] [body (plen - 8 bytes)] ...
```
- **`EntityBlob` (`0x0C31A170`, `0x08CB1808`, etc.)**:
  `[zz prefab_id] [zz eid] [uvarint comp_len] { [zz cid] [uvarint len] [data] }*`
- **`ComponentDelta` (`0x0C814638`)**:
  `[eid] [components]` (omit `flag3`).
- **`GameRPC` (`0x06A9613B`)**:
  `[sender eid: tag 0x03 + ULEB128] [method: 0x16 <len> <name> + typed arg block] [optional sig: 0x21 / 0x23 varint] [0x0f]`

> **Two Distinct Field Encodings**: `GameRPC` typed args encode `[tag][ZigZag kind][payload]` (`0` = ZigZag numeric `0x00`, `1` = uint32 `0x02`, `3` = `opaque8` `0x06`, `4` = UTF-8 string `0x08`), whereas TWN object trees use `(field_id << 3) | wire_type` (`wt 0..7`). See `docs/06_抓包重建协议笔记.md` and `rpc-server-go/README.md` for details.

---

## 4. LoginServer & CN `1.0.1044` Timing Switches

In `start_cn1044_game.py`, CN `1.0.1044` requires strict client-driven timing (`TROVE_CN_LS_STRICT=1`), injected world allocation `0x0add4d4e(0x0AB913FB)` (`TROVE_CN_LS_WA=1`), Common GS ack (`TROVE_CN_GSCOMMON=1`), dynamic GS synthesis (`TROVE_CN_GS_SYNTH=1`), safe 1044 LocalPlayer CID filtering (`TROVE_CN_LP_MODE=safe1044`), and `TROVE_COMP40_FORMAT=1044`. Sending world allocation prematurely at `0.35s` causes the `1.0.1044` client to drop frames and disconnect.

**Layer Separation Clarification**:
- **Outer TWN `msgId`s**: `0x0609c1e0`, `0x0b915893`, `0x0840f2e7`, `0x07c670f6`, `0x01fd6bcc`, `0x0add4d4e`, `0x0e0cb65e`, `0x024eca24`.
- **Inner `f2` Route IDs** wrapped inside `0x0add4d4e` (`[03 varint][0e len block][13 u32_le][0f]`): `0x010bd186`, `0x0a2f0061`, `0x005be008`, `0x087ed254`, `0x0b2bff4c`, `0x0354e120`, `0x0ab913fb`, etc.

---

## 5. GameServer Primary & Aux Message Summary

### 5.1 Primary Channel (`17` Core `msgId`s)
| msgId | Name | Dir | Purpose | Intl 461 | CN 1044 |
|---|---|---|---|---|---|
| `0x0C66AF4F` | CommonAck | S2C | Handshake ack (`01 0f`) | Yes | Yes |
| `0x096A7293` | ProtocolCaps | S2C | 20B capability token + flags | Yes | Yes |
| `0x02A2CA22` | ChannelKeyBundle | S2C | 1174B channel key bundle | Required | **Must Skip** |
| `0x03596F29` | SessionSeed | S2C | Session seed | Yes | Yes |
| `0x019F2382` | WorldConfig | S2C | World ID / name / weather / biome / rules | Yes | Filtered |
| `0x06A9613B` | GameRPC | Both | All gameplay RPCs (`ReceiveItemRPCFromClient`, etc.) | Yes | Yes |
| `0x0C814638` | ComponentDelta | S2C | Highest-frequency live component updates | Yes | Filtered |
| `0x087837A2` | ChunkPresenceGrid | S2C | 16x16 chunk presence matrix | Yes | Yes |
| `0x0C31A170` | EntitySpawn | S2C | Entities, NPCs, mobs, chests, portals | Yes | Yes |
| `0x0C0F1766` | LocaleStringTable* | S2C | Locale table / small dynamic sync | Yes | Dropped |
| `0x096A13A9` | ClientFeatureGate* | S2C | Client feature gate / service mount | Yes | Dropped |
| `0x004DBA16` | WorldTimeSync | S2C | Day/night world clock | Yes | Yes |
| `0x08A6C239` | ServiceObject | S2C | 26 world service singletons | Yes | Trimmed |
| `0x08CB1808` | LocalPlayerSpawn | S2C | Full player save (~130 components) | Yes | Safe CIDs |
| `0x0E3E4612` | CompressedRemotePlayer* | S2C | Remote player / compound structure bundle | Yes | Filtered |
| `0x0460DFBC` | EntityHeartbeat | S2C | Keepalive / loot cleanup | Yes | Yes |
| `0x0AA401B5` | EntityDespawn | S2C | Entity removal | Yes | Yes |

### 5.2 Aux Voxel Channel
| msgId | Name | Dir | Purpose |
|---|---|---|---|
| `0x05DC5CBF` | AuxHello | C2S | First packet identifying an Aux voxel connection |
| `0x054AC0C3` | AuxInit | S2C | Fixed 2B ready ack before chunk manifest |
| `0x0688C5F2` | Manifest | S2C | Initial chunk coordinate list (~81 chunks) |
| `0x0744D098` | Chunk | S2C | Compressed `kiwid v23/v29` + `kiwic` voxel chunk (~132 KB uncompressed) |
| `0x00292A4A` | ChunkUnload | S2C | Distant chunk unload (`cx`, `cz`) |
| `0x04FC4D4C` | BlockDamage | S2C | Mining crack / block damage feedback |
| `0x0F1C50FA` | SubchunkDelta | S2C | 16x16x16 subchunk live block edits |
| `0x0D5E6671` | ChunkAck | Both | Chunk keepalive / ack |
