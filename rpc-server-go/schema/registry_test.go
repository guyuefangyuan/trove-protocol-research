package schema

import (
	"testing"

	"trove/rpcserver/protocol"
)

func TestRegistryIsConsistent(t *testing.T) {
	if errs := ValidateRegistry(); len(errs) > 0 {
		for _, err := range errs {
			t.Error(err)
		}
	}
}

// TestRegistrySizeKeepsAuditCoverage fails if entries are dropped. The audit
// directory covers 61 records; the registry condenses them into these routes.
func TestRegistrySizeKeepsAuditCoverage(t *testing.T) {
	all := All()
	if len(all) < 60 {
		t.Fatalf("registry has %d entries, expected at least 60", len(all))
	}
	for _, r := range all {
		if r.Doc == "" {
			t.Errorf("%s has no source document", r.Name)
		}
	}
}

// TestVerifiedSchemas pins the ordered shapes quoted by the records that state
// them explicitly. A regression here means the server would accept a body the
// client never sends, or reject one it does.
func TestVerifiedSchemas(t *testing.T) {
	cases := []struct {
		method string
		want   []protocol.Kind
		doc    string
	}{
		{"RequestAdventure", []protocol.Kind{protocol.KindString, protocol.KindOpaque8},
			"WORLD_REQUEST_ADVENTURE_ENTITY_SCHEMA_20260916.md"},
		{"RequestSpecificWorld", []protocol.Kind{protocol.KindOpaque8},
			"WORLD_REQUEST_SPECIFIC_WORLD_OPAQUE8_GATE_20260916.md"},
		{"RequestClubHQOptOutStatus", []protocol.Kind{protocol.KindOpaque8},
			"WORLD_CLUB_HQ_OPTOUT_OPAQUE8_GATE_20260916.md"},
		{"RequestPVPSession", []protocol.Kind{},
			"FRAMED_REQUEST_PVP_SESSION_ZERO_FIELD_GATE_20260916.md"},
		{"OnJoinPVPResponse", []protocol.Kind{protocol.KindOpaque8, protocol.KindOpaque8,
			protocol.KindString, protocol.KindUint32},
			"SOCIAL_ON_JOIN_PVP_RESPONSE_SCHEMA_GATE_20260916.md"},
		{"RequestProductList", []protocol.Kind{protocol.KindString},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"RequestPurchase", []protocol.Kind{protocol.KindString, protocol.KindString,
			protocol.KindNumeric},
			"ECONOMY_LEGACY_PURCHASE_FAILURE_CALLBACK_20260916.md"},
		{"RequestSteamPurchase", []protocol.Kind{protocol.KindString, protocol.KindString,
			protocol.KindOpaque8, protocol.KindUint32},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"RequestSteamPurchaseFinalize", []protocol.Kind{protocol.KindOpaque8,
			protocol.KindOpaque8, protocol.KindUint32},
			"ECONOMY_LEGACY_STEAM_COMPLETION_SCHEMA_20260916.md"},
		{"RequestSteamPurchaseCancel", []protocol.Kind{protocol.KindOpaque8,
			protocol.KindOpaque8, protocol.KindUint32},
			"ECONOMY_LEGACY_STEAM_COMPLETION_SCHEMA_20260916.md"},
		{"RequestStoreURL", []protocol.Kind{protocol.KindString},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"RequestPaymentMethods", []protocol.Kind{},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"RequestEntitlementRefresh", []protocol.Kind{protocol.KindOpaque8,
			protocol.KindString, protocol.KindString},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"RequestBalanceUpdate", []protocol.Kind{},
			"ECONOMY_ARGUMENT_SCHEMA_GATE_20260915.md"},
		{"SellItem", []protocol.Kind{protocol.KindNumeric, protocol.KindNumeric,
			protocol.KindNumeric},
			"MARKETPLACE_ESCROW_ORDER_FIX_20260916.md"},
		{"OnBuy", []protocol.Kind{protocol.KindNumeric},
			"ONBUY_LOCAL_INDEX_EVIDENCE_GATE_20260917.md"},
		{"OnClaim", []protocol.Kind{protocol.KindString},
			"MARKETPLACE_ESCROW_ORDER_FIX_20260916.md"},
		{"OnClaimAll", []protocol.Kind{},
			"MARKETPLACE_ESCROW_ORDER_FIX_20260916.md"},
		{"CancelListingInternal", []protocol.Kind{protocol.KindOpaque8, protocol.KindNumeric},
			"MARKETPLACE_CORRELATION_LOCAL_INDEX_FIX_20260916.md"},
		{"EquipAppearanceServer", []protocol.Kind{protocol.KindString},
			"LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md"},
		{"UnequipAppearanceServer", []protocol.Kind{protocol.KindString},
			"LEGACY_APPEARANCE_EVIDENCE_REFRESH_20260916.md"},
		{"Cancel", []protocol.Kind{}, "LEGACY_CANCEL_ONEWAY_NOOP_20260916.md"},
		{"CancelFishing", []protocol.Kind{}, "LEGACY_CANCEL_FISHING_ONEWAY_NOOP_20260917.md"},
		{"CancelInteractionRPC", []protocol.Kind{},
			"FRAMED_CANCEL_INTERACTION_ZERO_FIELD_GATE_20260917.md"},
		{"RequestImmediateRespawn", []protocol.Kind{},
			"FRAMED_REQUEST_IMMEDIATE_RESPAWN_ZERO_FIELD_GATE_20260917.md"},
		{"RequestRedraw", []protocol.Kind{}, "LEGACY_REQUEST_REDRAW_NOOP_FIX_20260916.md"},
		{"RequestSwitchCategory", []protocol.Kind{protocol.KindString},
			"LEGACY_REQUEST_SWITCH_CATEGORY_PRESENTATION_NOOP_20260916.md"},
	}
	for _, c := range cases {
		r, ok := Lookup(c.method)
		if !ok {
			t.Errorf("%s: not registered", c.method)
			continue
		}
		if err := r.Validate(); err != nil {
			t.Errorf("%s: %v", c.method, err)
		}
		if FormatSchema(r.Schema) != FormatSchema(c.want) {
			t.Errorf("%s schema = %s, want %s (per %s)",
				c.method, FormatSchema(r.Schema), FormatSchema(c.want), c.doc)
		}
		if r.Doc == "" {
			t.Errorf("%s has no source document (expected a record such as %s)", c.method, c.doc)
		}
	}
}

