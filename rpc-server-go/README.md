**English** | [简体中文](README.zh-CN.md)

# troveserver — Evidence-Gated Go RPC Server

A Go implementation of a Trove RPC server whose routing, schemas, and security gates are derived **exclusively** from the 61 protocol audit reports in [`../docs/protocol-fixes/`](../docs/protocol-fixes/) (forensic IDA analysis of client `1.0.1110`, 2026-09-15 ~ 09-17).

Its design goal is not to stub every possible gameplay feature, but to turn **empirically verified protocol behavior** into executable code while making it **structurally impossible for unverified handlers to silently accept malformed or speculative inputs**.

```text
70 routes = 14 implemented + 10 schema-validated rejections + 9 one-way consumers
          + 32 context-only (no field parsing) + 5 server-to-client notifications (rejected)
```

---

## Architecture: Five Strict Evidence Gates

Every route in `schema/registry.go` must belong to exactly one of five gate categories:

| Gate | Behavior | Evidence Basis |
|---|---|---|
| `implemented` | Schema passes -> executes verified server transaction | Complete request + state machine + response proof |
| `reject` | Schema passes -> returns `OnError(1)` (`00 02`) | Request shape verified, but fee/auth/reply unverified |
| `one-way` | Schema passes -> silently consumed, no reply | Client constructors confirm empty / fire-and-forget |
| `context-only` | **Parses zero fields**, checks context only, then rejects | Even the argument layout is unverified |
| `server-to-client` | Client sends notification name -> rejected immediately | Server-only push; never valid from client |

The `context-only` gate enforces `LEGACY_REJECTION_ARGUMENT_READ_CLEANUP_20260915.md`: reading unverified fields turns malformed input into default zero values and makes logs *appear* as though the server understood the message. These routes therefore skip decoding altogether.

---

## Directory Layout

```text
protocol/         Wire formats: field types, legacy message chains, framed envelopes, TWN frames
schema/           Declarative table of all 70 routes (machine-readable form of the 61 audits)
store/            Authoritative state: player, inventory & marketplace escrow FSM
handlers/         14 implemented route handlers & gating helpers
server/           Dispatch engine + TWN session loop (1 goroutine per conn, timeouts & limits)
cmd/troveserver/  CLI supporting stdio / tcp / twn / dump modes
cmd/twnprobe/     Diagnostic socket probe for calibrating msgIds in twn mode
docs/             Auto-generated registry.json and SCHEMA.md
```

---

## Quickstart

Requires **Go 1.22+**.

```bash
cd rpc-server-go

go test ./...
go build -o bin/troveserver ./cmd/troveserver
```

### Inspect the Route Registry
```bash
./bin/troveserver -transport=dump | head -40
```
[`docs/SCHEMA.md`](docs/SCHEMA.md) renders the same registry in Markdown table form.

### Drive via `stdio` (Easiest Protocol Verification)
One command per line, one JSON result per line:

```bash
printf '%s\n' \
'fields RequestPaymentMethods' \
'fields RequestPurchase s:starter s:classes n:999' \
'fields RequestAdventure n:7' \
'fields giveitem' \
| ./bin/troveserver -transport=stdio 2>/dev/null
```

```json
{"outcome":"implemented","responses":[{"name":"HandlePaymentMethods","body_hex":"08011e"}]}
{"outcome":"implemented","responses":[{"name":"HandlePurchaseUpdate","body_hex":"080320021e"}]}
{"outcome":"rejected","reason":"schema mismatch: want 2, got 1"}
{"outcome":"rejected","reason":"client-originated arbitrary grant; accepting it would bypass authoritative inventory"}
```

Command syntax:
```text
fields <Method> [n:<int>] [u:<uint32>] [s:<text>] [o:<hex8>]
legacy <Method> [bodyHex]
framed <component> <Method> [argsHex]
```

### Live Framing Modes (`twn` & `tcp`)
```bash
# Requires name <-> msgId mapping table (see Known Gaps below)
./bin/troveserver -transport=twn -listen :6560 -msgids msgids.json

# Length-prefixed TCP mode for external transports
./bin/troveserver -transport=tcp -listen :9000
```

Two built-in fail-closed safeguards in `twn` mode:
- Refuses to start (`exit 2`) if `-msgids` contains **zero** valid mappings, avoiding silent unroutable servers.
- Enforces an idle timeout (`-twn-timeout=2m` default) per connection so silent peers cannot leak goroutines.

### Socket Calibration Without a Game Client
```bash
./bin/twnprobe -addr 127.0.0.1:6560 -ids 1 -body 08011e
# msgId=0x00000003 len=3 body=08011e

./bin/twnprobe -addr 127.0.0.1:6560 -ids 1 -compress   # Exercises flag&1 zlib path
```
`twnprobe` packs test `msgId`s into real TWN frames and prints returned `(msgId, len, body)` triples while the server logs unmapped incoming payloads to help populate `msgids.json`.

---

## Byte-Verified Wire Formats

Native argument tags follow `ECONOMY_FRAMED_NATIVE_TAG_AND_STEAM_COMPLETION_SCHEMA_20260916.md`: `0x9BD3D0` writes the **ZigZag-encoded kind** followed by its payload:

| kind | Meaning | Wire Tag | Payload Encoding |
|---|---|---|---|
| 0 | signed numeric | `00` | ZigZag + ULEB128 |
| 1 | plain uint32 | `02` | ULEB128 |
| 3 | eight raw bytes | `06` | Exact 8 bytes (**not** decoded as integer ID) |
| 4 | UTF-8 string | `08` | Varint length + UTF-8 bytes |

