package handlers

import (
	"bytes"
	"encoding/hex"
	"testing"

	"trove/rpcserver/protocol"
	"trove/rpcserver/store"
)

// recorder captures outbound RPCs so a handler can be tested without a
// transport.
type recorder struct {
	legacy  []sentRPC
	framed  []sentRPC
	onError []int64
}

type sentRPC struct {
	component uint32
	name      string
	fields    []protocol.Field
	transport string
}

func (r *recorder) SendLegacy(name string, fields []protocol.Field) error {
	r.legacy = append(r.legacy, sentRPC{name: name, fields: fields, transport: "legacy"})
	return nil
}

func (r *recorder) SendFramed(component uint32, method string, fields []protocol.Field) error {
	r.framed = append(r.framed, sentRPC{component: component, name: method, fields: fields, transport: "framed"})
	return nil
}

func (r *recorder) SendError(code int64) error {
	r.onError = append(r.onError, code)
	return nil
}

func newCtx(t *testing.T, method string) *Context {
	t.Helper()
	ctx := ctxFor(t, method)
	ctx.Store = store.New()
	ctx.Session = ctx.Store.Session("s1")
	ctx.Logf = func(string, ...any) {}
	return ctx
}

func TestCorrelationTokensAreDistinct(t *testing.T) {
	seen := make(map[CorrelationToken]bool, 256)
	for i := 0; i < 256; i++ {
		tok := NewCorrelationToken()
		if seen[tok] {
			t.Fatalf("duplicate token after %d draws", i)
		}
		seen[tok] = true
		if tok.Field().Kind != protocol.KindOpaque8 {
			t.Fatalf("token field kind = %s", tok.Field().Kind)
		}
	}
}

func TestOpaque8FieldClamps(t *testing.T) {
	long := Opaque8Field([]byte{1, 2, 3, 4, 5, 6, 7, 8, 9, 10})
	if long.Opaque != [8]byte{1, 2, 3, 4, 5, 6, 7, 8} {
		t.Fatalf("long = %v", long.Opaque)
	}
	short := Opaque8Field([]byte{9})
	if short.Opaque != [8]byte{9, 0, 0, 0, 0, 0, 0, 0} {
		t.Fatalf("short = %v", short.Opaque)
	}
}

// TestProductBookPayloads pins the "no invented payload" rule: every failure or
// unsupported path yields the empty book, never a fabricated catalogue.
func TestProductBookPayloads(t *testing.T) {
	st := store.New()

	book, err := ProductBook(st, "starter")
	if err != nil || !bytes.Equal(book, []byte{0x1e}) {
		t.Fatalf("unconfigured starter = %x, %v", book, err)
	}
	book, err = ProductBook(st, "not-a-category")
	if err != nil || !bytes.Equal(book, []byte{0x1e}) {
		t.Fatalf("unknown category = %x, %v", book, err)
	}

	st.SetConfig("product_book", "08011e")
	book, err = ProductBook(st, "starter")
	if err != nil || !bytes.Equal(book, []byte{0x08, 0x01, 0x1e}) {
		t.Fatalf("configured book = %x, %v", book, err)
	}

	st.SetConfig("product_book", "zz")
	if _, err := ProductBook(st, "starter"); err == nil {
		t.Fatal("bad hex accepted")
	}
	st.SetConfig("product_book", "")
	if _, err := ProductBook(st, "starter"); err != nil {
		t.Fatalf("empty config must degrade to the empty book: %v", err)
	}
	large := make([]byte, 64*1024+2)
	st.SetConfig("product_book", hex.EncodeToString(large))
	if _, err := ProductBook(st, "starter"); err == nil {
		t.Fatal("oversized book accepted")
	}
}

// TestSellItemFailureIsTypedNotGeneric proves a rejected listing gets its own
// marketplace callback and does not also produce a generic OnError.
func TestSellItemFailureIsTypedNotGeneric(t *testing.T) {
	ctx := newCtx(t, "SellItem")
	ctx.Fields = []protocol.Field{protocol.Numeric(0), protocol.Numeric(0), protocol.Numeric(2_000_000_000)}
	rec := &recorder{}
	if err := handleSellItem(ctx, rec); err != nil {
		t.Fatalf("handler error: %v", err)
	}
	if len(rec.legacy) != 1 || rec.legacy[0].name != MethodOnAddListingFailure {
		t.Fatalf("sent %+v", rec.legacy)
	}
	if rec.legacy[0].fields[1].Num != 2 {
		t.Fatalf("failure code = %d, want 2", rec.legacy[0].fields[1].Num)
	}
	if len(rec.onError) != 0 {
		t.Fatalf("typed failure also produced OnError %v", rec.onError)
	}
}

// TestPurchaseFailureCodeMapping pins the local error -> wire code table.
func TestPurchaseFailureCodeMapping(t *testing.T) {
	ctx := newCtx(t, "OnBuy")
	cases := []struct {
		err  error
		code int64
	}{
		{store.ErrInsufficient, 2},
		{store.ErrNotFound, 3},
		{store.ErrForbidden, 4},
		{store.ErrInvalidState, 1},
	}
	for _, c := range cases {
		rec := &recorder{}
		if err := purchaseFailure(ctx, rec, NewCorrelationToken(), c.err); err != nil {
			t.Fatalf("send: %v", err)
		}
		if len(rec.legacy) != 1 || rec.legacy[0].name != MethodOnPurchaseListFailure {
			t.Fatalf("%v: sent %+v", c.err, rec.legacy)
		}
		if got := rec.legacy[0].fields[1].Num; got != c.code {
			t.Errorf("%v: code = %d, want %d", c.err, got, c.code)
		}
	}
}

// TestCommerceResponderFollowsTransport keeps framed commerce on component 83.
func TestCommerceResponderFollowsTransport(t *testing.T) {
	fields := []protocol.Field{protocol.Text("x")}

	legacy := newCtx(t, "RequestPaymentMethods")
	rec := &recorder{}
	if err := commerceResponder(legacy, rec, MethodHandleStoreURL, fields); err != nil {
		t.Fatalf("legacy: %v", err)
	}
	if len(rec.legacy) != 1 || len(rec.framed) != 0 {
		t.Fatalf("legacy sent %+v", rec)
	}

	framed := newCtx(t, "RequestPaymentMethods")
	framed.Transport = "framed"
	rec = &recorder{}
	if err := commerceResponder(framed, rec, MethodHandleStoreURL, fields); err != nil {
		t.Fatalf("framed: %v", err)
	}
	if len(rec.framed) != 1 || rec.framed[0].component != 83 {
		t.Fatalf("framed sent %+v", rec.framed)
	}
}

func TestIsAbsoluteHTTPURL(t *testing.T) {
	valid := []string{"http://a", "https://store.example/trove", "http://127.0.0.1:8080/x"}
	for _, s := range valid {
		if !isAbsoluteHTTPURL(s) {
			t.Errorf("rejected %q", s)
		}
	}
	invalid := []string{"", "http://", "https://", "javascript:alert(1)", "store.example",
		"ftp://x", "HTTP://A", "http://" + string(bytes.Repeat([]byte("a"), 3000))}
	for _, s := range invalid {
		if isAbsoluteHTTPURL(s) {
			t.Errorf("accepted %q", s)
		}
	}
}
