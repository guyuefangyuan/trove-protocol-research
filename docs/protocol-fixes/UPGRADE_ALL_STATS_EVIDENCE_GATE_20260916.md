# `UpgradeAllStats` evidence gate (2026-09-16)

`UpgradeAllStats` remains registered and fail-closed. The IDA string/data
reference at `0x1026954` proves the operation name, not its request fields,
aggregate price, permission checks, durable mutation, or native ACK.

The handler does not infer an all-stat transaction and emits no success
response.
