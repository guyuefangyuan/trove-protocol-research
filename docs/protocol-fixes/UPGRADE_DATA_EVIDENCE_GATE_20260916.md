# `UpgradeData` evidence gate (2026-09-16)

`UpgradeData` remains registered and fail-closed. IDA resolves the client
name at `0x5F9560` as a data reference only; no complete request field
layout, authoritative upgrade table, permission rule, persistence mutation,
or response schema is established.

The handler validates the RPC context and rejects without interpreting
unverified fields or emitting a fabricated success response.
