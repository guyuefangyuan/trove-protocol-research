package server

import (
	"encoding/hex"
	"strings"
	"testing"

	"trove/rpcserver/handlers"
	"trove/rpcserver/protocol"
	"trove/rpcserver/store"
)

func newEngine(t *testing.T) *Engine {
	t.Helper()
	return New(store.New(), func(string, ...any) {})
}

func legacy(name string, fields ...protocol.Field) *Request {
	return &Request{
		Transport: TransportLegacy,
		Name:      name,
		Fields:    fields,
		SessionID: "s1",
	}
}

func mustDispatch(t *testing.T, e *Engine, req *Request) *Result {
	t.Helper()
	res, err := e.Dispatch(req)
	if err != nil {
		t.Fatalf("dispatch %s: %v", req.Name, err)
	}
	return res
}

func responseBody(t *testing.T, res *Result, name string) []byte {
	t.Helper()
	for _, r := range res.Responses {
		if r.Name == name {
			return protocol.EncodeFields(r.Fields)
		}
	}
	t.Fatalf("no %s response in %+v", name, res.Responses)
	return nil
}

// ---------------------------------------------------------------- boundaries

func TestUnregisteredMethodIsNeverRun(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("DefinitelyNotARealMethod"))
	if res.Outcome != OutcomeError {
		t.Fatalf("outcome = %s, want error", res.Outcome)
	}
	if len(res.Responses) != 0 {
		t.Fatalf("unregistered method produced responses: %+v", res.Responses)
	}
}

// TestClientCannotSendServerNotification covers OnInvited, which the record
// proves is a server-to-client notification.
func TestClientCannotSendServerNotification(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("OnInvited"))
	if res.Outcome != OutcomeServerOnly {
		t.Fatalf("outcome = %s, want server-to-client", res.Outcome)
	}
}

// TestContextOnlyNeverDecodesFields is the LEGACY_REJECTION_ARGUMENT_READ_CLEANUP
// guarantee: reading a field here would turn malformed input into zeros.
func TestContextOnlyNeverDecodesFields(t *testing.T) {
	e := newEngine(t)
	for _, name := range []string{"giveitem", "inventory_transfermultipleitems",
		"ReceiveItemRPCFromClient", "UpgradeData", "SwapAbilityInfo", "GemForge"} {
		// Deliberately garbage body: it must be ignored, not parsed.
		res := mustDispatch(t, e, &Request{
			Transport: TransportLegacy, Name: name,
			Body: []byte{0xff, 0xff, 0xff}, SessionID: "s1",
		})
		if res.Outcome != OutcomeRejected {
			t.Errorf("%s: outcome = %s, want rejected", name, res.Outcome)
		}
		if res.Reason == "" {
			t.Errorf("%s: rejection must state the evidence boundary", name)
		}
	}
}

// TestSchemaMismatchRejectedBeforeHandler proves the dispatcher, not the
// handler, is the gate.
func TestSchemaMismatchRejectedBeforeHandler(t *testing.T) {
	e := newEngine(t)
	cases := []struct {
		name   string
		fields []protocol.Field
	}{
		{"RequestAdventure", []protocol.Field{protocol.Numeric(7)}},                             // numeric world id
		{"RequestAdventure", []protocol.Field{protocol.Opaque8([8]byte{}), protocol.Text("x")}}, // swapped order
		{"RequestAdventure", nil}, // missing both
		{"RequestSpecificWorld", []protocol.Field{protocol.Numeric(42)}},                             // numeric instead of opaque
		{"RequestPVPSession", []protocol.Field{protocol.Numeric(1)}},                                 // zero-field route with a field
		{"RequestPaymentMethods", []protocol.Field{protocol.Text("x")}},                              // zero-field route with a field
		{"SellItem", []protocol.Field{protocol.Numeric(0), protocol.Numeric(0)}},                     // too few
		{"SellItem", []protocol.Field{protocol.Text("0"), protocol.Numeric(0), protocol.Numeric(1)}}, // wrong kind
		{"RequestSteamPurchase", []protocol.Field{protocol.Text("a"), protocol.Text("b"),
			protocol.Opaque8([8]byte{}), protocol.Numeric(1)}}, // last field must be plain uint32
	}
	for _, c := range cases {
		res := mustDispatch(t, e, legacy(c.name, c.fields...))
		if res.Outcome != OutcomeRejected {
			t.Errorf("%s with %v: outcome = %s, want rejected", c.name, c.fields, res.Outcome)
			continue
		}
		if !strings.Contains(res.Reason, "schema mismatch") {
			t.Errorf("%s: reason %q does not mention schema mismatch", c.name, res.Reason)
		}
	}
}