// TestUpgradeAlternatives documents the two routes whose client call sites use
// more than one serializer.
func TestUpgradeAlternatives(t *testing.T) {
	up, ok := Lookup("Upgrade")
	if !ok {
		t.Fatal("Upgrade not registered")
	}
	if len(up.Alt) != 1 {
		t.Fatalf("Upgrade alternatives = %d, want 1", len(up.Alt))
	}
	if FormatSchema(up.Alt[0]) != "[string]" {
		t.Errorf("Upgrade alt = %s, want [string]", FormatSchema(up.Alt[0]))
	}

	ui, ok := Lookup("UpgradeItem")
	if !ok {
		t.Fatal("UpgradeItem not registered")
	}
	if len(ui.Alt) != 1 {
		t.Fatalf("UpgradeItem alternatives = %d, want 1", len(ui.Alt))
	}
	want := "[numeric, numeric, numeric, opaque8, string, numeric]"
	if FormatSchema(ui.Alt[0]) != want {
		t.Errorf("UpgradeItem alt = %s, want %s", FormatSchema(ui.Alt[0]), want)
	}
}

func TestFramedLookupRespectsComponent(t *testing.T) {
	if _, ok := LookupFramed(ComponentCommerce, "RequestPurchase"); !ok {
		t.Error("component 83 RequestPurchase not found")
	}
	// The commerce family is bound to component 83; a matching name on another
	// component must not enter the commerce handler.
	if _, ok := LookupFramed(199, "RequestPurchase"); ok {
		t.Error("RequestPurchase must be bound to component 83 only")
	}
	// Names that are not pinned to a component fall back to the wildcard.
	if _, ok := LookupFramed(12345, "RequestPVPSession"); !ok {
		t.Error("RequestPVPSession should match on any component")
	}
}

func TestGateDistribution(t *testing.T) {
	stats := Stats()
	if stats["gate:implemented"] == 0 {
		t.Error("no implemented routes")
	}
	if stats["gate:context-only"] == 0 {
		t.Error("no context-only routes")
	}
	if stats["gate:server-to-client"] == 0 {
		t.Error("no server-to-client names")
	}
	if stats["total"] != len(All()) {
		t.Errorf("stats total %d != %d", stats["total"], len(All()))
	}
}
