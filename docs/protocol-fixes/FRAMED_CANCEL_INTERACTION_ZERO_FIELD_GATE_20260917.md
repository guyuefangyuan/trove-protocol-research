# Framed `CancelInteractionRPC` zero-field gate (2026-09-17)

## Change

The framed gameplay dispatcher now requires an empty argument payload for `CancelInteractionRPC`, matching the verified legacy transport boundary.

```text
CancelInteractionRPC -> []
```

Non-empty framed variants are rejected before generic gameplay argument decoding. A valid empty request remains a one-way cancellation signal and produces no fabricated acknowledgement, gameplay mutation, inventory change, or reward operation.

## Evidence

The legacy handler already requires `CancelInteractionRPC` to contain no fields and accepts it only with a complete server, session, message, and entity context. The framed dispatcher previously recognized the method but decoded and silently accepted arbitrary typed arguments before returning success. Applying the same zero-field boundary prevents unverified client fields from being accepted by the framed route.

The framed gameplay state machine remains authoritative for interaction state. This change only aligns the request schema gate between the legacy and framed transports.

## Verification

- `gofmt -w server/gameplay_actions.go`: passed.
- `go vet ./server ./handlers`: passed.
- `go build ./...`: passed.
- No test file was added or retained.
