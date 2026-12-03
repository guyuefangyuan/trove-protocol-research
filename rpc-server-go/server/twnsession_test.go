package server

import (
	"bytes"
	"net"
	"testing"
	"time"

	"trove/rpcserver/protocol"
	"trove/rpcserver/store"
)

// twnFixture wires a session to an in-memory pipe and hands back the client
// half, so a test exercises the real frame loop rather than a stub.
type twnFixture struct {
	t      *testing.T
	client *protocol.TWNStream
	conn   net.Conn
	done   chan TWNStats
}

func newTWNFixture(t *testing.T, table *protocol.NameTable) *twnFixture {
	t.Helper()
	eng := New(store.New(), func(string, ...any) {})
	srvConn, cliConn := net.Pipe()
	sess := &TWNSession{
		Engine:       eng,
		Table:        table,
		ReadTimeout:  2 * time.Second,
		WriteTimeout: 2 * time.Second,
		SessionID:    "e2e",
	}
	done := make(chan TWNStats, 1)
	go func() {
		stats, _ := sess.Serve(srvConn)
		srvConn.Close()
		done <- stats
	}()
	client, err := protocol.NewTWNStream(protocol.DefaultKeyHex, protocol.DefaultIVHex)
	if err != nil {
		t.Fatalf("client stream: %v", err)
	}
	t.Cleanup(func() { cliConn.Close() })
	return &twnFixture{t: t, client: client, conn: cliConn, done: done}
}

func (f *twnFixture) send(msgs ...protocol.Message) {
	f.t.Helper()
	if err := f.client.WriteFrame(f.conn, protocol.JoinMessages(msgs)); err != nil {
		f.t.Fatalf("write frame: %v", err)
	}
}

func (f *twnFixture) recv() []protocol.Message {
	f.t.Helper()
	if err := f.conn.SetReadDeadline(time.Now().Add(2 * time.Second)); err != nil {
		f.t.Fatalf("deadline: %v", err)
	}
	plain, err := f.client.ReadFrame(f.conn)
	if err != nil {
		f.t.Fatalf("read frame: %v", err)
	}
	msgs, tail := protocol.SplitMessages(plain)
	if len(tail) != 0 {
		f.t.Fatalf("server sent a truncated chain: %x", tail)
	}
	return msgs
}

func e2eTable(t *testing.T) *protocol.NameTable {
	t.Helper()
	table, err := protocol.NewNameTable(map[string]uint32{
		"RequestPaymentMethods": 0x00000001,
		"OnError":               0x00000002,
		"HandlePaymentMethods":  0x00000003,
		"giveitem":              0x00000004,
	})
	if err != nil {
		t.Fatalf("name table: %v", err)
	}
	return table
}

// TestTWNSessionServesRequest is the whole stack in one test: AES frame,
// message chain, msgId lookup, schema gate, handler, response encoding.
func TestTWNSessionServesRequest(t *testing.T) {
	f := newTWNFixture(t, e2eTable(t))
	f.send(protocol.Message{ID: 1})
	msgs := f.recv()
	if len(msgs) != 1 {
		t.Fatalf("responses = %d, want 1", len(msgs))
	}
	if msgs[0].ID != 3 {
		t.Fatalf("response id = %#x, want 3", msgs[0].ID)
	}
	if !bytes.Equal(msgs[0].Body, []byte{0x08, 0x01, 0x1e}) {
		t.Fatalf("body = %x, want 08011e", msgs[0].Body)
	}
}

// TestTWNSessionUnmappedRequestKeepsConnection proves an unknown msgId is
// skipped instead of tearing the connection down.
func TestTWNSessionUnmappedRequestKeepsConnection(t *testing.T) {
	f := newTWNFixture(t, e2eTable(t))
	f.send(protocol.Message{ID: 0xdeadbeef, Body: []byte{1, 2, 3}})
	// No response, so the next request is the probe: if the session had died,
	// this write or the following read would fail.
	f.send(protocol.Message{ID: 1})
	msgs := f.recv()
	if len(msgs) != 1 || msgs[0].ID != 3 {
		t.Fatalf("after unmapped message got %+v", msgs)
	}
}

// TestTWNSessionRejectionEmitsOnError covers the fail-closed path over the wire:
// giveitem is context-only, so the client gets OnError with body 00 02.
func TestTWNSessionRejectionEmitsOnError(t *testing.T) {
	f := newTWNFixture(t, e2eTable(t))
	f.send(protocol.Message{ID: 4, Body: []byte{0x08, 0x01, 0x1e}})
	msgs := f.recv()
	if len(msgs) != 1 || msgs[0].ID != 2 {
		t.Fatalf("rejection responses = %+v", msgs)
	}
	if !bytes.Equal(msgs[0].Body, []byte{0x00, 0x02}) {
		t.Fatalf("OnError body = %x, want 0002", msgs[0].Body)
	}
}

