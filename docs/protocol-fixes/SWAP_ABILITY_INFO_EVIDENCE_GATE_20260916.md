# `SwapAbilityInfo` evidence gate (2026-09-16)

`SwapAbilityInfo` remains registered and fail-closed. IDA references at
`0x8DD550` and `0xA2D050` identify native name/object initialization, but do
not prove the request fields, ability-loadout authorization, replacement
semantics, persistence model, or success response.

The handler performs no ability mutation and emits no guessed result.
