# `RequestApplyUnlockOptions` evidence gate (2026-09-17)

## Conclusion

Keep `RequestApplyUnlockOptions` registered but fail-closed. The installed 1.0.1110 client references establish lock-box upgrade user-interface behavior, not a complete authoritative server transaction.

## Evidence boundary

The available reference to `RequestApplyUnlockOptions` occurs in the `LockBoxUpgradeUI` flow. The observed client logic does not verify the complete request schema, unlock-option identifiers, key or free-upgrade entitlement checks, resource-consumption rules, durable account mutation, concurrency behavior, or response contract. In particular, the evidence does not authorize emitting `OnUpgradeKey`, `OnUpgradeFree`, or another guessed acknowledgement.

## Server behavior

The registered handler validates only the matching RPC context and rejects the operation as non-authoritative. It does not parse speculative option fields, consume keys or currency, grant unlocks, modify inventory or account persistence, or send a fabricated success response.

## Verification

No source-code behavior change was required. This record replaces corrupted Markdown text. No test source file was created or retained.
