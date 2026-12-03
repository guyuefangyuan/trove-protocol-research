# `UpgradeSetBonuses` evidence gate (2026-09-16)

`UpgradeSetBonuses` remains registered and fail-closed. The IDA reference at
`0xFBF334` identifies the native name/data object, but does not prove the
request serializer, set-bonus catalog, cost, authorization, durable state
change, or native result callback.

The handler therefore performs no guessed mutation and sends no success
acknowledgement.
