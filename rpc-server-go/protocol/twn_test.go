package protocol

import (
	"bytes"
	"compress/zlib"
	"encoding/binary"
	"errors"
	"io"
	"testing"
)

// sealFrame builds the wire form of one frame from the client side. Writing it
// by hand instead of calling WriteFrame lets a test choose the compression flag
// and produce deliberately malformed frames.
func sealFrame(t *testing.T, s *TWNStream, plain []byte, flag byte) []byte {
	t.Helper()
	pad := 8 - len(plain)%8
	if pad == 0 {
		pad = 8
	}
	frame := make([]byte, len(plain)+pad)
	copy(frame, plain)
	for i := len(plain); i < len(frame); i++ {
		frame[i] = byte(pad)
	}
	s.enc.XORKeyStream(frame, frame)
	hdr := make([]byte, 5)
	binary.LittleEndian.PutUint32(hdr, uint32(len(frame)))
	hdr[4] = flag
	return append(hdr, frame...)
}

func newPair(t *testing.T) (client, server *TWNStream) {
	t.Helper()
	client, err := NewTWNStream(DefaultKeyHex, DefaultIVHex)
	if err != nil {
		t.Fatalf("client stream: %v", err)
	}
	server, err = NewTWNStream(DefaultKeyHex, DefaultIVHex)
	if err != nil {
		t.Fatalf("server stream: %v", err)
	}
	t.Cleanup(server.Close)
	return client, server
}

func deflate(t *testing.T, b []byte) []byte {
	t.Helper()
	var out bytes.Buffer
	zw := zlib.NewWriter(&out)
	if _, err := zw.Write(b); err != nil {
		t.Fatalf("zlib write: %v", err)
	}
	if err := zw.Close(); err != nil {
		t.Fatalf("zlib close: %v", err)
	}
	return out.Bytes()
}

// TestWriteFrameRoundTrip covers every padding residue, including the empty
// body and the exact multiple of eight that still needs a full pad block.
func TestWriteFrameRoundTrip(t *testing.T) {
	client, server := newPair(t)
	for n := 0; n <= 17; n++ {
		plain := bytes.Repeat([]byte{byte(n)}, n)
		var wire bytes.Buffer
		if err := client.WriteFrame(&wire, plain); err != nil {
			t.Fatalf("n=%d: write: %v", n, err)
		}
		got, err := server.ReadFrame(bytes.NewReader(wire.Bytes()))
		if err != nil {
			t.Fatalf("n=%d: read: %v", n, err)
		}
		if !bytes.Equal(got, plain) {
			t.Fatalf("n=%d: got %x, want %x", n, got, plain)
		}
	}
}

// TestMessagesSurviveOneFrame is the ordinary path: one frame, several RPCs.
func TestMessagesSurviveOneFrame(t *testing.T) {
	client, server := newPair(t)
	want := []Message{
		{ID: 0x06a9613b, Body: []byte{0x00, 0x02}},
		{ID: 0x0c814638, Body: bytes.Repeat([]byte{0xaa}, 300)},
		{ID: 0x0c31a170, Body: nil},
	}
	wire := sealFrame(t, client, JoinMessages(want), 0)

	plain, err := server.ReadFrame(bytes.NewReader(wire))
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	got, tail := SplitMessages(plain)
	if len(tail) != 0 {
		t.Fatalf("trailing bytes: %x", tail)
	}
	if len(got) != len(want) {
		t.Fatalf("messages = %d, want %d", len(got), len(want))
	}
	for i := range want {
		if got[i].ID != want[i].ID || !bytes.Equal(got[i].Body, want[i].Body) {
			t.Fatalf("message %d = %08x/%x, want %08x/%x",
				i, got[i].ID, got[i].Body, want[i].ID, want[i].Body)
		}
	}
}

// TestCompressedStreamSpansFrames reproduces the real client behaviour: one
// persistent deflate stream whose compressed bytes are cut into frames, so a
// single frame may decode to nothing and the next one to everything.
func TestCompressedStreamSpansFrames(t *testing.T) {
	client, server := newPair(t)
	want := JoinMessages([]Message{
		{ID: 0x11111111, Body: bytes.Repeat([]byte{0x11}, 500)},
		{ID: 0x22222222, Body: bytes.Repeat([]byte{0x22}, 500)},
	})
	z := deflate(t, want)
	if len(z) < 8 {
		t.Fatalf("compressed payload too small to split: %d", len(z))
	}

	// Cut the deflate stream at an arbitrary byte, not at a block boundary.
	cut := len(z) / 2
	wire := append(sealFrame(t, client, z[:cut], 1), sealFrame(t, client, z[cut:], 1)...)
	r := bytes.NewReader(wire)

	var got []byte
	for i := 0; i < 2; i++ {
		chunk, err := server.ReadFrame(r)
		if err != nil {
			t.Fatalf("frame %d: %v", i, err)
		}
		got = append(got, chunk...)
	}
	if !bytes.Equal(got, want) {
		t.Fatalf("reassembled %d bytes, want %d", len(got), len(want))
	}
}

