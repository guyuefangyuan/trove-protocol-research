# `RequestClubHQOptOutStatus` opaque entity schema gate (2026-09-16)

## Change

`handleClubHQOptOutStatus` now requires the verified native shape:

```text
[opaque8 entity]
```

The route still rejects after validation because the server has no
authoritative Club HQ entitlement state or verified success response to
return. No entitlement, currency, or player state is changed.

## Evidence

IDA function `0x9A3430` constructs `RequestClubHQOptOutStatus` and calls
`sub_ACE000(a2, a3)`. That serializer is the type-3 fixed 8-byte entity
field used by the existing legacy field decoder. The request registration
does not prove an entitlement mutation or response payload, so the business
path remains fail-closed.

## Verification

No test file was added. The final verification uses `gofmt`, `go vet`, and
`go build` only.

