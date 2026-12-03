# Legacy UI and Cancel argument gate (2026-09-15)

## Scope

This record covers the legacy RPC handlers:

- `Cancel`
- `CancelFishing`
- `RequestSwitchCategory`

## Evidence conclusion

IDA evidence shows that `Cancel` (`0xA4A290`) and `CancelFishing`
(`0x7C3880`) construct empty request bodies. There is no verified common
server-side cancellation state machine or success response schema for these
routes.

`RequestSwitchCategory` is present in the client settings/UI surface, but no
reliable server business transition, durable state, or response contract was
identified.

## Change

- `Cancel` now requires exactly zero native body fields.
- `CancelFishing` now requires exactly zero native body fields.
- `RequestSwitchCategory` now requires exactly one native string field through
  `parseLegacyStringField`.
- All three routes remain fail-closed after validation.
- No authoritative state is changed and no guessed acknowledgement is sent.

Malformed field counts or types are rejected before the evidence-gated
business rejection is reached.

## Verification

No test file was added or retained.

```text
gofmt -w handlers/extended.go handlers/misc.go
go test ./server ./handlers -run '^$' -count=1 -timeout 120s
go vet ./server ./handlers
```

Both compile-level checks passed, and the recursive `*_test.go` count remains
zero.
