package handlers

import (
	"errors"
	"testing"

	"trove/rpcserver/protocol"
	"trove/rpcserver/schema"
)

func ctxFor(t *testing.T, method string) *Context {
	t.Helper()
	rpc, ok := schema.Lookup(method)
	if !ok {
		t.Fatalf("no registry entry for %s", method)
	}
	return &Context{
		Method:    method,
		Transport: "legacy",
		RPC:       rpc,
		Fields:    []protocol.Field{},
	}
}

func TestMatchSchema(t *testing.T) {
	kinds := []protocol.Kind{protocol.KindNumeric, protocol.KindString}
	if err := MatchSchema(kinds, []protocol.Field{protocol.Numeric(1), protocol.Text("x")}); err != nil {
		t.Fatalf("exact match failed: %v", err)
	}
	if err := MatchSchema(nil, nil); !errors.Is(err, protocol.ErrFieldCount) {
		t.Fatalf("nil kinds must never match, got %v", err)
	}
	if err := MatchSchema(kinds, []protocol.Field{protocol.Numeric(1)}); !errors.Is(err, protocol.ErrFieldCount) {
		t.Fatalf("count mismatch = %v", err)
	}
	if err := MatchSchema(kinds, []protocol.Field{protocol.Text("x"), protocol.Text("y")}); !errors.Is(err, protocol.ErrFieldKind) {
		t.Fatalf("kind mismatch = %v", err)
	}
	// An empty but non-nil schema is the verified "zero fields" shape.
	if err := MatchSchema([]protocol.Kind{}, []protocol.Field{}); err != nil {
		t.Fatalf("zero-field schema: %v", err)
	}
}

func TestRequireLegacyRPC(t *testing.T) {
	ctx := ctxFor(t, "SellItem")
	if err := RequireLegacyRPC(ctx, "SellItem"); err != nil {
		t.Fatalf("valid context: %v", err)
	}
	if err := RequireLegacyRPC(nil, "SellItem"); err == nil {
		t.Fatal("nil context accepted")
	}
	ctx.Transport = "framed"
	if err := RequireLegacyRPC(ctx, "SellItem"); err == nil {
		t.Fatal("framed transport accepted by a legacy gate")
	}
	ctx.Transport = "legacy"
	if err := RequireLegacyRPC(ctx, "OnBuy"); err == nil {
		t.Fatal("method mismatch accepted")
	}
	ctx.RPC = nil
	if err := RequireLegacyRPC(ctx, "SellItem"); err == nil {
		t.Fatal("missing registry entry accepted")
	}
}

func TestRequireLegacyNoFields(t *testing.T) {
	ctx := ctxFor(t, "Cancel")
	if err := RequireLegacyNoFields(ctx); err != nil {
		t.Fatalf("empty body: %v", err)
	}
	ctx.Fields = []protocol.Field{protocol.Numeric(1)}
	if err := RequireLegacyNoFields(ctx); !errors.Is(err, protocol.ErrFieldCount) {
		t.Fatalf("non-empty body = %v", err)
	}
}

func TestRequireLegacySchemaAlternative(t *testing.T) {
	ctx := ctxFor(t, "Upgrade")
	ctx.Fields = []protocol.Field{protocol.Numeric(1)}
	alts := [][]protocol.Kind{
		{protocol.KindNumeric},
		{protocol.KindNumeric, protocol.KindString},
	}
	if err := RequireLegacySchemaAlternative(ctx, alts...); err != nil {
		t.Fatalf("first shape: %v", err)
	}
	ctx.Fields = []protocol.Field{protocol.Numeric(1), protocol.Text("x")}
	if err := RequireLegacySchemaAlternative(ctx, alts...); err != nil {
		t.Fatalf("second shape: %v", err)
	}
	ctx.Fields = []protocol.Field{protocol.Text("x")}
	if err := RequireLegacySchemaAlternative(ctx, alts...); !errors.Is(err, protocol.ErrFieldKind) {
		t.Fatalf("unmatched shape = %v", err)
	}
}