// TestLargeCompressedFrameIsComplete is the regression test for returning a
// partial inflate buffer: a single frame that expands to megabytes must come
// back whole, otherwise the message chain splitter silently drops the tail.
func TestLargeCompressedFrameIsComplete(t *testing.T) {
	client, server := newPair(t)
	// Highly compressible, so the frame itself stays small while the
	// decompressed output far exceeds one 64 KiB inflate read.
	body := bytes.Repeat([]byte{0x00, 0x02, 0x1e, 0x00}, 1<<19) // 2 MiB
	want := JoinMessages([]Message{{ID: 0x0c814638, Body: body}})

	z := deflate(t, want)
	wire := sealFrame(t, client, z, 1)

	plain, err := server.ReadFrame(bytes.NewReader(wire))
	if err != nil {
		t.Fatalf("read: %v", err)
	}
	if len(plain) != len(want) {
		t.Fatalf("decompressed %d bytes in one call, want %d", len(plain), len(want))
	}
	msgs, tail := SplitMessages(plain)
	if len(tail) != 0 {
		t.Fatalf("trailing bytes after a complete frame: %x", tail)
	}
	if len(msgs) != 1 || len(msgs[0].Body) != len(body) {
		t.Fatalf("message chain truncated: %d messages", len(msgs))
	}
}

// TestUncompressedFrameDoesNotDisturbInflate makes sure the two frame kinds can
// interleave on one connection.
func TestUncompressedFrameDoesNotDisturbInflate(t *testing.T) {
	client, server := newPair(t)
	want := JoinMessages([]Message{{ID: 1, Body: bytes.Repeat([]byte{7}, 400)}})
	z := deflate(t, want)

	wire := append(sealFrame(t, client, z, 1), sealFrame(t, client, []byte{0xde, 0xad}, 0)...)
	r := bytes.NewReader(wire)

	first, err := server.ReadFrame(r)
	if err != nil {
		t.Fatalf("compressed: %v", err)
	}
	if !bytes.Equal(first, want) {
		t.Fatalf("compressed frame = %d bytes, want %d", len(first), len(want))
	}
	second, err := server.ReadFrame(r)
	if err != nil {
		t.Fatalf("plain: %v", err)
	}
	if !bytes.Equal(second, []byte{0xde, 0xad}) {
		t.Fatalf("plain frame = %x", second)
	}
}

// TestFrameSizeBounds covers the header rejections that keep a hostile peer
// from allocating gigabytes.
func TestFrameSizeBounds(t *testing.T) {
	_, server := newPair(t)
	cases := []struct {
		name string
		wire []byte
		want error
	}{
		{"zero length", []byte{0, 0, 0, 0, 0}, ErrFrameTooLarge},
		{"oversized", func() []byte {
			h := make([]byte, 5)
			binary.LittleEndian.PutUint32(h, MaxFrameSize+1)
			return h
		}(), ErrFrameTooLarge},
	}
	for _, c := range cases {
		if _, err := server.ReadFrame(bytes.NewReader(c.wire)); !errors.Is(err, c.want) {
			t.Errorf("%s: err = %v, want %v", c.name, err, c.want)
		}
	}
}

func TestTruncatedFrame(t *testing.T) {
	_, server := newPair(t)
	wire := []byte{16, 0, 0, 0, 0, 1, 2, 3} // declares 16, supplies 3
	if _, err := server.ReadFrame(bytes.NewReader(wire)); !errors.Is(err, ErrFrameShort) {
		t.Fatalf("err = %v, want ErrFrameShort", err)
	}
}

func TestEmptyReaderIsEOF(t *testing.T) {
	_, server := newPair(t)
	if _, err := server.ReadFrame(bytes.NewReader(nil)); !errors.Is(err, io.EOF) {
		t.Fatalf("err = %v, want EOF", err)
	}
}

// TestZeroCiphertextFrameIsKeepalive pins the keepalive rule: an all-zero
// ciphertext frame is out of band, so it yields no plaintext and does not
// advance the cipher stream.
func TestZeroCiphertextFrameIsKeepalive(t *testing.T) {
	client, server := newPair(t)
	// Hitting the frame layer before any encrypted frame also proves that the
	// very first read can be a keepalive.
	keepalive := make([]byte, 5+16)
	binary.LittleEndian.PutUint32(keepalive, 16)
	got, err := server.ReadFrame(bytes.NewReader(keepalive))
	if err != nil {
		t.Fatalf("keepalive: %v", err)
	}
	if len(got) != 0 {
		t.Fatalf("keepalive produced %d bytes", len(got))
	}
	// The cipher state did not move, so the first real frame still decodes.
	next := sealFrame(t, client, []byte{0x42}, 0)
	got, err = server.ReadFrame(bytes.NewReader(next))
	if err != nil {
		t.Fatalf("after keepalive: %v", err)
	}
	if !bytes.Equal(got, []byte{0x42}) {
		t.Fatalf("after keepalive got %x", got)
	}
}

func TestBadKeyOrIV(t *testing.T) {
	if _, err := NewTWNStream("zz", DefaultIVHex); err == nil {
		t.Fatal("short key accepted")
	}
	if _, err := NewTWNStream(DefaultKeyHex, "00"); err == nil {
		t.Fatal("short IV accepted")
	}
}

func TestStripPadding(t *testing.T) {
	if _, err := stripPadding(nil); !errors.Is(err, ErrFrameShort) {
		t.Fatalf("empty: %v", err)
	}
	if _, err := stripPadding([]byte{1, 2, 0}); !errors.Is(err, ErrPad) {
		t.Fatalf("zero pad: %v", err)
	}
	if _, err := stripPadding([]byte{1, 2, 9}); !errors.Is(err, ErrPad) {
		t.Fatalf("pad > len: %v", err)
	}
	got, err := stripPadding([]byte{1, 2, 3, 3, 3, 3})
	if err != nil || !bytes.Equal(got, []byte{1, 2, 3}) {
		t.Fatalf("strip = %x, %v", got, err)
	}
}
