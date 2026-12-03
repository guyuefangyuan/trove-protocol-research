# `EquipCurrentMountMovementType` evidence gate (2026-09-17)

## Conclusion

Keep `EquipCurrentMountMovementType` registered but fail-closed. The installed 1.0.1110 client evidence identifies mount movement selection and client-local presentation logic, but it does not establish a complete authoritative server transaction.

## Evidence boundary

The available client references do not verify the native request field count and ordering, movement-type catalog identifiers, mount ownership checks, compatibility rules, durable player-state field, component synchronization sequence, or acknowledgement schema. The server therefore must not infer these semantics from an input or display name.

## Server behavior

`handlers/misc.go` validates that the request has the matching RPC context, records the entity for diagnostics, and rejects the action as non-authoritative. It does not parse speculative movement identifiers, alter the selected mount, mutate movement capabilities, write persistence, or emit a fabricated acknowledgement.

## Verification

No source-code behavior change was required. This record replaces corrupted Markdown text. No test source file was created or retained.
