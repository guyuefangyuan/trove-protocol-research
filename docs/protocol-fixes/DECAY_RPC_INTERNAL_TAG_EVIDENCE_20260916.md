# Decay RPC internal-tag evidence boundary (2026-09-17)

## Conclusion

Keep `EquippedModuleInventory`, `EquippingDecayableStack`, and `SwappedDecayableStack` registered but fail-closed. The available client evidence identifies internal decay helper names, not client-authoritative wire transactions.

## Verified evidence

- `EquippedModuleInventory` at `0x61C9A0` returns a name constant and does not establish a network constructor or dispatcher.
- `EquippingDecayableStack` and `SwappedDecayableStack` are referenced by the internal helper at `0x8F5DD0`, which is reached from the local `EquipItem` flow at `0x93D8B0`.
- The two names are passed to `sub_A674D0` as internal event tags for local decayable-stack handling.
- The current server item model has no verified original durability or energy fields for this client feature.

## Server boundary

The handlers log non-sensitive field summaries and reject the request without parsing speculative slots, quantities, durability, or energy; mutating inventory, equipment, or persistence; or emitting a fabricated acknowledgement.

## Verification

No behavior change was required. No test source file was created or retained.
