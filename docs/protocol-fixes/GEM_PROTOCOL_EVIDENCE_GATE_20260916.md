# Gem protocol evidence gate completion (2026-09-16)

## Scope

This block covers the recognized gem-related operations `UpgradeGems`, `RepairGem`, `AddGemStatBonus`, `MoveGemUpgrade`, `ReselectGemStats`, and `GemForge` on both the legacy RPC path and the framed gameplay/service RPC path.

## Verified 1.0.1110 client evidence

- The installed client contains the operation names and corresponding native registration objects.
- `UpgradeGems` is registered through the native object rooted at `off_115876C`; its constructor path reaches `sub_E21BF0`.
- The native gem message families reference vtable/data objects at `0x1013EB4`, `0xFB6FF4`, and `0xFA71D4`. These are data objects rather than function entry points, so attempting to disassemble them as functions correctly produces no function result.
- Constructors and initializers including `sub_E21BF0`, `sub_E21DF0`, `sub_E21E60`, `sub_E22AC0`, `sub_60F3E0`, `sub_AD2C10`, and `sub_AA2320` prove native message types and object layouts, but do not by themselves prove the complete request field order, authoritative economy tables, mutation semantics, or success response payloads.

## Completed server behavior

- Legacy RPC registrations route all six recognized gem operations through an evidence gate.
- A missing RPC context is rejected explicitly.
- Recognized legacy requests return a precise evidence-gated error and never emit a fabricated `OnGemsUpgraded`, stat-selection, repair, or forge success acknowledgement.
- The framed dispatcher recognizes the same operation registry and consumes the request as handled without tearing down the authenticated gameplay stream.
- The framed path performs no guessed gem mutation, resource charge, reward grant, or fabricated success reply.
- The registry records the missing authoritative evidence separately for every operation, preserving a deterministic and auditable boundary for future implementation.

This is the complete safe behavior supported by the currently available 1.0.1110 evidence. A printable operation name or native constructor is not treated as proof of an authoritative game transaction.

## Verification

No test file was created or retained. The block is verified with formatting, static analysis, and a full build:

```text
gofmt -w handlers/misc.go server/gem_protocol.go server/service_rpc.go
go vet ./server ./handlers
go build ./...
```

