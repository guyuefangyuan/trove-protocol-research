# `UpgradeStat` evidence gate (2026-09-16)

`UpgradeStat` remains registered and fail-closed. IDA identifies the native
name/data reference at `0x1026AB4`, but no complete request serializer,
stat-cost table, eligibility rule, persistence operation, or response payload
is available from the current evidence.

The handler validates only the dispatch context and rejects before any stat
or currency change.