// TestZeroFieldRoutesAcceptEmptyBodies covers the one-way gate.
func TestZeroFieldRoutesAcceptEmptyBodies(t *testing.T) {
	e := newEngine(t)
	for _, name := range []string{"Cancel", "CancelFishing", "CancelInteractionRPC", "RequestRedraw"} {
		res := mustDispatch(t, e, legacy(name))
		if res.Outcome != OutcomeOneWay {
			t.Errorf("%s: outcome = %s, want one-way", name, res.Outcome)
		}
		if len(res.Responses) != 0 {
			t.Errorf("%s: one-way route emitted %+v", name, res.Responses)
		}
	}
}

func TestOneWaySchemaStillEnforced(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("Cancel", protocol.Numeric(1)))
	if res.Outcome != OutcomeRejected {
		t.Fatalf("Cancel with a field: outcome = %s, want rejected", res.Outcome)
	}
}

// ------------------------------------------------------------- commerce bytes

// TestPaymentMethodsEmptyObject pins the verified 08 01 1E response.
func TestPaymentMethodsEmptyObject(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("RequestPaymentMethods"))
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("outcome = %s", res.Outcome)
	}
	body := responseBody(t, res, handlers.MethodHandlePaymentMethods)
	if got := hex.EncodeToString(body); got != "08011e" {
		t.Fatalf("body = %s, want 08011e", got)
	}
}

// TestPurchaseFailureCallback pins the verified 08 03 20 02 1E response.
func TestPurchaseFailureCallback(t *testing.T) {
	e := newEngine(t)
	for _, req := range []*Request{
		legacy("RequestPurchase", protocol.Text("starter"), protocol.Text("classes"), protocol.Numeric(999)),
		legacy("RequestSteamPurchase", protocol.Text("starter"), protocol.Text("classes"),
			protocol.Opaque8([8]byte{}), protocol.UInt(1)),
	} {
		res := mustDispatch(t, e, req)
		if res.Outcome != OutcomeImplemented {
			t.Fatalf("%s: outcome = %s", req.Name, res.Outcome)
		}
		body := responseBody(t, res, handlers.MethodHandlePurchaseUpdate)
		if got := hex.EncodeToString(body); got != "080320021e" {
			t.Fatalf("%s: body = %s, want 080320021e", req.Name, got)
		}
	}
}

// TestStoreURLNeedsAdminConfiguration proves no URL is ever echoed from the
// request.
func TestStoreURLNeedsAdminConfiguration(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("RequestStoreURL", protocol.Text("https://evil.example/x")))
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("outcome = %s", res.Outcome)
	}
	if len(res.Responses) != 0 {
		t.Fatalf("unconfigured store URL must stay silent, got %+v", res.Responses)
	}

	e2 := newEngine(t)
	e2.Store.SetConfig("store_url", "https://store.example/trove")
	res = mustDispatch(t, e2, legacy("RequestStoreURL", protocol.Text("https://evil.example/x")))
	body := responseBody(t, res, handlers.MethodHandleStoreURL)
	fields, err := protocol.DecodeFields(body)
	if err != nil || len(fields) != 1 || fields[0].Str != "https://store.example/trove" {
		t.Fatalf("store URL response = %x (%v)", body, err)
	}

	// A malformed admin value must not be sent.
	e3 := newEngine(t)
	e3.Store.SetConfig("store_url", "javascript:alert(1)")
	res = mustDispatch(t, e3, legacy("RequestStoreURL", protocol.Text("x")))
	if res.Outcome != OutcomeRejected {
		t.Fatalf("invalid admin URL: outcome = %s, want rejected", res.Outcome)
	}
}

func TestProductListReturnsBookPayload(t *testing.T) {
	e := newEngine(t)
	res := mustDispatch(t, e, legacy("RequestProductList", protocol.Text("starter")))
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("outcome = %s", res.Outcome)
	}
	body := responseBody(t, res, handlers.MethodHandleProductBook)
	fields, err := protocol.DecodeFields(body)
	if err != nil || len(fields) != 1 || fields[0].Kind != protocol.KindString {
		t.Fatalf("product book response = %x (%v)", body, err)
	}
	if len(fields[0].Str) == 0 {
		t.Fatal("product book payload is empty")
	}
}

// ---------------------------------------------------------------- marketplace

func sellAndExtract(t *testing.T, e *Engine, session string, container, slot, price int64) int64 {
	t.Helper()
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "SellItem", SessionID: session,
		Fields: []protocol.Field{protocol.Numeric(container), protocol.Numeric(slot), protocol.Numeric(price)},
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("SellItem outcome = %s (%s)", res.Outcome, res.Reason)
	}
	body := responseBody(t, res, handlers.MethodOnAddListingSuccess)
	fields, err := protocol.DecodeFields(body)
	if err != nil || len(fields) != 3 {
		t.Fatalf("OnAddListingSuccess body = %x (%v)", body, err)
	}
	if fields[0].Kind != protocol.KindOpaque8 {
		t.Fatalf("first callback field = %s, want opaque8 correlation", fields[0].Kind)
	}
	var id int64
	for _, c := range fields[1].Str {
		if c < '0' || c > '9' {
			t.Fatalf("listing id %q is not numeric", fields[1].Str)
		}
		id = id*10 + int64(c-'0')
	}
	if id == 0 {
		t.Fatal("listing id is zero")
	}
	return id
}

