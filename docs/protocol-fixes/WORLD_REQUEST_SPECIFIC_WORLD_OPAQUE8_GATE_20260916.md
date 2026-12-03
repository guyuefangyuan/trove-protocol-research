# `RequestSpecificWorld` opaque entity schema gate (2026-09-16)

## Change

Both the legacy handler gate and the active native world-entry dispatcher now
require the verified request shape:

```text
[opaque8 entity]
```

The package-level legacy route still rejects after validating the body because
the framed world-destination lifecycle owns world selection. The network
world-entry path accepts the same opaque value only as the decoded
server-catalog world identity, verifies it through `lookupWorld`, and then
continues its existing authoritative entry sequence. Numeric type-0 fields
are no longer treated as world ids.

## Evidence

IDA analysis of the installed 1.0.1110 client at `0x96B640` shows the
`RequestSpecificWorld` constructor passing its target through `sub_ACE000`.
That serializer writes the fixed type-3 eight-byte entity field used by the
verified `RequestAdventure` and `RequestClubHQOptOutStatus` paths. The native
request therefore does not carry a numeric world id in this legacy body.

## Verification

No test file was added or retained. Verification is performed with
`gofmt`, `go vet`, and `go build` after the remaining protocol audit.
