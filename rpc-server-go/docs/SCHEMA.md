# RPC registry — generated from the 60 audit records

Regenerate with `troveserver -transport=dump > docs/registry.json`.

| # | Method | Transport | Component | Schema | Gate | Record |
|---|---|---|---|---|---|---|
| 1 | `AddGemStatBonus` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 2 | `Cancel` | legacy |  | `[]` | one-way | LEGACY_CANCEL_ONEWAY_NOOP_20260916.md |
| 3 | `CancelFishing` | legacy |  | `[]` | one-way | LEGACY_CANCEL_FISHING_ONEWAY_NOOP_20260917.md |
| 4 | `CancelInteractionRPC` | legacy+framed |  | `[]` | one-way | FRAMED_CANCEL_INTERACTION_ZERO_FIELD_GATE_20260917.md |
| 5 | `CancelListingInternal` | legacy |  | `[opaque8, numeric]` | implemented | MARKETPLACE_CORRELATION_LOCAL_INDEX_FIX_20260916.md |
| 6 | `EnterAdventureMode` | legacy |  | `<unverified>` | context-only | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 7 | `EnterPortal` | legacy |  | `<unverified>` | context-only | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 8 | `EquipAppearanceServer` | legacy |  | `[string]` | reject | LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md |
| 9 | `EquipCurrentMountMovementType` | legacy |  | `<unverified>` | context-only | LEGACY_MOUNT_MOVEMENT_INPUT_GATE_20260916.md |
| 10 | `EquippedModuleInventory` | legacy |  | `<unverified>` | context-only | DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md |
| 11 | `EquippingDecayableStack` | legacy |  | `<unverified>` | context-only | DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md |
| 12 | `GemForge` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 13 | `GiveTo` | legacy |  | `[numeric, numeric, numeric, numeric, numeric]` | implemented | LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md |
| 14 | `InvitePlayerToPVPTeam` | legacy |  | `<unverified>` | context-only | LEGACY_SOCIAL_PVP_MUTATION_DURABILITY_20260915.md |
| 15 | `JoinPlayer` | legacy |  | `<unverified>` | server-to-client | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 16 | `MoveGemUpgrade` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 17 | `OnBuy` | legacy |  | `[numeric]` | implemented | ONBUY_LOCAL_INDEX_EVIDENCE_GATE_20260917.md |
| 18 | `OnClaim` | legacy |  | `[string]` | implemented | MARKETPLACE_ESCROW_ORDER_FIX_20260916.md |
| 19 | `OnClaimAll` | legacy |  | `[]` | implemented | MARKETPLACE_ESCROW_ORDER_FIX_20260916.md |
| 20 | `OnEnterWorld` | legacy |  | `<unverified>` | server-to-client | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 21 | `OnInvited` | legacy |  | `<unverified>` | server-to-client | LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md |
| 22 | `OnJoinMember` | legacy |  | `<unverified>` | server-to-client | LEGACY_REJECTION_ARGUMENT_READ_CLEANUP_20260915.md |
| 23 | `OnJoinPVPResponse` | legacy |  | `[opaque8, opaque8, string, plain_uint32]` | reject | SOCIAL_ON_JOIN_PVP_RESPONSE_SCHEMA_GATE_20260916.md |
| 24 | `OnJoinWorld` | legacy |  | `<unverified>` | server-to-client | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 25 | `OnSell` | legacy |  | `[numeric, numeric, numeric]` | implemented | MARKETPLACE_ESCROW_ORDER_FIX_20260916.md |
| 26 | `ReceiveItemRPCFromClient` | legacy |  | `<unverified>` | context-only | LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md |
| 27 | `RepairGem` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 28 | `RequestAdventure` | legacy+framed |  | `[string, opaque8]` | reject | WORLD_REQUEST_ADVENTURE_ENTITY_SCHEMA_20260916.md |
| 29 | `RequestApplyUnlockOptions` | legacy |  | `<unverified>` | context-only | LEGACY_REQUEST_APPLY_UNLOCK_OPTIONS_EVIDENCE_GATE_20260916.md |
| 30 | `RequestBalanceUpdate` | legacy+framed | 83 | `[]` | one-way | ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md |
| 31 | `RequestBomberRoyale` | legacy |  | `<unverified>` | context-only | WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md |
| 32 | `RequestBomberRoyaleSession` | legacy |  | `[]` | reject | WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md |
| 33 | `RequestClubHQOptOutStatus` | legacy |  | `[opaque8]` | reject | WORLD_CLUB_HQ_OPTOUT_OPAQUE8_GATE_20260916.md |
| 34 | `RequestEntitlementRefresh` | legacy+framed | 83 | `[opaque8, string, string]` | one-way | ECONOMY_LEGACY_ENTITLEMENT_REFRESH_ONEWAY_20260916.md |
| 35 | `RequestImmediateRespawn` | legacy+framed |  | `[]` | implemented | FRAMED_REQUEST_IMMEDIATE_RESPAWN_ZERO_FIELD_GATE_20260917.md |
| 36 | `RequestPVPSession` | legacy+framed |  | `[]` | reject | FRAMED_REQUEST_PVP_SESSION_ZERO_FIELD_GATE_20260916.md |
| 37 | `RequestPaymentMethods` | legacy+framed | 83 | `[]` | implemented | ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md |
| 38 | `RequestProductList` | legacy+framed | 83 | `[string]` | implemented | ECONOMY_LEGACY_PRODUCT_LIST_CALLBACK_20260916.md |
| 39 | `RequestPurchase` | legacy+framed | 83 | `[string, string, numeric]` | implemented | ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md |
| 40 | `RequestRedraw` | legacy |  | `[]` | one-way | LEGACY_REQUEST_REDRAW_NOOP_FIX_20260916.md |
| 41 | `RequestRewards` | legacy |  | `<unverified>` | context-only | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 42 | `RequestSpecificWorld` | legacy+framed |  | `[opaque8]` | reject | WORLD_REQUEST_SPECIFIC_WORLD_OPAQUE8_GATE_20260916.md |
| 43 | `RequestState` | legacy |  | `<unverified>` | context-only | FINAL_REMAINING_LEGACY_AUDIT_20260915.md |
| 44 | `RequestSteamPurchase` | legacy+framed | 83 | `[string, string, opaque8, plain_uint32]` | implemented | ECONOMY_COMPONENT_GATE_AND_STEAM_FAILURE_20260916.md |
| 45 | `RequestSteamPurchaseCancel` | legacy+framed | 83 | `[opaque8, opaque8, plain_uint32]` | one-way | ECONOMY_LEGACY_STEAM_FINALIZE_CANCEL_ONEWAY_20260916.md |
| 46 | `RequestSteamPurchaseFinalize` | legacy+framed | 83 | `[opaque8, opaque8, plain_uint32]` | one-way | ECONOMY_LEGACY_STEAM_FINALIZE_CANCEL_ONEWAY_20260916.md |
| 47 | `RequestStoreURL` | legacy+framed | 83 | `[string]` | implemented | ECONOMY_FRAMED_STORE_URL_CALLBACK_20260916.md |
| 48 | `RequestSwitchCategory` | legacy |  | `[string]` | one-way | LEGACY_REQUEST_SWITCH_CATEGORY_PRESENTATION_NOOP_20260916.md |
| 49 | `RequestTransition` | legacy |  | `<unverified>` | context-only | WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md |
| 50 | `ReselectGemStats` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 51 | `RespondToPVPInvite` | legacy |  | `<unverified>` | context-only | LEGACY_SOCIAL_PVP_MUTATION_DURABILITY_20260915.md |
| 52 | `SellItem` | legacy |  | `[numeric, numeric, numeric]` | implemented | MARKETPLACE_ESCROW_ORDER_FIX_20260916.md |
| 53 | `SwapAbilityInfo` | legacy |  | `<unverified>` | context-only | SWAP_ABILITY_INFO_EVIDENCE_GATE_20260916.md |
| 54 | `SwappedDecayableStack` | legacy |  | `<unverified>` | context-only | DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md |
| 55 | `TakeFrom` | legacy |  | `[numeric, numeric, numeric, numeric, numeric]` | implemented | LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md |
| 56 | `UnequipAppearanceServer` | legacy |  | `[string]` | reject | LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md |
| 57 | `UpdateFeaturedProduct` | framed | 83 | `<unverified>` | context-only | ECONOMY_FRAMED_TRANSPORT_EVIDENCE_GATE_20260915.md |
| 58 | `Upgrade` | legacy |  | `[numeric] **or** [string]` | reject | LEGACY_UPGRADE_ARGUMENT_SCHEMA_GATE_20260915.md |
| 59 | `UpgradeAllStats` | legacy |  | `<unverified>` | context-only | UPGRADE_ALL_STATS_EVIDENCE_GATE_20260916.md |
| 60 | `UpgradeData` | legacy |  | `<unverified>` | context-only | UPGRADE_DATA_EVIDENCE_GATE_20260916.md |
| 61 | `UpgradeGems` | legacy+framed |  | `<unverified>` | context-only | GEM_PROTOCOL_EVIDENCE_GATE_20260916.md |
| 62 | `UpgradeItem` | legacy |  | `[numeric, numeric, string, opaque8] **or** [numeric, numeric, numeric, opaque8, string, numeric]` | reject | LEGACY_UPGRADE_ARGUMENT_SCHEMA_GATE_20260915.md |
| 63 | `UpgradeNode` | legacy |  | `<unverified>` | context-only | UPGRADE_NODE_EVIDENCE_GATE_20260916.md |
| 64 | `UpgradeSetBonuses` | legacy |  | `<unverified>` | context-only | UPGRADE_SET_BONUSES_EVIDENCE_GATE_20260916.md |
| 65 | `UpgradeStat` | legacy |  | `<unverified>` | context-only | UPGRADE_STAT_EVIDENCE_GATE_20260916.md |
| 66 | `UpgradeTreeData` | legacy |  | `<unverified>` | context-only | UPGRADE_TREE_DATA_EVIDENCE_GATE_20260916.md |
| 67 | `giveitem` | legacy |  | `<unverified>` | context-only | LEGACY_GIVEITEM_DEBUG_GATE_20260916.md |
| 68 | `inventory_transfermultipleitems` | legacy |  | `<unverified>` | context-only | LEGACY_INVENTORY_MULTIPLE_ITEMS_DEBUG_GATE_20260916.md |
| 69 | `itemupgrade` | legacy |  | `<unverified>` | context-only | UPGRADE_ITEMUPGRADE_EVIDENCE_GATE_20260916.md |
| 70 | `itemupgradepicknewstats` | legacy |  | `<unverified>` | context-only | ITEMUPGRADE_PICK_NEW_STATS_EVIDENCE_GATE_20260916.md |
