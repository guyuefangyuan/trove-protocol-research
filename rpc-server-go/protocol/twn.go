package protocol

// TWN transport framing.
//
// This reproduces the framing established for the live client:
//
//	[u32 little-endian length][u8 flag][AES-128-CFB ciphertext]
//
// Each direction is one continuous CFB-128 stream: the cipher state is never
// reset between frames. When flag&1 is set the plaintext joins a persistent
// zlib stream, so a frame may carry a fragment of a compressed block rather than
// a complete one. The plaintext ends with a padding byte whose value is the pad
// length; padding is stripped before decompression.
//
// The frame layer is deliberately separate from the RPC layer: it only moves
// bytes. Everything the audit records prove lives in field.go and framed.go.

import (
	"compress/zlib"
	"crypto/aes"
	"crypto/cipher"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"sync"
)

// DefaultKeyHex and DefaultIVHex are the recovered TWN stream parameters.
const (
	DefaultKeyHex = "cbf2fc0534484d93ac55d48bed1c1f00"
	DefaultIVHex  = "9aa9eff54c9443e59eed553f1200c100"
)

// TWN errors.
var (
	ErrFrameTooLarge = errors.New("protocol: TWN frame too large")
	ErrFrameShort    = errors.New("protocol: TWN frame truncated")
	ErrPad           = errors.New("protocol: TWN padding out of range")
	ErrInflateBuffer = errors.New("protocol: decompressed data exceeds the buffer limit")
)

// MaxFrameSize bounds a single TWN frame.
const MaxFrameSize = 8 << 20

// MaxInflateBuffer bounds the decompressed bytes one frame may expand to before
// the caller drains them. A few kilobytes of deflate can describe gigabytes, so
// an unbounded buffer would let a single frame exhaust memory.
const MaxInflateBuffer = 64 << 20

// inflatePump is the io.Reader that feeds zlib, plus the output queue that
// ReadFrame drains.
//
// The important part is the idle contract: pump.Read sets blocked only when the
// decompressor has consumed every byte handed to it, so a caller observing
// blocked==true knows the frame's expansion is complete. That replaces a fixed
// sleep, which returned arbitrary prefixes of a large frame and silently
// truncated the message chain built on top of it.
type inflatePump struct {
	mu      sync.Mutex
	cond    *sync.Cond
	in      []byte
	out     []byte
	blocked bool
	closed  bool
	err     error
	over    bool
	limit   int
}

func newInflatePump(limit int) *inflatePump {
	p := &inflatePump{limit: limit}
	p.cond = sync.NewCond(&p.mu)
	return p
}

// Read implements io.Reader for the zlib reader. It blocks until input is
// available, so blocked==true is exactly "no work left".
func (p *inflatePump) Read(b []byte) (int, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	for len(p.in) == 0 {
		if p.closed {
			return 0, io.EOF
		}
		p.blocked = true
		p.cond.Broadcast()
		p.cond.Wait()
	}
	n := copy(b, p.in)
	p.in = p.in[n:]
	return n, nil
}

// write hands over more compressed bytes. Clearing blocked here, under the same
// lock, is what makes the idle contract sound: a caller that observes
// blocked==false knows the decompressor has not yet caught up with this write.
func (p *inflatePump) write(b []byte) {
	p.mu.Lock()
	p.in = append(p.in, b...)
	p.blocked = false
	p.cond.Broadcast()
	p.mu.Unlock()
}

func (p *inflatePump) pushOut(b []byte) {
	p.mu.Lock()
	if len(p.out)+len(b) > p.limit {
		p.over = true
	} else {
		p.out = append(p.out, b...)
	}
	p.cond.Broadcast()
	p.mu.Unlock()
}

func (p *inflatePump) fail(err error) {
	p.mu.Lock()
	if p.err == nil {
		p.err = err
	}
	p.cond.Broadcast()
	p.mu.Unlock()
}

// idle waits until the decompressor has nothing left to do for the bytes handed
// to it so far, then returns everything it produced.
func (p *inflatePump) idle() ([]byte, error) {
	p.mu.Lock()
	defer p.mu.Unlock()
	for !p.blocked && !p.closed && p.err == nil && !p.over {
		p.cond.Wait()
	}
	out := p.out
	p.out = nil
	switch {
	case p.over:
		return out, ErrInflateBuffer
	case p.err != nil:
		return out, p.err
	default:
		return out, nil
	}
}

func (p *inflatePump) close() {
	p.mu.Lock()
	p.closed = true
	p.cond.Broadcast()
	p.mu.Unlock()
}

// TWNStream owns the two cipher states for one connection.
type TWNStream struct {
	dec cipher.Stream
	enc cipher.Stream

	mu   sync.Mutex
	pump *inflatePump
}

