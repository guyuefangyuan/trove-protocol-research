# Economy rejected-path field access (2026-09-15)

## Scope

This pass covers the evidence-gated legacy commerce handlers:

- `SellItem`
- `OnSell`
- `OnBuy`

## Change

- Kept the existing exact numeric-field schema gates.
- Replaced post-gate `server.RpcField` reads with direct reads from the
  already-validated `ctx.RPC.Fields` entries.
- Preserved the fail-closed behavior: client-supplied price, quantity, slot,
  or shop identity is not treated as authoritative and no commerce mutation
  or success response is emitted.

The direct reads avoid the compatibility helper's default-zero behavior after
validation and make the rejection log reflect the parsed signed native values.

## Verification

No test file was added or retained.

