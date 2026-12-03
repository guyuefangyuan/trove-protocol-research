package main

import (
	"bufio"
	"bytes"

	"encoding/json"
	"net"
	"strings"
	"testing"
	"time"

	"trove/rpcserver/protocol"
	"trove/rpcserver/server"
	"trove/rpcserver/store"
)

func newTestEngine() *server.Engine {
	return server.New(store.New(), func(string, ...any) {})
}

func TestParseCommandLegacy(t *testing.T) {
	req, err := parseCommand("legacy RequestStoreURL 08011e")
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if req.Transport != server.TransportLegacy || req.Name != "RequestStoreURL" {
		t.Fatalf("request = %+v", req)
	}
	if !bytes.Equal(req.Body, []byte{0x08, 0x01, 0x1e}) {
		t.Fatalf("body = %x", req.Body)
	}

	req, err = parseCommand("legacy Cancel")
	if err != nil || req.Body != nil {
		t.Fatalf("no-body legacy: %+v %v", req, err)
	}

	if _, err := parseCommand("legacy Cancel zz"); err == nil {
		t.Fatal("bad hex accepted")
	}
	if _, err := parseCommand("legacy"); err == nil {
		t.Fatal("missing method accepted")
	}
}

func TestParseCommandFramed(t *testing.T) {
	req, err := parseCommand("framed 83 RequestPaymentMethods")
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	if req.Transport != server.TransportFramed || req.Component != 83 ||
		req.Method != "RequestPaymentMethods" {
		t.Fatalf("request = %+v", req)
	}

	// Explicit typed fields.
	req, err = parseCommand("framed 83 RequestPurchase s:starter s:classes n:999")
	if err != nil {
		t.Fatalf("parse fields: %v", err)
	}
	if len(req.Fields) != 3 || req.Fields[0].Str != "starter" || req.Fields[2].Num != 999 {
		t.Fatalf("fields = %+v", req.Fields)
	}

	// A hex argument blob goes through the body decoder instead.
	req, err = parseCommand("framed 83 RequestPaymentMethods 08011e")
	if err != nil {
		t.Fatalf("parse hex: %v", err)
	}
	if req.Fields != nil || !bytes.Equal(req.Body, []byte{0x08, 0x01, 0x1e}) {
		t.Fatalf("hex args = fields %+v body %x", req.Fields, req.Body)
	}

	// Entity token, both with and without arguments.
	req, err = parseCommand("framed 202 Sell e:0102030405060708 n:1")
	if err != nil {
		t.Fatalf("parse entity: %v", err)
	}
	if !req.HasEntity || req.Entity != [8]byte{1, 2, 3, 4, 5, 6, 7, 8} {
		t.Fatalf("entity = %v %+v", req.HasEntity, req.Entity)
	}
	if len(req.Fields) != 1 {
		t.Fatalf("entity args = %+v", req.Fields)
	}

	for _, bad := range []string{
		"framed", "framed x RequestPaymentMethods", "framed 83",
		"framed 83 RequestPaymentMethods zz",
		"framed 83 Sell e:0102",
	} {
		if _, err := parseCommand(bad); err == nil {
			t.Errorf("accepted %q", bad)
		}
	}
}

func TestParseFields(t *testing.T) {
	fields, err := parseFields([]string{"n:-5", "u:7", "s:hello", "o:0102030405060708"})
	if err != nil {
		t.Fatalf("parse: %v", err)
	}
	want := []protocol.Kind{protocol.KindNumeric, protocol.KindUint32,
		protocol.KindString, protocol.KindOpaque8}
	if len(fields) != len(want) {
		t.Fatalf("fields = %d", len(fields))
	}
	for i := range want {
		if fields[i].Kind != want[i] {
			t.Fatalf("field %d kind = %s, want %s", i, fields[i].Kind, want[i])
		}
	}
	if fields[0].Num != -5 || fields[1].U32 != 7 || fields[2].Str != "hello" {
		t.Fatalf("values = %+v", fields)
	}

	for _, bad := range [][]string{
		{"x:1"}, {"n:"}, {"u:-1"}, {"o:01"}, {"n"},
	} {
		if _, err := parseFields(bad); err == nil {
			t.Errorf("accepted %v", bad)
		}
	}
}

