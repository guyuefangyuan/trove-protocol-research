# Legacy rejection argument-read cleanup (2026-09-15)

## Scope

This record covers legacy RPC handlers that remain intentionally
fail-closed because the installed 1.0.1110 client evidence does not provide a
complete authoritative cost, state-machine, or response contract:

- `CancelListingInternal`
- `EnterPortal`
- `OnJoinMember`
- `SwapAbilityInfo`
- `UpgradeTreeData`
- `itemupgradepicknewstats`
- `UpgradeStat`
- `UpgradeNode`

`EquipAppearanceServer` was also checked in this pass. Its existing
`parseAppearancePath` gate already requires exactly one native string, matching
the verified `sub_9DFB00` call to the string serializer `sub_ACE1A0`.

## Evidence boundary

The available IDA records for the listed legacy names either expose only the
RPC symbol/registration or show an internal request-building path without a
complete, unambiguous wire schema. In particular, `CancelListingInternal`
contains internal request and sequence values, but the evidence does not prove
that the legacy handler receives one plain listing ID.

No unsupported handler is allowed to infer a field value through
`server.RpcField`, whose compatibility behavior returns a default zero for
missing fields.

## Change

- Removed default-value `server.RpcField` reads from the eight unsupported
  handlers.
- Kept each route fail-closed through `rejectLegacyAction`.
- Updated rejection reasons to state that the native argument schema is not
  verified where applicable.
- Preserved the existing strict appearance-path validation for
  `EquipAppearanceServer`.
- No marketplace, portal, party, ability, upgrade, stat, or reroll state is
  created, persisted, or acknowledged by these routes.

## Verification

No test file was added or retained. The repository has no Go `*_test.go` files
in the server module.

```text
gofmt -w handlers/extended.go handlers/misc.go
go vet ./server ./handlers
go build ./...
```

All three commands completed successfully.