Three exact protocol payloads cited in the audit docs are locked down by `TestVerifiedByteExactBodies`:

```text
OnError body              = 00 02                 (type 0, ZigZag(1))
HandlePurchaseUpdate      = 08 03 20 02 1E        (type 4, len 3)
HandlePaymentMethods      = 08 01 1E              (type 4, len 1)
```

Note that `OnError` uses **`numeric(1)`** (`00 02`), *not* `UInt(1)` (`02 01`).

**TWN Framing (`protocol/twn.go`)**: `[u32 len][u8 flag][AES-128-CFB]`, using one continuous CFB stream per direction, persistent zlib inflation when `flag & 1` is set, and stripping trailing padding (last plaintext byte) before zlib inflation:
- **Complete per-frame zlib output**: avoids fixed-sleep partial reads that silently truncate multi-megabyte payloads, draining zlib until `blocked`.
- **All-zero keepalive frames**: out-of-band keepalives neither advance cipher state nor emit plaintext.
- **Hard anti-DoS bounds**: `MaxFrameSize = 8 MiB`, `MaxInflateBuffer = 64 MiB`, `MaxMessagesPerFrame = 4096`.

---

## Implemented Routes

| RPC | Behavior |
|---|---|
| `RequestProductList` | Replies `HandleProductBookResponse` with a type-4 product book (defaults to empty `1E`, configurable via `-product-book <hex>`) |
| `RequestPurchase` / `RequestSteamPurchase` | Replies status-1 `HandlePurchaseUpdate`; performs no billing, order creation, or entitlement grant |
| `RequestPaymentMethods` | Replies empty `MTXPaymentMethods` (`08 01 1E`) |
| `RequestStoreURL` | Replies only if admin configures an absolute `http(s)` URL; client-supplied URLs are never echoed |
| `SellItem` / `OnSell` | Escrows full item snapshot (`creating -> active`); replies `OnAddListingSuccess [opaque8, string, string]` |
| `OnBuy` | Reserves listing -> deducts credits -> grants item -> records order; returns `OnPurchaseListingFailure` on error |
| `OnClaim` / `OnClaimAll` | Transitions `sold -> claimed` and credits seller with per-listing typed callbacks |
| `CancelListingInternal` | Echoes token verbatim; numeric IDs resolve only via explicit local-index map |
| `TakeFrom` / `GiveTo` | Five-field single-item transfer bound strictly by method name |
| `RequestImmediateRespawn` | Authoritative respawn: resets coordinates to spawn, restores full HP, clears movement state |

Marketplace finite-state machine: `creating -> active -> sold -> claimed`, and `active -> cancelled`, backed by atomic `RunPlayerMutation` rollback snapshots.

---

## Intentionally Fail-Closed Routes

These routes are **deliberately blocked** per the audit rules:
- **Upgrades & Gems** (`Upgrade`, `UpgradeItem`, `UpgradeGems`, `GemForge`, ...): `Upgrade`/`UpgradeItem` validate two proven constructor shapes, then reject because fee tables, RNG pools, persistence fields, and success replies lack proof.
- **World / PVP Switching** (`RequestAdventure`, `RequestSpecificWorld`, `RequestPVPSession`, ...): belongs to framed world-destination lifecycle; legacy routes do not mutate world state.
- **Steam / Billing Finalization**: `Finalize` / `Cancel` are strictly one-way consumers with no local order completion.
- **Debug / Input Grants** (`giveitem`, `inventory_transfermultipleitems`): client-side debug actions rejected on arrival.
- **Server Notifications** (`OnInvited`, `OnEnterWorld`, `OnJoinWorld`, `OnJoinMember`, `JoinPlayer`): rejected if originated by a client.

---

## Known Gaps (Required Before Connecting a Live Client)

1. **`name <-> msgId` Mapping Table**: Audit docs verified method names and argument schemas, not numeric `msgId`s. `-transport=twn` therefore requires `-msgids msgids.json` (calibrated via `twnprobe`; `msgids.example.json` is an annotated template only).
2. **Framed Envelope Byte Order**: Audits established `(component, method, entity, typed args)` semantics without locking exact wire field order; isolated cleanly inside `protocol/framed.go`.
3. **Version Offsets (`1.0.1110` vs CN `1.0.1044`)**: Method names/schemas align closely across versions, whereas client virtual addresses (`0x96B640`, `0xBB0AF0`, ...) apply strictly to `1.0.1110`.
4. **`RequestImmediateRespawn` Component Update Method Names**: Configurable via `server_config` (`respawn.vitals_method` / `respawn.position_method`); defaults to state update without synthetic packet emission.

---

## Testing & Fuzzing

```bash
go test ./... -race
go vet ./...
```

Previously measured statement coverage (`-coverpkg=./...`): **76.0%** overall (`protocol` 84.8%, `server` 83.8%, `schema` 73.6%, `store` 71.0%, `cmd/troveserver` 62.6%, `handlers` 48.5%).

Fuzz targets (~40M historical executions, catching `uint8` kind-truncation and overlong LEB128 acceptance):
```bash
go test ./protocol -run=^$ -fuzz=FuzzDecodeFields -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzSplitMessages -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzSplitFramed  -fuzztime=30s
go test ./protocol -run=^$ -fuzz=FuzzReadFrame    -fuzztime=30s
```
