package protocol

import (
	"encoding/binary"
	"errors"
)

// Framed RPC envelope.
//
// The audit records describe the framed path as
// "component + method name + entity + typed args" and prove two component
// identities (83 for commerce, 202 for item RPCs). They do not pin the byte
// order of the envelope, so this implementation states its layout explicitly
// and keeps it in one place so a capture can calibrate it without touching any
// handler:
//
//	u32 little-endian component
//	uvarint method length, then the method bytes (UTF-8)
//	optionally eight entity bytes
//	the remaining bytes are the typed argument sequence
//
// FramedEntity reports whether the caller should expect entity bytes. It is a
// server flag because the records do not prove per-method entity presence.
type FramedEnvelope struct {
	Component uint32
	Method    string
	Entity    [8]byte
	HasEntity bool
	Args      []byte
}

// ErrBadEnvelope is returned for a malformed framed envelope.
var ErrBadEnvelope = errors.New("protocol: malformed framed envelope")

// MaxMethodLen bounds a framed method name.
const MaxMethodLen = 256

// SplitFramed parses a framed envelope. hasEntity selects whether eight entity
// bytes follow the method name.
func SplitFramed(b []byte, hasEntity bool) (FramedEnvelope, error) {
	var env FramedEnvelope
	if len(b) < 4 {
		return env, ErrBadEnvelope
	}
	env.Component = binary.LittleEndian.Uint32(b[:4])
	b = b[4:]

	l, n := uvarint(b)
	if n <= 0 || l == 0 || l > MaxMethodLen {
		return env, ErrBadEnvelope
	}
	b = b[n:]
	if uint64(len(b)) < l {
		return env, ErrBadEnvelope
	}
	env.Method = string(b[:l])
	b = b[l:]

	if hasEntity {
		if len(b) < 8 {
			return env, ErrBadEnvelope
		}
		copy(env.Entity[:], b[:8])
		env.HasEntity = true
		b = b[8:]
	}
	env.Args = b
	return env, nil
}

// BuildFramed renders a framed envelope.
func BuildFramed(component uint32, method string, entity [8]byte, hasEntity bool, args []byte) []byte {
	out := make([]byte, 4, 4+1+len(method)+8+len(args))
	binary.LittleEndian.PutUint32(out, component)
	out = appendUvarint(out, uint64(len(method)))
	out = append(out, method...)
	if hasEntity {
		out = append(out, entity[:]...)
	}
	return append(out, args...)
}
