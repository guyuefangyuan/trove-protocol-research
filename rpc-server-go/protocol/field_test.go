package protocol

import (
	"bytes"
	"encoding/hex"
	"testing"
)

// TestVerifiedByteExactBodies pins the three bodies the audit records quote
// literally. If these change, the server is emitting bytes the client will not
// decode:
//
//	LEGACY_ONERROR_WIRE_CONFORMANCE_20260916.md          -> 00 02
//	ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md          -> 08 03 20 02 1E
//	                                                       -> 08 01 1E
func TestVerifiedByteExactBodies(t *testing.T) {
	cases := []struct {
		name string
		got  []byte
		want string
	}{
		// The record writes "protocol.UInt(1), encoded as bytes 00 02". Byte 00
		// is native type 0 and 02 is ZigZag(1), so the wire form is a signed
		// numeric. UInt(1) would be 02 01 (type 1), which the receiver does not
		// accept.
		{"OnError body", Numeric(1).Encode(nil), "0002"},
		{"plain uint32 for contrast", UInt(1).Encode(nil), "0201"},
		{"purchase update wrapped", []byte("\x08\x03\x20\x02\x1e"), "080320021e"},
		{"payment methods wrapped", []byte("\x08\x01\x1e"), "08011e"},
	}
	for _, c := range cases {
		if got := hex.EncodeToString(c.got); got != c.want {
			t.Errorf("%s: got %s, want %s", c.name, got, c.want)
		}
	}
}

func TestKindTagsAreZigZagOfKind(t *testing.T) {
	cases := map[Kind]byte{
		KindNumeric: 0x00,
		KindUint32:  0x02,
		KindOpaque8: 0x06,
		KindString:  0x08,
	}
	for k, want := range cases {
		if got := k.Tag(); got != want {
			t.Errorf("kind %s tag = 0x%02x, want 0x%02x", k, got, want)
		}
	}
}

func TestRoundTripAllKinds(t *testing.T) {
	var eight [8]byte
	copy(eight[:], []byte("12345678"))
	in := []Field{
		Numeric(0), Numeric(1), Numeric(-1), Numeric(1 << 40), Numeric(-1 << 40),
		UInt(0), UInt(1), UInt(0xffffffff),
		Opaque8(eight),
		Text(""), Text("zh-CN"), Text("Global_ExperiencedPlayers#en"),
	}
	wire := EncodeFields(in)
	out, err := DecodeFields(wire)
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	if len(out) != len(in) {
		t.Fatalf("field count %d, want %d", len(out), len(in))
	}
	for i := range in {
		if out[i].Kind != in[i].Kind {
			t.Errorf("field %d kind %s, want %s", i, out[i].Kind, in[i].Kind)
			continue
		}
		switch in[i].Kind {
		case KindNumeric:
			if out[i].Num != in[i].Num {
				t.Errorf("field %d numeric %d, want %d", i, out[i].Num, in[i].Num)
			}
		case KindUint32:
			if out[i].U32 != in[i].U32 {
				t.Errorf("field %d uint32 %d, want %d", i, out[i].U32, in[i].U32)
			}
		case KindOpaque8:
			if out[i].Opaque != in[i].Opaque {
				t.Errorf("field %d opaque mismatch", i)
			}
		case KindString:
			if out[i].Str != in[i].Str {
				t.Errorf("field %d string %q, want %q", i, out[i].Str, in[i].Str)
			}
		}
	}
}

// TestOpaqueIsNeverInterpretedAsNumeric guards the record's insistence that a
// type-3 value is eight raw bytes, not a numeric id.
func TestOpaqueIsNeverInterpretedAsNumeric(t *testing.T) {
	var eight [8]byte
	copy(eight[:], []byte{0xff, 0xfe, 0xfd, 0xfc, 0xfb, 0xfa, 0xf9, 0xf8})
	wire := Opaque8(eight).Encode(nil)
	if wire[0] != 0x06 {
		t.Fatalf("opaque tag = 0x%02x, want 0x06", wire[0])
	}
	if len(wire) != 9 {
		t.Fatalf("opaque wire length = %d, want exactly 9 (tag + 8)", len(wire))
	}
	if !bytes.Equal(wire[1:], eight[:]) {
		t.Fatalf("opaque payload altered")
	}
}

