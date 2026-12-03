package schema

import (
	"fmt"
	"sort"
	"sync"

	"trove/rpcserver/protocol"
)

// Short aliases keep the registry readable.
var (
	n  = protocol.KindNumeric
	u  = protocol.KindUint32
	op = protocol.KindOpaque8
	s  = protocol.KindString
)

// registry is the authoritative list. Every entry names its audit record.
//
// Sources are the 61 Markdown files in 宝藏世界/protocol-fixes. Where a record
// says a route stays fail-closed, Gate is GateReject (schema gate then
// OnError). Where a record says a validated request is consumed as one-way
// transport, Gate is GateOneWay. Only records that describe a completed,
// authoritative transaction use GateImplemented.
var registry = []RPC{
	// ------------------------------------------------------------------
	// World / adventure / PVP entry
	// ------------------------------------------------------------------
	{
		Name:      "RequestAdventure",
		Transport: Legacy | Framed,
		Schema:    []protocol.Kind{s, op},
		Gate:      GateReject,
		Doc:       "WORLD_REQUEST_ADVENTURE_ENTITY_SCHEMA_20260916.md",
		Reason:    "exact [string, opaque8] order from sub_BB0AF0; framed world-destination lifecycle owns adventure entry",
	},
	{
		Name:      "RequestSpecificWorld",
		Transport: Legacy | Framed,
		Schema:    []protocol.Kind{op},
		Gate:      GateReject,
		Doc:       "WORLD_REQUEST_SPECIFIC_WORLD_OPAQUE8_GATE_20260916.md",
		Reason:    "target is the type-3 eight-byte entity field, not a numeric world id; lifecycle owns selection",
	},
	{
		Name:      "RequestClubHQOptOutStatus",
		Transport: Legacy,
		Schema:    []protocol.Kind{op},
		Gate:      GateReject,
		Doc:       "WORLD_CLUB_HQ_OPTOUT_OPAQUE8_GATE_20260916.md",
		Reason:    "0x9A3430 serialises one opaque8 entity; no entitlement state or verified response exists",
	},
	{
		Name:      "RequestPVPSession",
		Transport: Legacy | Framed,
		Schema:    []protocol.Kind{},
		Gate:      GateReject,
		Doc:       "FRAMED_REQUEST_PVP_SESSION_ZERO_FIELD_GATE_20260916.md",
		Reason:    "0xBAB9E0 dispatches an empty request; no PVP session is created server-side",
	},
	{
		Name:      "RequestBomberRoyaleSession",
		Transport: Legacy,
		Schema:    []protocol.Kind{},
		Gate:      GateReject,
		Doc:       "WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "constructor only initialises an empty body; no session mutation contract",
	},
	{
		Name:      "RequestBomberRoyale",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "no reliable 1.0.1110 request schema was available",
	},
	{
		Name:      "RequestTransition",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "WORLD_SOCIAL_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "left unchanged because no reliable 1.0.1110 request schema was available",
	},
	{
		Name:      "RequestState",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "native request layout incomplete",
	},
	{
		Name:      "RequestRewards",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "native request layout incomplete",
	},
	{
		Name:      "EnterPortal",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "framed lifecycle owns portal travel; no legacy field layout proven",
	},
	{
		Name:      "EnterAdventureMode",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "framed lifecycle owns adventure mode entry",
	},
	{
		Name:      "OnJoinPVPResponse",
		Transport: Legacy,
		Schema:    []protocol.Kind{op, op, s, u},
		Gate:      GateReject,
		Doc:       "SOCIAL_ON_JOIN_PVP_RESPONSE_SCHEMA_GATE_20260916.md",
		Reason:    "0x506520 serialises [opaque8, opaque8, string, plain uint32]; membership owned by framed state machine",
	},
	{
		Name:      "OnEnterWorld",
		Transport: Legacy,
		Gate:      GateServerToClient,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "server-originated world entry notification",
	},
	{
		Name:      "OnJoinWorld",
		Transport: Legacy,
		Gate:      GateServerToClient,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "server-originated world join notification",
	},
	{
		Name:      "OnJoinMember",
		Transport: Legacy,
		Gate:      GateServerToClient,
		Doc:       "LEGACY_REJECTION_ARGUMENT_READ_CLEANUP_20260915.md",
		Reason:    "server notification; inbound client request rejected",
	},
	{
		Name:      "JoinPlayer",
		Transport: Legacy,
		Gate:      GateServerToClient,
		Doc:       "FINAL_REMAINING_LEGACY_AUDIT_20260915.md",
		Reason:    "server-originated player join notification",
	},
	{
		Name:      "OnInvited",
		Transport: Legacy,
		Gate:      GateServerToClient,
		Doc:       "LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md",
		Reason:    "constructed as a server notification and consumed by the client notification dispatcher",
	},

	// ------------------------------------------------------------------
	// Economy / commerce (framed component 83)
	// ------------------------------------------------------------------
	{
		Name:      "RequestProductList",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{s},
		Gate:      GateImplemented,
		Doc:       "ECONOMY_LEGACY_PRODUCT_LIST_CALLBACK_20260916.md",
		Reason:    "one string; HandleProductBookResponse carries one type-4 starter catalogue payload",
	},
	{
		Name:      "RequestPurchase",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{s, s, n},
		Gate:      GateImplemented,
		Doc:       "ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md",
		Reason:    "valid request receives status-1 HandlePurchaseUpdate; no price, debit, order or entitlement",
	},
	{
		Name:      "RequestSteamPurchase",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{s, s, op, u},
		Gate:      GateImplemented,
		Doc:       "ECONOMY_COMPONENT_GATE_AND_STEAM_FAILURE_20260916.md",
		Reason:    "status-1 HandlePurchaseUpdate failure callback; no Steam order or authorization",
	},
	{
		Name:      "RequestSteamPurchaseFinalize",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{op, op, u},
		Gate:      GateOneWay,
		Doc:       "ECONOMY_LEGACY_STEAM_FINALIZE_CANCEL_ONEWAY_20260916.md",
		Reason:    "0xC49D40 writes two type-3 fields then one type-1; server creates no Steam order to complete",
	},
	{
		Name:      "RequestSteamPurchaseCancel",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{op, op, u},
		Gate:      GateOneWay,
		Doc:       "ECONOMY_LEGACY_STEAM_FINALIZE_CANCEL_ONEWAY_20260916.md",
		Reason:    "same native layout as finalize; consumed as one-way transport",
	},
	{
		Name:      "RequestStoreURL",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{s},
		Gate:      GateImplemented,
		Doc:       "ECONOMY_FRAMED_STORE_URL_CALLBACK_20260916.md",
		Reason:    "one string; HandleStoreURL replies only with an administrator-configured absolute HTTP(S) URL",
	},
	{
		Name:      "RequestPaymentMethods",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{},
		Gate:      GateImplemented,
		Doc:       "ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md",
		Reason:    "empty MTXPaymentMethods object is a valid zero-method response",
	},
	{
		Name:      "RequestEntitlementRefresh",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{op, s, s},
		Gate:      GateOneWay,
		Doc:       "ECONOMY_LEGACY_ENTITLEMENT_REFRESH_ONEWAY_20260916.md",
		Reason:    "0xC49DD0 writes [opaque8, string, string]; no dedicated response exists, so consume as one-way",
	},
	{
		Name:      "RequestBalanceUpdate",
		Transport: Legacy | Framed,
		Component: ComponentCommerce,
		Schema:    []protocol.Kind{},
		Gate:      GateOneWay,
		Doc:       "ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "empty request, kept one-way/fail-closed; no balance is fabricated",
	},
	{
		Name:      "UpdateFeaturedProduct",
		Transport: Framed,
		Component: ComponentCommerce,
		Gate:      GateContextOnly,
		Doc:       "ECONOMY_FRAMED_TRANSPORT_EVIDENCE_GATE_20260915.md",
		Reason:    "transport recognised; no verified product mutation",
	},

	// ------------------------------------------------------------------
	// Marketplace
	// ------------------------------------------------------------------
	{
		Name:      "SellItem",
		Transport: Legacy,
		Schema:    []protocol.Kind{n, n, n},
		Gate:      GateImplemented,
		Doc:       "MARKETPLACE_ESCROW_ORDER_FIX_20260916.md",
		Reason:    "verified [numeric, numeric, numeric] legacy request; escrows a server-owned item snapshot",
	},
	{
		Name:      "OnSell",
		Transport: Legacy,
		Schema:    []protocol.Kind{n, n, n},
		Gate:      GateImplemented,
		Doc:       "MARKETPLACE_ESCROW_ORDER_FIX_20260916.md",
		Reason:    "same request schema as SellItem",
	},
	{
		Name:      "OnBuy",
		Transport: Legacy,
		Schema:    []protocol.Kind{n},
		Gate:      GateImplemented,
		Doc:       "ONBUY_LOCAL_INDEX_EVIDENCE_GATE_20260917.md",
		Reason:    "single numeric treated as durable listing id; local-index semantics unproven",
	},
	{
		Name:      "OnClaim",
		Transport: Legacy,
		Schema:    []protocol.Kind{s},
		Gate:      GateImplemented,
		Doc:       "MARKETPLACE_ESCROW_ORDER_FIX_20260916.md",
		Reason:    "one string claim token",
	},
	{
		Name:      "OnClaimAll",
		Transport: Legacy,
		Schema:    []protocol.Kind{},
		Gate:      GateImplemented,
		Doc:       "MARKETPLACE_ESCROW_ORDER_FIX_20260916.md",
		Reason:    "zero-field batch claim; one typed callback per row",
	},
	{
		Name:      "CancelListingInternal",
		Transport: Legacy,
		Schema:    []protocol.Kind{op, n},
		Gate:      GateImplemented,
		Doc:       "MARKETPLACE_CORRELATION_LOCAL_INDEX_FIX_20260916.md",
		Reason:    "correlation token is not a durable id; the numeric is a client-local index resolved through an explicit mapping",
	},

	// ------------------------------------------------------------------
	// Inventory
	// ------------------------------------------------------------------
	{
		Name:      "TakeFrom",
		Transport: Legacy,
		Schema:    []protocol.Kind{n, n, n, n, n},
		Gate:      GateImplemented,
		Doc:       "LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md",
		Reason:    "verified five-field single-transfer parser; container/entity/slot/quantity checks",
	},
	{
		Name:      "GiveTo",
		Transport: Legacy,
		Schema:    []protocol.Kind{n, n, n, n, n},
		Gate:      GateImplemented,
		Doc:       "LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md",
		Reason:    "same five-field parser, name-bound so TakeFrom bodies cannot cross over",
	},
	{
		Name:      "inventory_transfermultipleitems",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_INVENTORY_MULTIPLE_ITEMS_DEBUG_GATE_20260916.md",
		Reason:    "evidence proves an input action (index 87), not a network RPC schema",
	},
	{
		Name:      "giveitem",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_GIVEITEM_DEBUG_GATE_20260916.md",
		Reason:    "client-originated arbitrary grant; accepting it would bypass authoritative inventory",
	},
	{
		Name:      "ReceiveItemRPCFromClient",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md",
		Reason:    "component-202 framed transport is the only authoritative item path",
	},
	{
		Name:      "EquippedModuleInventory",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md",
		Reason:    "0x61C9A0 returns a name constant; no network constructor or dispatcher",
	},
	{
		Name:      "EquippingDecayableStack",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md",
		Reason:    "internal event tag for local decayable-stack handling, not a client-authoritative wire transaction",
	},
	{
		Name:      "SwappedDecayableStack",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "DECAY_RPC_INTERNAL_TAG_EVIDENCE_20260916.md",
		Reason:    "same internal helper at 0x8F5DD0 as EquippingDecayableStack; no durability or energy model exists",
	},

	// ------------------------------------------------------------------
	// Upgrade / gem / ability
	// ------------------------------------------------------------------
	{
		Name:      "Upgrade",
		Transport: Legacy,
		Schema:    []protocol.Kind{n},
		Alt:       [][]protocol.Kind{{s}},
		Gate:      GateReject,
		Doc:       "LEGACY_UPGRADE_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "two verified constructors (numeric serializer and string serializer); cost/mutation/response unproven",
	},
	{
		Name:      "UpgradeItem",
		Transport: Legacy,
		Schema:    []protocol.Kind{n, n, s, op},
		Alt:       [][]protocol.Kind{{n, n, n, op, s, n}},
		Gate:      GateReject,
		Doc:       "LEGACY_UPGRADE_ARGUMENT_SCHEMA_GATE_20260915.md",
		Reason:    "two verified constructor shapes; cost, bounds, mutation and response unproven",
	},
	{
		Name:      "itemupgrade",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_ITEMUPGRADE_EVIDENCE_GATE_20260916.md",
		Reason:    "no complete request serializer, cost rule or callback",
	},
	{
		Name:      "itemupgradepicknewstats",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "ITEMUPGRADE_PICK_NEW_STATS_EVIDENCE_GATE_20260916.md",
		Reason:    "selected-stat layout and reroll pool unproven",
	},
	{
		Name:      "UpgradeData",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_DATA_EVIDENCE_GATE_20260916.md",
		Reason:    "data reference only; no field layout or table",
	},
	{
		Name:      "UpgradeSetBonuses",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_SET_BONUSES_EVIDENCE_GATE_20260916.md",
		Reason:    "name/data object only; no serializer or catalogue",
	},
	{
		Name:      "UpgradeTreeData",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_TREE_DATA_EVIDENCE_GATE_20260916.md",
		Reason:    "name resolves as a data reference only",
	},
	{
		Name:      "UpgradeStat",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_STAT_EVIDENCE_GATE_20260916.md",
		Reason:    "no serializer, cost table or persistence operation",
	},
	{
		Name:      "UpgradeAllStats",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_ALL_STATS_EVIDENCE_GATE_20260916.md",
		Reason:    "operation name only; no aggregate price or ACK",
	},
	{
		Name:      "UpgradeNode",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "UPGRADE_NODE_EVIDENCE_GATE_20260916.md",
		Reason:    "name/data initialisation references only",
	},
	{
		Name:      "SwapAbilityInfo",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "SWAP_ABILITY_INFO_EVIDENCE_GATE_20260916.md",
		Reason:    "no request fields or loadout authorization",
	},
	{
		Name:      "UpgradeGems",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "native message type proven, request order and economy tables not",
	},
	{
		Name:      "RepairGem",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "registered and evidence-gated; no guessed repair or ACK",
	},
	{
		Name:      "AddGemStatBonus",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "no authoritative stat-bonus contract",
	},
	{
		Name:      "MoveGemUpgrade",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "no authoritative move/upgrade contract",
	},
	{
		Name:      "ReselectGemStats",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "random pool and cost unproven",
	},
	{
		Name:      "GemForge",
		Transport: Legacy | Framed,
		Gate:      GateContextOnly,
		Doc:       "GEM_PROTOCOL_EVIDENCE_GATE_20260916.md",
		Reason:    "no forge contract or response payload",
	},

	// ------------------------------------------------------------------
	// Appearance / mount
	// ------------------------------------------------------------------
	{
		Name:      "EquipAppearanceServer",
		Transport: Legacy,
		Schema:    []protocol.Kind{s},
		Gate:      GateReject,
		Doc:       "LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md",
		Reason:    "0x9DFB00 serialises one non-empty string path; ownership ledger and response unproven",
	},
	{
		Name:      "UnequipAppearanceServer",
		Transport: Legacy,
		Schema:    []protocol.Kind{s},
		Gate:      GateReject,
		Doc:       "LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md",
		Reason:    "0x9E0080 serialises one string path; slot mapping and restore rules unproven",
	},
	{
		Name:      "EquipCurrentMountMovementType",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_MOUNT_MOVEMENT_INPUT_GATE_20260916.md",
		Reason:    "movement selection and client-local presentation only",
	},

	// ------------------------------------------------------------------
	// Fishing / UI / interaction / respawn
	// ------------------------------------------------------------------
	{
		Name:      "CancelFishing",
		Transport: Legacy,
		Schema:    []protocol.Kind{},
		Gate:      GateOneWay,
		Doc:       "LEGACY_CANCEL_FISHING_ONEWAY_NOOP_20260917.md",
		Reason:    "0x7C3880 emits field-count 0 / body-length 0; consumed as one-way no-op",
	},
	{
		Name:      "Cancel",
		Transport: Legacy,
		Schema:    []protocol.Kind{},
		Gate:      GateOneWay,
		Doc:       "LEGACY_CANCEL_ONEWAY_NOOP_20260916.md",
		Reason:    "0xA4A290 constructs an empty body; consumed as one-way no-op",
	},
	{
		Name:      "CancelInteractionRPC",
		Transport: Legacy | Framed,
		Schema:    []protocol.Kind{},
		Gate:      GateOneWay,
		Doc:       "FRAMED_CANCEL_INTERACTION_ZERO_FIELD_GATE_20260917.md",
		Reason:    "verified zero-field cancellation signal; no acknowledgement",
	},
	{
		Name:      "RequestImmediateRespawn",
		Transport: Legacy | Framed,
		Schema:    []protocol.Kind{},
		Gate:      GateImplemented,
		Doc:       "FRAMED_REQUEST_IMMEDIATE_RESPAWN_ZERO_FIELD_GATE_20260917.md",
		Reason:    "empty body; server-authoritative spawn restore plus vitals/position updates",
	},
	{
		Name:      "RequestSwitchCategory",
		Transport: Legacy,
		Schema:    []protocol.Kind{s},
		Gate:      GateOneWay,
		Doc:       "LEGACY_REQUEST_SWITCH_CATEGORY_PRESENTATION_NOOP_20260916.md",
		Reason:    "one string, presentation-only; consumed without ACK",
	},
	{
		Name:      "RequestRedraw",
		Transport: Legacy,
		Schema:    []protocol.Kind{},
		Gate:      GateOneWay,
		Doc:       "LEGACY_REQUEST_REDRAW_NOOP_FIX_20260916.md",
		Reason:    "0xDCF9C0 callback only sets a presentation dirty flag; zero-field one-way",
	},
	{
		Name:      "RequestApplyUnlockOptions",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_REQUEST_APPLY_UNLOCK_OPTIONS_EVIDENCE_GATE_20260916.md",
		Reason:    "lock-box UI flow only; no unlock transaction",
	},
	{
		Name:      "InvitePlayerToPVPTeam",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_SOCIAL_PVP_MUTATION_DURABILITY_20260915.md",
		Reason:    "invitation state only; team membership owned by the framed backend",
	},
	{
		Name:      "RespondToPVPInvite",
		Transport: Legacy,
		Gate:      GateContextOnly,
		Doc:       "LEGACY_SOCIAL_PVP_MUTATION_DURABILITY_20260915.md",
		Reason:    "response requires a pending invitation; team creation stays framed-owned",
	},
}

