# Final remaining legacy protocol audit (2026-09-15)

## Result

The remaining known legacy routes were reviewed after the silent-route
context gate was added. No route with incomplete evidence is allowed to
mutate authoritative state or emit a fabricated success response. Known
one-way notifications now also require a complete dispatch context before
they are accepted or rejected.

## Completed evidence-backed work

- Strict argument gates are present for the verified legacy schemas used by
  world, social, inventory, appearance, economy, and cancellation routes.
- `CancelListingInternal` is now verified as `[opaque8, numeric]`.
- Inventory transfer and swap routes use the verified native field layouts and
  authoritative inventory mutations.
- Framed world movement, adventure entry, portal travel, and gameplay
  replication remain owned by their existing framed state machines.
- `CancelInteractionRPC` is accepted by the legacy handler only with an empty
  body and complete session/message context; it remains a one-way
  no-response signal.

## Deliberately fail-closed routes

The following groups still lack one or more authoritative contracts and
therefore remain rejection paths:

- Marketplace, commerce, payment, entitlement, and reward callbacks:
  `CancelListingInternal`, `SellItem`, `OnSell`, `OnBuy`, `OnClaim`,
  `OnClaimAll`, and the payment/store routes.
- Upgrade, gem, reroll, node, ability, and set-bonus operations:
  `Upgrade`, `UpgradeItem`, `itemupgrade`, `UpgradeData`,
  `UpgradeSetBonuses`, `UpgradeTreeData`, `UpgradeStat`, `UpgradeAllStats`,
  `UpgradeNode`, `SwapAbilityInfo`, `itemupgradepicknewstats`,
  `RepairGem`, `AddGemStatBonus`, `MoveGemUpgrade`, `ReselectGemStats`,
  and `GemForge`.
- World, portal, party, PVP, and mode transitions whose framed lifecycle
  already owns the operation:
  `EnterPortal`, `EnterAdventureMode`, `RequestTransition`,
  `RequestSpecificWorld`, `OnEnterWorld`, `OnJoinWorld`, `OnJoinMember`,
  `JoinPlayer`, `OnJoinPVPResponse`, `RequestPVPSession`,
  `RequestBomberRoyale`, and `RequestBomberRoyaleSession`; the
  client-originated legacy `OnInvited` notification is rejected.
- Routes whose native request layout or authoritative catalog is still
  incomplete:
  `inventory_transfermultipleitems`, `giveitem`,
  `EquipCurrentMountMovementType`, `RequestApplyUnlockOptions`,
  `RequestRedraw`, `RequestState`, `RequestClubHQOptOutStatus`,
  `RequestRewards`, `RequestSwitchCategory`, and `CancelFishing`.

## Evidence boundary

IDA records for the remaining entries expose registration, names, data
references, or partial internal helpers, but do not jointly prove the
complete request fields, authorization rules, durable mutation, and native
success/failure response. In particular, input-command registration is not
treated as proof of an RPC wire schema. `OnInvited` is a client-side
notification receiver, and `ReceiveItemRPCFromClient` is authoritative only
on framed component 202; neither is a valid legacy mutation request.

No guessed field, fee, state transition, ACK, or backend result was added.
No test file was added or retained.

## Verification

Final verification is limited to:

```text
gofmt
go vet ./server ./handlers
go build ./...
```