// NewTWNStream builds a stream from hex key and IV.
func NewTWNStream(keyHex, ivHex string) (*TWNStream, error) {
	key, err := hex.DecodeString(keyHex)
	if err != nil || len(key) != 16 {
		return nil, fmt.Errorf("protocol: bad TWN key")
	}
	iv, err := hex.DecodeString(ivHex)
	if err != nil || len(iv) != 16 {
		return nil, fmt.Errorf("protocol: bad TWN IV")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	return &TWNStream{
		dec: cipher.NewCFBDecrypter(block, iv),
		enc: cipher.NewCFBEncrypter(block, iv),
	}, nil
}

// ReadFrame reads one frame, decrypts it, strips padding, and returns the
// plaintext. Compressed frames are fed to the persistent inflate stream; the
// returned slice is the complete output those bytes produced, which is empty
// only when the frame ended in the middle of a zlib block.
func (s *TWNStream) ReadFrame(r io.Reader) ([]byte, error) {
	var hdr [5]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return nil, err
	}
	n := binary.LittleEndian.Uint32(hdr[:4])
	if n == 0 || n > MaxFrameSize {
		return nil, ErrFrameTooLarge
	}
	flag := hdr[4]
	buf := make([]byte, n)
	if _, err := io.ReadFull(r, buf); err != nil {
		return nil, ErrFrameShort
	}
	// Keepalives are sent as an unencrypted run of zero bytes. They sit outside
	// the cipher stream, so the frame is consumed without advancing it: that is
	// the only reading under which a keepalive is useful, since a sender that
	// encrypted it could not know the receiver's keystream offset either.
	if isZero(buf) {
		return nil, nil
	}

	s.dec.XORKeyStream(buf, buf)
	plain, err := stripPadding(buf)
	if err != nil {
		return nil, err
	}
	if flag&1 == 0 {
		return plain, nil
	}
	return s.inflate(plain)
}

func isZero(b []byte) bool {
	for _, c := range b {
		if c != 0 {
			return false
		}
	}
	return true
}

// inflate joins a persistent zlib stream and returns everything the buffer
// produced for the bytes just handed over.
func (s *TWNStream) inflate(plain []byte) ([]byte, error) {
	pump := s.pumpFor()
	pump.write(plain)
	out, err := pump.idle()
	switch {
	case errors.Is(err, io.EOF):
		// The sender closed its deflate block. Start a fresh stream for the
		// next compressed frame instead of failing the connection.
		s.resetInflate()
		return out, nil
	case err != nil:
		return out, err
	default:
		return out, nil
	}
}

// pumpFor returns the connection's decompressor, starting it on first use. The
// zlib reader is constructed inside the goroutine: building it here would block
// on the header before ReadFrame had a chance to hand over any input.
func (s *TWNStream) pumpFor() *inflatePump {
	s.mu.Lock()
	defer s.mu.Unlock()
	if s.pump != nil {
		return s.pump
	}
	p := newInflatePump(MaxInflateBuffer)
	s.pump = p
	go inflateLoop(p)
	return p
}

func (s *TWNStream) resetInflate() {
	s.mu.Lock()
	p := s.pump
	s.pump = nil
	s.mu.Unlock()
	if p != nil {
		p.close()
	}
}

func inflateLoop(p *inflatePump) {
	zr, err := zlib.NewReader(p)
	if err != nil {
		p.fail(err)
		return
	}
	defer zr.Close()
	buf := make([]byte, 64<<10)
	for {
		n, err := zr.Read(buf)
		if n > 0 {
			p.pushOut(buf[:n])
		}
		if err != nil {
			p.fail(err)
			return
		}
		if n == 0 {
			// No progress and no error would spin forever.
			p.fail(io.ErrNoProgress)
			return
		}
	}
}

// InflateError reports a permanent decompression failure, if any.
func (s *TWNStream) InflateError() error {
	s.mu.Lock()
	p := s.pump
	s.mu.Unlock()
	if p == nil {
		return nil
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	return p.err
}

// Close releases the persistent inflate stream.
func (s *TWNStream) Close() {
	s.resetInflate()
}

// WriteFrame encrypts and writes one frame.
//
// compress is intentionally not offered: the client's inbound direction uses a
// single continuous deflate stream, and a per-frame zlib block would corrupt it
// for a receiver that reuses one decompressor. Sending uncompressed frames with
// flag 0 is always valid.
func (s *TWNStream) WriteFrame(w io.Writer, plain []byte) error {
	return s.WriteFrameFlag(w, plain, 0)
}

// WriteFrameFlag writes one frame with an explicit flag byte. A non-zero
// flag&1 declares that the plaintext joins the caller's persistent deflate
// stream; the caller owns that stream because only it knows where the block
// boundaries are. It exists so a captured frame can be replayed byte for byte
// and so tests can exercise the compressed path.
func (s *TWNStream) WriteFrameFlag(w io.Writer, plain []byte, flag byte) error {
	pad := 8 - len(plain)%8
	if pad == 0 {
		pad = 8
	}
	frame := make([]byte, len(plain)+pad)
	copy(frame, plain)
	for i := len(plain); i < len(frame); i++ {
		frame[i] = byte(pad)
	}
	head := make([]byte, 5)
	binary.LittleEndian.PutUint32(head, uint32(len(frame)))
	head[4] = flag
	s.enc.XORKeyStream(frame, frame)

	if _, err := w.Write(head); err != nil {
		return err
	}
	_, err := w.Write(frame)
	return err
}

func stripPadding(b []byte) ([]byte, error) {
	if len(b) == 0 {
		return nil, ErrFrameShort
	}
	pad := int(b[len(b)-1])
	if pad == 0 || pad > len(b) {
		return nil, ErrPad
	}
	return b[:len(b)-pad], nil
}