var (
	byName     map[string]*RPC
	byFramed   map[framedKey]*RPC
	registryMu sync.RWMutex
)

type framedKey struct {
	component uint32
	method    string
}

func init() { Rebuild() }

// Rebuild recomputes the lookup indexes. It is called once at init and may be
// called again by tests that mutate the registry.
func Rebuild() {
	registryMu.Lock()
	defer registryMu.Unlock()
	byName = make(map[string]*RPC, len(registry))
	byFramed = make(map[framedKey]*RPC, len(registry))
	for i := range registry {
		r := &registry[i]
		byName[r.Name] = r
		if r.Transport.Has(Framed) {
			byFramed[framedKey{r.Component, r.Name}] = r
		}
	}
}

// All returns a copy of the registry, sorted by name.
func All() []RPC {
	registryMu.RLock()
	defer registryMu.RUnlock()
	out := make([]RPC, len(registry))
	copy(out, registry)
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out
}

// Lookup finds a legacy method by name.
func Lookup(name string) (*RPC, bool) {
	registryMu.RLock()
	defer registryMu.RUnlock()
	r, ok := byName[name]
	return r, ok
}

// LookupFramed finds a framed method by component and method name. An entry
// registered with ComponentAny matches any component; an exact component match
// wins over the wildcard.
func LookupFramed(component uint32, method string) (*RPC, bool) {
	registryMu.RLock()
	defer registryMu.RUnlock()
	if r, ok := byFramed[framedKey{component, method}]; ok {
		return r, true
	}
	r, ok := byFramed[framedKey{ComponentAny, method}]
	return r, ok
}

// ValidateRegistry checks every entry for internal consistency and duplicate
// names. It is the guard that keeps hand edits from silently breaking the
// audit boundary.
func ValidateRegistry() []error {
	var errs []error
	seen := map[string]bool{}
	for _, r := range All() {
		if seen[r.Name] {
			errs = append(errs, fmtErrorf("schema: duplicate RPC %q", r.Name))
		}
		seen[r.Name] = true
		if err := r.Validate(); err != nil {
			errs = append(errs, err)
		}
		if r.Doc == "" {
			errs = append(errs, fmtErrorf("schema: %s has no source document", r.Name))
		}
	}
	return errs
}

// Stats summarises the registry for startup logs.
func Stats() map[string]int {
	out := map[string]int{"total": 0}
	for _, r := range All() {
		out["total"]++
		out["gate:"+r.Gate.String()]++
		if r.Transport.Has(Legacy) {
			out["transport:legacy"]++
		}
		if r.Transport.Has(Framed) {
			out["transport:framed"]++
		}
	}
	return out
}

// fmtErrorf keeps ValidateRegistry readable without a second error type.
func fmtErrorf(format string, a ...any) error { return fmt.Errorf(format, a...) }
