# `OnJoinPVPResponse` schema gate (2026-09-16)

## Change

`handleJoinPVPResponse` now validates the verified ordered native shape:

```text
[opaque8, opaque8, string, plain_uint32]
```

The final `plain_uint32` is the native boolean-shaped field. After the gate,
the route remains rejected because PVP membership and session state are
owned by the framed state machine. No team, invitation, or session mutation
is performed by this legacy notification route.

## Evidence

IDA function `0x506520` passes four values to `sub_529710` in reverse stack
order. The resulting wire order is two type-3 fixed 8-byte fields, one
string, and one type-1 plain uint32. The type-3 fields are not treated as
numeric IDs because their native serializer is opaque.

## Verification

No test file was added. The final verification uses `gofmt`, `go vet`, and
`go build` only.

