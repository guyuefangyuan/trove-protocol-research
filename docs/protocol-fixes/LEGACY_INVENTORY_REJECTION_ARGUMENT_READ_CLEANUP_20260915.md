# Legacy inventory rejection argument-read cleanup (2026-09-15)

## Scope

This pass covers the remaining inventory/upgrade handlers that were already
intentionally fail-closed:

- `UpgradeItem`
- `Upgrade`
- `itemupgrade`
- `inventory_transfermultipleitems`
- `giveitem`

## Evidence boundary

The installed 1.0.1110 client evidence does not establish one complete,
unambiguous native request schema and authoritative mutation/response contract
for these routes:

- `Upgrade` is reached through more than one client-side path, including both
  the native integer serializer and the string serializer.
- `UpgradeItem` has several call sites, but the available records do not prove
  the complete cost, bounds, mutation, and response contract.
- `itemupgrade` has no complete verified request mapping.
- `inventory_transfermultipleitems` has multiple candidate call sites without a
  unique batch-field layout or committed response schema.
- `giveitem` is a client-originated arbitrary grant path and has no trusted
  server-side entitlement contract.

Reading `server.RpcField` before rejecting these routes would turn malformed,
missing, or differently typed fields into default zero values. That does not
add protocol validation and can make diagnostics imply that an argument was
understood when it was not.

## Change

- Removed all `server.RpcField` reads from the five fail-closed handlers.
- Kept each route registered and rejected through `rejectLegacyAction`.
- Preserved the existing no-mutation/no-success-ack behavior.
- Did not add a guessed schema, cost table, inventory mutation, or callback.

## Verification

No test file was added or retained.

```text
gofmt -w handlers/inventory.go
go vet ./server ./handlers
go build ./...
```