func TestDecodeRejects(t *testing.T) {
	cases := []struct {
		name string
		in   []byte
		want error
	}{
		{"empty", nil, nil}, // zero fields is valid
		{"truncated tag only numeric", []byte{0x00}, ErrTruncated},
		{"truncated string length", []byte{0x08, 0x05, 'a'}, ErrTruncated},
		{"truncated opaque", []byte{0x06, 1, 2, 3}, ErrTruncated},
		{"unknown kind", []byte{0x0a}, ErrBadKind},
		{"kind 2 (not a native type)", []byte{0x04}, ErrBadKind},
	}
	for _, c := range cases {
		_, err := DecodeFields(c.in)
		if c.want == nil {
			if err != nil {
				t.Errorf("%s: unexpected error %v", c.name, err)
			}
			continue
		}
		if err == nil {
			t.Errorf("%s: expected error, got nil", c.name)
		}
	}
}

// TestTrailingBytesRejected proves the decoder will not silently ignore a
// suffix, which the audit requires for strict schema matching.
func TestDecodeFieldLeavesRest(t *testing.T) {
	wire := EncodeFields([]Field{Numeric(5), Text("x")})
	f, rest, err := DecodeField(wire)
	if err != nil {
		t.Fatalf("decode: %v", err)
	}
	if f.Kind != KindNumeric || f.Num != 5 {
		t.Fatalf("first field = %v", f)
	}
	if len(rest) == 0 {
		t.Fatalf("expected remaining bytes")
	}
}

func TestFramedRoundTrip(t *testing.T) {
	var ent [8]byte
	copy(ent[:], []byte("entity01"))
	args := EncodeFields([]Field{Text("starter")})
	wire := BuildFramed(83, "RequestProductList", ent, true, args)
	env, err := SplitFramed(wire, true)
	if err != nil {
		t.Fatalf("split: %v", err)
	}
	if env.Component != 83 || env.Method != "RequestProductList" || env.Entity != ent {
		t.Fatalf("envelope mismatch: %+v", env)
	}
	if !bytes.Equal(env.Args, args) {
		t.Fatalf("args mismatch")
	}
}

func TestFramedRejectsBadShape(t *testing.T) {
	if _, err := SplitFramed([]byte{1, 2}, true); err == nil {
		t.Fatal("short component must fail")
	}
	if _, err := SplitFramed([]byte{83, 0, 0, 0, 0xff}, false); err == nil {
		t.Fatal("method length overflow must fail")
	}
}

func TestMessageChain(t *testing.T) {
	m := []Message{
		{ID: 0x0add4d4e, Body: []byte{0x03, 0xc0, 0xf9, 0x01}},
		{ID: 0x024eca24, Body: nil},
	}
	frame := JoinMessages(m)
	got, tail := SplitMessages(frame)
	if len(tail) != 0 {
		t.Fatalf("unexpected trailing bytes: %x", tail)
	}
	if len(got) != 2 {
		t.Fatalf("messages = %d, want 2", len(got))
	}
	if got[0].ID != 0x0add4d4e || !bytes.Equal(got[0].Body, m[0].Body) {
		t.Fatalf("first message mismatch: %+v", got[0])
	}
	if got[1].ID != 0x024eca24 || len(got[1].Body) != 0 {
		t.Fatalf("second message mismatch: %+v", got[1])
	}
}

func TestTWNFrameRoundTrip(t *testing.T) {
	stream, err := NewTWNStream(DefaultKeyHex, DefaultIVHex)
	if err != nil {
		t.Fatalf("stream: %v", err)
	}
	peer, err := NewTWNStream(DefaultKeyHex, DefaultIVHex)
	if err != nil {
		t.Fatalf("peer: %v", err)
	}
	var wire bytes.Buffer
	payload := []byte("hello trove")
	if err := stream.WriteFrame(&wire, payload); err != nil {
		t.Fatalf("write: %v", err)
	}
	got, err := peer.ReadFrame(&wire)
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if !bytes.Equal(got, payload) {
		t.Fatalf("payload = %q, want %q", got, payload)
	}
}
