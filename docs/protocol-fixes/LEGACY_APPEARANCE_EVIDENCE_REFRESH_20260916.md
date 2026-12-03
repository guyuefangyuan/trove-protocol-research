# Appearance RPC evidence refresh (2026-09-17)

## Verified schema

- `0x9DFB00` serializes `EquipAppearanceServer` with exactly one string path.
- `0x9E0080` serializes `UnequipAppearanceServer` with exactly one string path.
- Client flows at `0x9E01A0`, `0x9DFDC0`, `0x9A5350`, and `0x9A5E90` establish local validation and component updates, but not the server ownership ledger, slot mapping, restore rules, or response contract.

## Server boundary

`parseAppearancePath` strictly validates one non-empty native string. Both handlers then remain fail-closed: they do not mutate items, equipment, collections, or persistence and do not send a guessed acknowledgement until ownership and synchronization semantics are verified.

## Verification

No behavior change was required. No test source file was created or retained.
