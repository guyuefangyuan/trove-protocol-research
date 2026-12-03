# `giveitem` client-grant evidence gate (2026-09-17)

## Conclusion

Keep the client-originated `giveitem` route fail-closed. Accepting arbitrary client-supplied item grants would bypass the authoritative inventory, reward, crafting, marketplace, and persistence paths.

## Evidence boundary

The installed 1.0.1110 client proves that the `giveitem` name exists and reaches client-side/debug-oriented code, but the available evidence does not establish a production server request schema, caller authorization rule, item-source validation contract, durable mutation sequence, or success response. A printable method name alone is not sufficient evidence for an authoritative grant transaction.

## Server behavior

`handlers/inventory.go` validates only the matching RPC context and rejects the request. It does not parse speculative grant fields, create items, change quantities, bypass inventory capacity, write persistence, or emit a fabricated acknowledgement. Legitimate item acquisition remains restricted to verified server-owned reward and transaction paths.

## Verification

No source-code behavior change was required. This record replaces corrupted Markdown text. No test source file was created or retained.
