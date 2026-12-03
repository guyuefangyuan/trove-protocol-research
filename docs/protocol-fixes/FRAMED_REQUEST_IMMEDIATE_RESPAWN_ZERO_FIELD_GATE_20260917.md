# Framed `RequestImmediateRespawn` zero-field gate (2026-09-17)

## Change

The framed gameplay dispatcher now requires an empty argument payload for `RequestImmediateRespawn`, matching the verified legacy transport boundary:

```text
RequestImmediateRespawn -> []
```

Any non-empty framed payload is rejected before generic gameplay argument decoding and before the authoritative respawn mutation runs. This prevents unverified client-provided fields from being silently accepted by the broad gameplay decoder.

The successful empty-body path retains the existing server-authoritative behavior: it resolves the active world's spawn position, restores health to the server-owned maximum, clears movement, mount, and pending-teleport state, and sends the player vitals and position component updates.

No guessed acknowledgement or additional response schema was introduced.

## Evidence boundary

- The existing legacy handler already enforces `requireLegacyNoFields` for `RequestImmediateRespawn`.
- The framed route previously passed every payload through `decodeGameplayArgs`, even though the request has no verified fields.
- The new framed gate aligns both transports and prevents unverified argument variants from reaching state mutation.

## Verification

- `gofmt -w server/gameplay_actions.go`: passed.
- `go vet ./server ./handlers`: passed.
- `go build ./...`: passed.
- No test file was added or retained.
