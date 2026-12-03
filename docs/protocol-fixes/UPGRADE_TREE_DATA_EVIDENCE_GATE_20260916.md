# `UpgradeTreeData` evidence gate (2026-09-16)

`UpgradeTreeData` remains registered and fail-closed. IDA resolves the name
at `0xA998C0` as a data reference only. The available client evidence does
not jointly establish field order, tree/node permissions, prices, durable
unlock semantics, or a success/failure response.

The handler accepts no inferred schema and performs no progression mutation.
