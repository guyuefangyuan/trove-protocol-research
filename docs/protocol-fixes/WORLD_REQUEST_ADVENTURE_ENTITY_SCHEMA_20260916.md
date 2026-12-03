# `RequestAdventure` entity schema correction (2026-09-16)

## Change

`handleRequestAdventure` now requires the verified ordered native shape:

```text
[string, opaque8 entity]
```

It continues to reject the legacy request after validation because framed
world-destination selection owns Adventure entry. No world transition or
membership state is created by this legacy route.

## Evidence

IDA function `0xBB0AF0` builds the request through `sub_BB1030`. The
serializer receives the string field at `this + 4` first and the entity
field at `this + 24` second. The entity serializer is the same fixed 8-byte
type-3 serializer used by the verified world request path.

## Verification

No test file was added. The final verification uses `gofmt`, `go vet`, and
`go build` only.