// TestTWNSessionBatchDispatchesEveryMessage pins that one frame may carry
// several RPCs, which is how the live client sends.
func TestTWNSessionBatchDispatchesEveryMessage(t *testing.T) {
	f := newTWNFixture(t, e2eTable(t))
	f.send(
		protocol.Message{ID: 1},
		protocol.Message{ID: 1},
		protocol.Message{ID: 1},
	)
	for i := 0; i < 3; i++ {
		msgs := f.recv()
		if len(msgs) != 1 || msgs[0].ID != 3 {
			t.Fatalf("response %d = %+v", i, msgs)
		}
	}
}

// TestTWNSessionEmptyFrameIsNotAnError covers keepalive handling at session
// level: a zero frame must be skipped, not counted as a request.
func TestTWNSessionEmptyFrameIsNotAnError(t *testing.T) {
	f := newTWNFixture(t, e2eTable(t))
	keepalive := make([]byte, 5+16)
	// Length 16, flag 0, sixteen zero bytes: the keepalive shape.
	keepalive[0] = 16
	if _, err := f.conn.Write(keepalive); err != nil {
		t.Fatalf("keepalive: %v", err)
	}
	f.send(protocol.Message{ID: 1})
	if msgs := f.recv(); len(msgs) != 1 || msgs[0].ID != 3 {
		t.Fatalf("after keepalive got %+v", msgs)
	}
}

// TestTWNSessionNoTableIsAnError is the fail-closed guard: without a name table
// nothing can be routed, so the session refuses to start.
func TestTWNSessionNoTableIsAnError(t *testing.T) {
	sess := &TWNSession{Engine: New(store.New(), nil)}
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	if _, err := sess.Serve(a); err == nil {
		t.Fatal("session without a name table must fail")
	}
}

func TestTWNSessionMissingEngineIsAnError(t *testing.T) {
	sess := &TWNSession{Table: e2eTable(t)}
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	if _, err := sess.Serve(a); err == nil {
		t.Fatal("session without an engine must fail")
	}
}

// TestNameTableRejectsZeroAndDuplicates keeps the operator's file honest.
func TestNameTableRejectsZeroAndDuplicates(t *testing.T) {
	if _, err := protocol.NewNameTable(map[string]uint32{"A": 0}); err == nil {
		t.Fatal("zero id accepted")
	}
	if _, err := protocol.NewNameTable(map[string]uint32{"A": 1, "B": 1}); err == nil {
		t.Fatal("duplicate id accepted")
	}
}

// TestTWNSessionIdleTimeout proves a silent peer cannot hold a goroutine
// forever once a read timeout is configured.
func TestTWNSessionIdleTimeout(t *testing.T) {
	eng := New(store.New(), func(string, ...any) {})
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	sess := &TWNSession{
		Engine:      eng,
		Table:       e2eTable(t),
		ReadTimeout: 100 * time.Millisecond,
	}
	start := time.Now()
	_, err := sess.Serve(a)
	if err == nil {
		t.Fatal("idle session returned no error")
	}
	if elapsed := time.Since(start); elapsed > 3*time.Second {
		t.Fatalf("idle session took %s to give up", elapsed)
	}
}

// TestTWNSessionRejectsOversizedFrame keeps a declared 9 MiB frame from being
// allocated at all.
func TestTWNSessionRejectsOversizedFrame(t *testing.T) {
	eng := New(store.New(), func(string, ...any) {})
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	sess := &TWNSession{Engine: eng, Table: e2eTable(t), ReadTimeout: 2 * time.Second}
	errc := make(chan error, 1)
	go func() {
		_, err := sess.Serve(a)
		errc <- err
	}()
	hdr := []byte{0, 0, 0x90, 0x00, 0} // 9 MiB, above protocol.MaxFrameSize
	if _, err := b.Write(hdr); err != nil {
		t.Fatalf("write: %v", err)
	}
	select {
	case err := <-errc:
		if err == nil {
			t.Fatal("oversized frame ended the session without an error")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("session hung on an oversized frame")
	}
}

// TestTWNSessionSurvivesHostileFrame checks that a bad frame ends the session
// with an error rather than a panic or a hang.
func TestTWNSessionSurvivesHostileFrame(t *testing.T) {
	eng := New(store.New(), func(string, ...any) {})
	a, b := net.Pipe()
	defer a.Close()
	defer b.Close()
	sess := &TWNSession{Engine: eng, Table: e2eTable(t), ReadTimeout: time.Second}
	errc := make(chan error, 1)
	go func() {
		_, err := sess.Serve(a)
		errc <- err
	}()
	// Length 32 but only four bytes of payload, then close: the read must fail
	// on the short body, not block forever.
	if _, err := b.Write([]byte{32, 0, 0, 0, 0, 1, 2, 3, 4}); err != nil {
		t.Fatalf("write: %v", err)
	}
	b.Close()
	select {
	case err := <-errc:
		if err == nil {
			t.Fatal("truncated frame must produce an error")
		}
	case <-time.After(3 * time.Second):
		t.Fatal("session hung on a truncated frame")
	}
}