func TestMarketplaceLifecycle(t *testing.T) {
	e := newEngine(t)
	id := sellAndExtract(t, e, "seller", 0, 0, 100)

	// Buying your own listing is forbidden.
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "OnBuy", SessionID: "seller",
		Fields: []protocol.Field{protocol.Numeric(id)},
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("OnBuy outcome = %s", res.Outcome)
	}
	if body := responseBody(t, res, handlers.MethodOnPurchaseListFailure); len(body) == 0 {
		t.Fatal("expected purchase failure callback")
	}

	// A different buyer succeeds.
	res = mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "OnBuy", SessionID: "buyer",
		Fields: []protocol.Field{protocol.Numeric(id)},
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("OnBuy outcome = %s", res.Outcome)
	}
	body := responseBody(t, res, handlers.MethodOnPurchaseListSuccess)
	fields, err := protocol.DecodeFields(body)
	if err != nil || len(fields) != 6 {
		t.Fatalf("OnPurchaseListingSuccess = %x (%v)", body, err)
	}
	// [opaque8, string, string, numeric, string, numeric]
	wantKinds := []protocol.Kind{protocol.KindOpaque8, protocol.KindString, protocol.KindString,
		protocol.KindNumeric, protocol.KindString, protocol.KindNumeric}
	for i, k := range wantKinds {
		if fields[i].Kind != k {
			t.Fatalf("field %d = %s, want %s", i, fields[i].Kind, k)
		}
	}

	// Seller claims the sold row.
	res = mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "OnClaim", SessionID: "seller",
		Fields: []protocol.Field{protocol.Text(itoa(id))},
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("OnClaim outcome = %s", res.Outcome)
	}
	responseBody(t, res, handlers.MethodOnClaimListingSuccess)

	// Claiming twice fails: the row is already claimed.
	res = mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "OnClaim", SessionID: "seller",
		Fields: []protocol.Field{protocol.Text(itoa(id))},
	})
	responseBody(t, res, handlers.MethodOnClaimListingFailure)
}

func TestCancelListingEchoesTokenAndNeedsMapping(t *testing.T) {
	e := newEngine(t)
	id := sellAndExtract(t, e, "seller", 0, 1, 50)

	token := [8]byte{1, 2, 3, 4, 5, 6, 7, 8}
	// No mapping yet: typed failure, token echoed byte for byte.
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "CancelListingInternal", SessionID: "seller",
		Fields: []protocol.Field{protocol.Opaque8(token), protocol.Numeric(3)},
	})
	body := responseBody(t, res, handlers.MethodOnCancelListingFailure)
	fields, _ := protocol.DecodeFields(body)
	if fields[0].Opaque != token {
		t.Fatalf("failure token = %v, want %v", fields[0].Opaque, token)
	}

	// Bind the authoritative mapping, then cancel.
	if err := e.Store.BindLocalListing("seller", 3, id); err != nil {
		t.Fatalf("bind: %v", err)
	}
	res = mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "CancelListingInternal", SessionID: "seller",
		Fields: []protocol.Field{protocol.Opaque8(token), protocol.Numeric(3)},
	})
	body = responseBody(t, res, handlers.MethodOnCancelListingSuccess)
	fields, _ = protocol.DecodeFields(body)
	if fields[0].Opaque != token {
		t.Fatalf("success token = %v, want echo %v", fields[0].Opaque, token)
	}
	if fields[1].Str != itoa(id) {
		t.Fatalf("success listing id = %q, want %q", fields[1].Str, itoa(id))
	}

	// The mapping is consumed.
	if _, err := e.Store.ResolveLocalListing("seller", 3); err == nil {
		t.Fatal("mapping should be consumed after cancellation")
	}
}

func TestClaimAllProcessesEveryRow(t *testing.T) {
	e := newEngine(t)
	a := sellAndExtract(t, e, "seller", 0, 0, 10)
	b := sellAndExtract(t, e, "seller", 0, 1, 20)

	for _, id := range []int64{a, b} {
		mustDispatch(t, e, &Request{
			Transport: TransportLegacy, Name: "OnBuy", SessionID: "buyer",
			Fields: []protocol.Field{protocol.Numeric(id)},
		})
	}
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "OnClaimAll", SessionID: "seller",
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("OnClaimAll outcome = %s", res.Outcome)
	}
	count := 0
	for _, r := range res.Responses {
		if r.Name == handlers.MethodOnClaimListingSuccess {
			count++
		}
	}
	if count != 2 {
		t.Fatalf("claim callbacks = %d, want 2 (%+v)", count, res.Responses)
	}
}

