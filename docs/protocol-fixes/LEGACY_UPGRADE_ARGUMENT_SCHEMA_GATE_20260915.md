# Legacy upgrade argument schema gate (2026-09-15)

## Scope

This pass covers the two legacy upgrade RPCs that have verified client-side
constructor shapes but do not yet have a complete authoritative server
transaction:

- `Upgrade`
- `UpgradeItem`

## IDA evidence

The installed 1.0.1110 client uses the following serializers:

- `Upgrade`:
  - `0xCF3780` calls the native numeric serializer `sub_904900`.
  - `0xD09640` calls the native string serializer `sub_ACE1A0`.
- `UpgradeItem`:
  - `0xA515A0` / `0xA51A60` serialize
    `[numeric, numeric, string, opaque8]`.
  - `0xCCE570` / `0xCCE7C0` serialize
    `[numeric, numeric, numeric, opaque8, string, numeric]`.
- `sub_904900` writes field type `0`.
- `sub_ACE1A0` writes field type `4`.
- `sub_ACE000` writes field type `3` with an 8-byte payload.

The local evidence is retained in:

- `_ida_upgrade_helpers_next.json`
- `_ida_upgrade_helpers_extra.json`
- `_ida_upgrade_inventory_constructors.json`

## Change

- Added `requireLegacySchemaAlternative` so a route can accept only a finite
  list of verified constructor shapes.
- `Upgrade` now accepts exactly one native numeric field or exactly one native
  string field, then remains fail-closed.
- `UpgradeItem` now accepts exactly one of the two verified constructor shapes,
  including the opaque 8-byte field length, then remains fail-closed.
- Neither handler reads `server.RpcField`, mutates inventory or progression,
  charges a guessed cost, or emits a fabricated success acknowledgement.

Matching a client serializer is only input validation. It does not prove the
upgrade cost table, bounds, durable mutation, or response contract.

## Verification

No test file was added or retained.

```text
gofmt -w handlers/legacy_gate.go handlers/inventory.go
go vet ./server ./handlers
go build ./...
```

All three commands completed successfully.
