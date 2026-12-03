# `UpgradeNode` evidence gate (2026-09-16)

`UpgradeNode` remains registered and fail-closed. The available IDA
references (`0x9E5B20`, `0xA997C0`) are native name/data initialization
references only; they do not establish a complete node identifier layout,
unlock graph, cost, permission, durable mutation, or response schema.

The handler therefore rejects without unlocking a node or sending an
invented acknowledgement.
