# Legacy remaining context gate (2026-09-15)

## Scope

This pass covers legacy handlers whose 1.0.1110 native request field layout
is still incomplete or ambiguous:

- `RequestApplyUnlockOptions`
- `EquipCurrentMountMovementType`
- `RequestRedraw`
- `RequestState`
- `RequestRewards`
- `inventory_transfermultipleitems`
- `giveitem`
- the remaining evidence-gated upgrade, ability, portal, party, and mode
  routes

## Change

- Added `requireLegacyRPC`, which verifies the handler received the expected
  RPC context and method name.
- Applied the context gate before logging or rejecting the affected routes.
- Replaced direct session dereferences in these rejection paths with the
  existing nil-safe entity helper.
- Kept field counts and field types unspecified where IDA evidence does not
  prove them. No guessed native schema was introduced.
- All affected routes remain fail-closed: no authoritative mutation, resource
  deduction, or success acknowledgement is emitted.

## Verification

No test file was added or retained.

