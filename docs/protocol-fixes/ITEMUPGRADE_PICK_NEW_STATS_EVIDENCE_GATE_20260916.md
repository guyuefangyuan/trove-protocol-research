# `itemupgradepicknewstats` evidence gate (2026-09-16)

`itemupgradepicknewstats` remains registered and fail-closed. IDA resolves
the native name/data reference at `0x102AAA0`, but the current evidence does
not establish the selected-stat field layout, reroll candidate pool,
weighted/random rule, price, durable replacement semantics, or response
payload.

The handler rejects without persisting a selected stat or sending a false
reroll success acknowledgement.
