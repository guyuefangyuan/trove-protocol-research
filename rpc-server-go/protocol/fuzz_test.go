package protocol

import (
	"bytes"
	"testing"
)

// The decoders all sit directly behind a socket, so "arbitrary bytes never
// panic, never hang, never allocate without bound" is a requirement, not a
// nicety. Run with:
//
//	go test ./protocol -run=^$ -fuzz=FuzzDecodeFields -fuzztime=30s

func FuzzDecodeFields(f *testing.F) {
	seeds := [][]byte{
		nil,
		{0x00, 0x02},
		{0x08, 0x01, 0x1e},
		{0x08, 0x03, 0x20, 0x02, 0x1e},
		{0x06, 0, 0, 0, 0, 0, 0, 0, 0},
		{0x02, 0x01},
		{0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff, 0xff},
	}
	for _, s := range seeds {
		f.Add(s)
	}
	f.Fuzz(func(t *testing.T, b []byte) {
		fields, err := DecodeFields(b)
		if err != nil {
			return
		}
		// A successful decode must round-trip through the encoder.
		if got := EncodeFields(fields); !bytes.Equal(got, b) {
			t.Fatalf("round-trip mismatch: in=%x out=%x", b, got)
		}
	})
}

func FuzzSplitMessages(f *testing.F) {
	f.Add([]byte{})
	f.Add(BuildMessage(1, nil))
	f.Add(JoinMessages([]Message{{ID: 1, Body: []byte{1, 2, 3}}, {ID: 2}}))
	f.Add([]byte{0xff, 0xff, 0xff, 0xff, 0, 0, 0, 0})
	f.Fuzz(func(t *testing.T, b []byte) {
		msgs, tail := SplitMessages(b)
		// Every parsed message must be reconstructible and the parse must have
		// consumed exactly len(b)-len(tail) bytes.
		used := len(b) - len(tail)
		rebuilt := JoinMessages(msgs)
		if len(rebuilt) != used {
			t.Fatalf("parsed %d messages covering %d bytes, consumed %d",
				len(msgs), len(rebuilt), used)
		}
		if !bytes.Equal(rebuilt, b[:used]) {
			t.Fatalf("rebuilt chain differs from input prefix")
		}
	})
}

func FuzzSplitFramed(f *testing.F) {
	f.Add([]byte{}, false)
	f.Add(BuildFramed(83, "RequestPaymentMethods", [8]byte{}, true, []byte{0x08, 0x01, 0x1e}), true)
	f.Add(BuildFramed(202, "Sell", [8]byte{}, false, nil), false)
	f.Fuzz(func(t *testing.T, b []byte, hasEntity bool) {
		env, err := SplitFramed(b, hasEntity)
		if err != nil {
			return
		}
		if env.Component == 0 && env.Method == "" {
			return
		}
		// Whatever the parser accepted must be inside the input.
		rebuilt := BuildFramed(env.Component, env.Method, env.Entity, env.HasEntity, env.Args)
		if len(rebuilt) != len(b) {
			t.Fatalf("rebuilt %d bytes from %d", len(rebuilt), len(b))
		}
	})
}

func FuzzReadFrame(f *testing.F) {
	f.Add([]byte{})
	f.Add([]byte{0, 0, 0, 0, 0})
	f.Add([]byte{8, 0, 0, 0, 0, 1, 2, 3, 4, 5, 6, 7, 8})
	f.Add([]byte{8, 0, 0, 0, 1, 1, 2, 3, 4, 5, 6, 7, 8})
	f.Fuzz(func(t *testing.T, b []byte) {
		stream, err := NewTWNStream(DefaultKeyHex, DefaultIVHex)
		if err != nil {
			t.Fatalf("stream: %v", err)
		}
		defer stream.Close()
		// Reading must terminate: the input is finite, and a compressed frame
		// only waits for its own bytes.
		_, _ = stream.ReadFrame(bytes.NewReader(b))
	})
}