// TestStdioSession drives the CLI exactly as a user would, including the
// documented byte-exact responses.
func TestStdioSession(t *testing.T) {
	input := strings.Join([]string{
		"# comment",
		"",
		"fields RequestPaymentMethods",
		"fields RequestPurchase s:starter s:classes n:999",
		"fields RequestAdventure n:7",
		"fields giveitem",
		"legacy Cancel 08011e",
		"bogus",
	}, "\n") + "\n"

	var out bytes.Buffer
	runStdio(newTestEngine(), strings.NewReader(input), &out)

	lines := nonEmptyLines(t, out.String())
	if len(lines) != 6 {
		t.Fatalf("got %d result lines, want 6:\n%s", len(lines), out.String())
	}

	var first jsonResult
	if err := json.Unmarshal([]byte(lines[0]), &first); err != nil {
		t.Fatalf("json: %v", err)
	}
	if first.Outcome != "implemented" || len(first.Responses) != 1 {
		t.Fatalf("first = %+v", first)
	}
	if first.Responses[0].Name != "HandlePaymentMethods" || first.Responses[0].BodyHex != "08011e" {
		t.Fatalf("payment methods response = %+v", first.Responses[0])
	}

	var purchase jsonResult
	_ = json.Unmarshal([]byte(lines[1]), &purchase)
	if purchase.Responses[0].BodyHex != "080320021e" {
		t.Fatalf("purchase body = %s", purchase.Responses[0].BodyHex)
	}

	var adventure jsonResult
	_ = json.Unmarshal([]byte(lines[2]), &adventure)
	if adventure.Outcome != "rejected" || !strings.Contains(adventure.Reason, "schema mismatch") {
		t.Fatalf("adventure = %+v", adventure)
	}

	var grant jsonResult
	_ = json.Unmarshal([]byte(lines[3]), &grant)
	if grant.Outcome != "rejected" || grant.Reason == "" {
		t.Fatalf("giveitem = %+v", grant)
	}

	// A zero-field route given a body must be refused, not silently accepted.
	var cancel jsonResult
	_ = json.Unmarshal([]byte(lines[4]), &cancel)
	if cancel.Outcome != "rejected" {
		t.Fatalf("cancel with body = %+v", cancel)
	}

	var bogus map[string]any
	_ = json.Unmarshal([]byte(lines[5]), &bogus)
	if bogus["error"] == nil {
		t.Fatalf("unknown command produced %s", lines[5])
	}
}

func nonEmptyLines(t *testing.T, s string) []string {
	t.Helper()
	var out []string
	for _, line := range strings.Split(s, "\n") {
		if strings.TrimSpace(line) != "" {
			out = append(out, line)
		}
	}
	return out
}

func TestTLVRoundTrip(t *testing.T) {
	var buf bytes.Buffer
	w := bufio.NewWriter(&buf)
	if err := writeTLV(w, "RequestPaymentMethods", []byte{0x08, 0x01, 0x1e}); err != nil {
		t.Fatalf("write: %v", err)
	}
	if err := w.Flush(); err != nil {
		t.Fatalf("flush: %v", err)
	}
	name, body, err := readTLV(bufio.NewReader(&buf))
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if name != "RequestPaymentMethods" || !bytes.Equal(body, []byte{0x08, 0x01, 0x1e}) {
		t.Fatalf("read back %q %x", name, body)
	}

	if err := writeTLV(w, strings.Repeat("x", 300), nil); err == nil {
		t.Fatal("over-long name accepted")
	}
}

func TestReadTLVRejectsBadLengths(t *testing.T) {
	for _, c := range [][]byte{
		{0, 0, 0, 0},             // zero length
		{0xff, 0xff, 0xff, 0x7f}, // beyond MaxFrameSize
		{2, 0, 0, 0, 5, 'a'},     // name length past the buffer
	} {
		if _, _, err := readTLV(bufio.NewReader(bytes.NewReader(c))); err == nil {
			t.Errorf("accepted header %x", c)
		}
	}
}

// TestServeConnEmitsOnErrorForRejections covers the driver's rule that a
// refused request still produces one OnError message.
func TestServeConnEmitsOnErrorForRejections(t *testing.T) {
	eng := newTestEngine()
	client, srv := net.Pipe()
	defer client.Close()
	go serveConn(eng, srv)

	var req bytes.Buffer
	w := bufio.NewWriter(&req)
	if err := writeTLV(w, "giveitem", []byte{0xff}); err != nil {
		t.Fatalf("write: %v", err)
	}
	_ = w.Flush()
	if _, err := client.Write(req.Bytes()); err != nil {
		t.Fatalf("send: %v", err)
	}
	_ = client.SetReadDeadline(time.Now().Add(2 * time.Second))
	name, body, err := readTLV(bufio.NewReader(client))
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if name != "OnError" || !bytes.Equal(body, []byte{0x00, 0x02}) {
		t.Fatalf("got %q %x, want OnError 0002", name, body)
	}
}

// TestDumpRegistryShape keeps the registry dump usable as a machine-readable
// artifact: every row must carry its gate and its source document.
func TestDumpRegistryShape(t *testing.T) {
	var out bytes.Buffer
	dumpRegistry(&out)
	var rows []map[string]any
	if err := json.Unmarshal(out.Bytes(), &rows); err != nil {
		t.Fatalf("dump is not a JSON array: %v", err)
	}
	if len(rows) < 60 {
		t.Fatalf("dump has %d rows", len(rows))
	}
	for _, row := range rows {
		for _, key := range []string{"name", "transport", "schema", "gate", "doc", "reason"} {
			if _, ok := row[key]; !ok {
				t.Fatalf("row %v missing %q", row["name"], key)
			}
		}
	}
}