func TestParseLegacyStringField(t *testing.T) {
	ctx := ctxFor(t, "RequestStoreURL")
	ctx.Fields = []protocol.Field{protocol.Text("abc")}
	got, err := ParseLegacyStringField(ctx, "RequestStoreURL")
	if err != nil || got != "abc" {
		t.Fatalf("got %q, %v", got, err)
	}
	ctx.Fields = []protocol.Field{protocol.Text("")}
	if _, err := ParseLegacyStringField(ctx, "RequestStoreURL"); !errors.Is(err, protocol.ErrBadLength) {
		t.Fatalf("empty string = %v", err)
	}
	ctx.Fields = []protocol.Field{protocol.Numeric(1)}
	if _, err := ParseLegacyStringField(ctx, "RequestStoreURL"); !errors.Is(err, protocol.ErrFieldKind) {
		t.Fatalf("wrong kind = %v", err)
	}
	ctx.Fields = nil
	if _, err := ParseLegacyStringField(ctx, "RequestStoreURL"); !errors.Is(err, protocol.ErrFieldKind) {
		t.Fatalf("no fields = %v", err)
	}
}

func TestParseLegacyInventoryTransfer(t *testing.T) {
	numeric5 := func(a, b, c, d, e int64) []protocol.Field {
		return []protocol.Field{protocol.Numeric(a), protocol.Numeric(b),
			protocol.Numeric(c), protocol.Numeric(d), protocol.Numeric(e)}
	}

	ctx := ctxFor(t, "TakeFrom")
	ctx.Fields = numeric5(0, 1, 1, 2, 3)
	tr, err := ParseLegacyInventoryTransfer(ctx, "TakeFrom")
	if err != nil {
		t.Fatalf("valid transfer: %v", err)
	}
	if tr != (Transfer{FromContainer: 0, FromSlot: 1, ToContainer: 1, ToSlot: 2, Quantity: 3}) {
		t.Fatalf("parsed %+v", tr)
	}

	// The same body must not be accepted by the peer method.
	if _, err := ParseLegacyInventoryTransfer(ctx, "GiveTo"); err == nil {
		t.Fatal("GiveTo accepted a TakeFrom context")
	}

	cases := []struct {
		name   string
		fields []protocol.Field
	}{
		{"negative", numeric5(-1, 0, 0, 0, 1)},
		{"int32 overflow", numeric5(0, 0, 0, 0, 1<<32)},
		{"zero quantity", numeric5(0, 0, 0, 0, 0)},
		{"slot bound", numeric5(0, 512, 0, 0, 1)},
		{"to slot bound", numeric5(0, 0, 0, 512, 1)},
		{"too few", numeric5(0, 0, 0, 0, 1)[:4]},
		{"wrong kind", []protocol.Field{protocol.Numeric(0), protocol.Numeric(0),
			protocol.Numeric(0), protocol.Numeric(0), protocol.Text("1")}},
	}
	for _, c := range cases {
		ctx.Fields = c.fields
		if _, err := ParseLegacyInventoryTransfer(ctx, "TakeFrom"); err == nil {
			t.Errorf("%s accepted", c.name)
		}
	}
}

func TestRejectCarriesCodeAndReason(t *testing.T) {
	err := Reject("nope: %s", "because")
	var rej *Rejected
	if !errors.As(err, &rej) {
		t.Fatalf("Reject returned %T", err)
	}
	if rej.Code != 1 || rej.Reason != "nope: because" {
		t.Fatalf("rejected = %+v", rej)
	}
}

// TestHandlerCoverageMatchesRegistry is the executable form of the fail-closed
// policy: a handler and a GateImplemented entry must exist together.
func TestHandlerCoverageMatchesRegistry(t *testing.T) {
	if errs := Coverage(); len(errs) > 0 {
		for _, err := range errs {
			t.Error(err)
		}
	}
	list := Implemented()
	if len(list) == 0 {
		t.Fatal("no handlers registered")
	}
	for i := 1; i < len(list); i++ {
		if list[i-1] > list[i] {
			t.Fatalf("Implemented() is not sorted: %v", list)
		}
	}
}
