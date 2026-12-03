# Legacy inventory transfer method gate (2026-09-15)

## Scope

This pass covers the verified five-field transfer parser shared by:

- `TakeFrom`
- `GiveTo`

## Evidence boundary

IDA evidence supports the five-field native shape and the player-inventory
container component, but it does not establish a broader batch-transfer
transaction or response contract. The existing mutation path therefore
remains limited to these two verified single-transfer RPCs.

## Change

- Made `parseLegacyInventoryTransfer` require the exact RPC name supplied by
  its caller.
- Kept the native five-field order, integer checks, target entity check,
  player-inventory container check, slot bounds, and non-negative quantity
  checks.
- Updated parse errors to identify the rejected method.
- Prevented a correctly shaped `TakeFrom` payload from being accepted by the
  `GiveTo` path, or vice versa.

No new batch schema, ownership rule, or success response was inferred.

## Verification

No test file was added or retained.

