# World and Social argument schema gate (updated 2026-09-17)

## Scope

This record covers the verified legacy RPC argument boundaries for the World
and Social handlers:

- `RequestAdventure`
- `RequestClubHQOptOutStatus`
- `RequestPVPSession`
- `RequestBomberRoyaleSession`

## Evidence-derived schemas

The installed 1.0.1110 IDA records establish these ordered argument shapes:

```text
RequestAdventure              [string, opaque8 entity]
RequestClubHQOptOutStatus     [opaque8 entity]
RequestPVPSession             []
RequestBomberRoyaleSession    []
```

`RequestAdventure` is built by `sub_BB0AF0`, which passes two values to
`sub_BB1030` in the order `(this + 24, this + 4)`. The decompiled
`sub_BB1030` serializes `this + 4` with the string serializer first, then
serializes `this + 24` with the same entity-id serializer used by
`RequestSpecificWorld`. `RequestClubHQOptOutStatus` also calls that
entity-id serializer directly. The two PVP session constructors only
initialize an empty request body before dispatch.

## Change

- Added strict legacy field-count and field-kind validation to all four
  handlers before their existing evidence-gated business rejection.
- Kept `RequestAdventure` in its exact `[string, opaque8]` order.
- Kept `RequestClubHQOptOutStatus` as the verified type-3 opaque 8-byte
  entity field rather than treating it as a plain numeric field.
- Kept the two PVP session routes and the Club HQ route fail-closed.
- No world membership, PVP session, entitlement, reward, or other
  authoritative state is created from these legacy calls.
- Left `RequestTransition`, `RequestState`, `RequestRewards`, and
  `RequestBomberRoyale` unchanged because no reliable 1.0.1110 request schema
  was available for them.

## Verification

No test file was added or retained.

```text
gofmt -w handlers/world.go handlers/social.go
go vet ./server ./handlers
go build ./...
```
