# `inventory_transfermultipleitems` evidence gate refresh (2026-09-17)

## Conclusion

Keep the registered route fail-closed. The installed 1.0.1110 client evidence identifies an input action, not a verified server-side batch inventory RPC schema.

## Verified client evidence

- The lowercase string `inventory_transfermultipleitems` at `0xFD7664` has only two data references inside `sub_42C3B0`. That function builds the lowercase input-action lookup table.
- `sub_42BD30` maps action index `87` to `Inventory_TransferMultipleItems`.
- `sub_B7EB30` registers `$InputAction_Inventory_TransferMultipleItems` with display/action name `InventoryTransferMultipleItems` and action index `87`.
- `sub_4036D0` binds `UI_ControllerButton_A` to `InventoryTransferMultipleItems`.
- These references establish user-interface and input routing only. They do not establish a network request constructor, field count or ordering, source and destination container semantics, atomic mutation rules, or a success response.

## Server boundary

- `handlers/inventory.go` validates that the request has the matching RPC context and then rejects it as non-authoritative.
- It does not parse speculative fields, move or remove inventory items, or emit a fabricated acknowledgement.
- The verified single-item inventory transfer path remains separate and is not generalized into an unsupported batch transaction.

## Verification

No source-code behavior changed because the evidence supports the existing fail-closed boundary. This record replaces the previously corrupted Markdown text. No test source file was created or retained.