// ------------------------------------------------------------------ inventory

func TestInventoryTransferIsNameBound(t *testing.T) {
	e := newEngine(t)
	// Move one starter item from container 0 slot 0 to container 1 slot 5.
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "TakeFrom", SessionID: "s1",
		Fields: []protocol.Field{protocol.Numeric(0), protocol.Numeric(0),
			protocol.Numeric(1), protocol.Numeric(5), protocol.Numeric(1)},
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("TakeFrom outcome = %s (%s)", res.Outcome, res.Reason)
	}
	p, err := e.Store.Player("acct-s1")
	if err != nil {
		t.Fatalf("player: %v", err)
	}
	found := false
	for _, it := range p.Items {
		if it.Container == 1 && it.Slot == 5 {
			found = true
		}
	}
	if !found {
		t.Fatalf("item did not move: %+v", p.Items)
	}

	// A zero quantity is rejected by the transfer parser: no mutation runs and
	// no success acknowledgement exists for this route.
	res = mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "GiveTo", SessionID: "s1",
		Fields: []protocol.Field{protocol.Numeric(0), protocol.Numeric(0),
			protocol.Numeric(1), protocol.Numeric(6), protocol.Numeric(0)},
	})
	if res.Outcome != OutcomeRejected {
		t.Fatalf("GiveTo with zero quantity: outcome = %s, want rejected", res.Outcome)
	}
}

// ------------------------------------------------------------------- respawn

func TestImmediateRespawnRestoresVitals(t *testing.T) {
	e := newEngine(t)
	// Damage the player first.
	if err := e.Store.RunPlayerMutation("acct-s1", func(p *store.Player) error {
		p.Health = 3
		p.Position = store.Vec3{X: 999, Y: 0, Z: 999}
		return nil
	}); err != nil {
		t.Fatalf("damage: %v", err)
	}
	res := mustDispatch(t, e, &Request{
		Transport: TransportLegacy, Name: "RequestImmediateRespawn", SessionID: "s1",
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("outcome = %s (%s)", res.Outcome, res.Reason)
	}
	p, _ := e.Store.Player("acct-s1")
	if p.Health != p.MaxHealth {
		t.Fatalf("health = %d, want max %d", p.Health, p.MaxHealth)
	}
	if p.Position.X != 0 || p.Position.Z != 0 {
		t.Fatalf("position = %+v, want spawn", p.Position)
	}
	// No invented component method names: nothing is emitted by default.
	if len(res.Responses) != 0 {
		t.Fatalf("respawn emitted unverified component updates: %+v", res.Responses)
	}
}

// -------------------------------------------------------------------- framed

func TestFramedCommerceRoutesRequireComponent83(t *testing.T) {
	e := newEngine(t)
	// Correct component: implemented.
	res := mustDispatch(t, e, &Request{
		Transport: TransportFramed, Component: 83, Method: "RequestPaymentMethods",
		Fields: []protocol.Field{}, SessionID: "s1",
	})
	if res.Outcome != OutcomeImplemented {
		t.Fatalf("component 83: outcome = %s", res.Outcome)
	}
	for _, r := range res.Responses {
		if r.Transport != TransportFramed || r.Component != 83 {
			t.Fatalf("framed response routed to %s/%d", r.Transport, r.Component)
		}
	}

	// Wrong component: not the commerce handler.
	res = mustDispatch(t, e, &Request{
		Transport: TransportFramed, Component: 99, Method: "RequestPaymentMethods",
		Fields: []protocol.Field{}, SessionID: "s1",
	})
	if res.Outcome != OutcomeError {
		t.Fatalf("component 99: outcome = %s, want error", res.Outcome)
	}
}

func TestFramedZeroFieldGates(t *testing.T) {
	e := newEngine(t)
	for _, method := range []string{"RequestPVPSession", "CancelInteractionRPC", "RequestImmediateRespawn"} {
		res := mustDispatch(t, e, &Request{
			Transport: TransportFramed, Component: 0, Method: method,
			Fields: []protocol.Field{protocol.Numeric(1)}, SessionID: "s1",
		})
		if res.Outcome != OutcomeRejected {
			t.Errorf("%s with args: outcome = %s, want rejected", method, res.Outcome)
		}
	}
}

func itoa(v int64) string {
	if v == 0 {
		return "0"
	}
	var buf [20]byte
	i := len(buf)
	neg := v < 0
	if neg {
		v = -v
	}
	for v > 0 {
		i--
		buf[i] = byte('0' + v%10)
		v /= 10
	}
	if neg {
		i--
		buf[i] = '-'
	}
	return string(buf[i:])
}
