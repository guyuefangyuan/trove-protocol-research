// Package protocol implements the Trove RPC wire primitives that the
// protocol-fixes audit records establish from the 1.0.1110 client.
//
// The native type identifiers were proven in
// ECONOMY_FRAMED_NATIVE_TAG_AND_STEAM_COMPLETION_SCHEMA_20260916.md:
//
//	0  signed numeric   0x904900 -> 0x9BD3D0(0), then ZigZag value
//	1  plain uint32     0x801F10 -> 0x9BD3D0(1), then unsigned LEB128 value
//	3  eight raw bytes  0xACE000 -> 0x9BD3D0(3) -> 0x4D9910 (always 8 bytes)
//	4  UTF-8 string     0xACE1A0 -> 0x9BD3D0(4), length + raw bytes
//
// 0x9BD3D0 ZigZag-encodes the type identifier before writing it, so the
// on-wire tag byte for a field of kind k is zigzag(k):
//
//	kind 0 -> 0x00
//	kind 1 -> 0x02
//	kind 3 -> 0x06
//	kind 4 -> 0x08
//
// That mapping is independently confirmed by two byte-exact bodies recorded in
// the audit directory:
//
//	OnError body            = 00 02          (type 0, zigzag value 1)
//	HandlePurchaseUpdate    = 08 03 20 02 1E (type 4, len 3, property bytes)
//	HandlePaymentMethods    = 08 01 1E       (type 4, len 1, property bytes)
package protocol

import (
	"errors"
	"fmt"
)

// Kind is a native field type identifier.
type Kind uint8

const (
	KindNumeric Kind = 0 // signed numeric, ZigZag encoded
	KindUint32  Kind = 1 // plain uint32, unsigned LEB128
	KindOpaque8 Kind = 3 // exactly eight raw bytes, never interpreted as an id
	KindString  Kind = 4 // UTF-8 string, length prefixed
)

// String renders a kind for diagnostics.
func (k Kind) String() string {
	switch k {
	case KindNumeric:
		return "numeric"
	case KindUint32:
		return "plain_uint32"
	case KindOpaque8:
		return "opaque8"
	case KindString:
		return "string"
	default:
		return fmt.Sprintf("kind(%d)", uint8(k))
	}
}

// Tag returns the on-wire tag byte: the ZigZag encoding of the kind.
func (k Kind) Tag() byte { return byte(zigzagEncode(int64(k))) }

// Field is one decoded native RPC argument.
type Field struct {
	Kind   Kind
	Num    int64
	U32    uint32
	Opaque [8]byte
	Str    string
}

// Numeric builds a signed numeric field (native type 0).
func Numeric(v int64) Field { return Field{Kind: KindNumeric, Num: v} }

// UInt builds a plain uint32 field (native type 1).
func UInt(v uint32) Field { return Field{Kind: KindUint32, U32: v} }

// Opaque8 builds a fixed eight-byte field (native type 3).
func Opaque8(b [8]byte) Field { return Field{Kind: KindOpaque8, Opaque: b} }

// Text builds a UTF-8 string field (native type 4).
func Text(s string) Field { return Field{Kind: KindString, Str: s} }

// BytesField builds a type-4 field whose payload is raw bytes. Type 4 is used
// both for UTF-8 strings and for the typed-byte property objects that the
// commerce receiver decodes (see server/commerce_response.go).
func BytesField(b []byte) Field { return Field{Kind: KindString, Str: string(b)} }

// Bytes returns the raw payload of a field without interpreting it.
func (f Field) Bytes() []byte {
	switch f.Kind {
	case KindString:
		return []byte(f.Str)
	case KindOpaque8:
		b := make([]byte, 8)
		copy(b, f.Opaque[:])
		return b
	default:
		return nil
	}
}

// String renders a field for logs without exposing raw bytes.
func (f Field) String() string {
	switch f.Kind {
	case KindNumeric:
		return fmt.Sprintf("numeric(%d)", f.Num)
	case KindUint32:
		return fmt.Sprintf("uint32(%d)", f.U32)
	case KindOpaque8:
		return "opaque8"
	case KindString:
		if len(f.Str) <= 32 {
			return fmt.Sprintf("string(%q)", f.Str)
		}
		return fmt.Sprintf("string(len=%d)", len(f.Str))
	default:
		return "unknown"
	}
}

// Errors returned by the decoders. Callers must treat every one of them as a
// reject: the audit records require malformed schemas to be refused before
// business logic runs.
var (
	ErrTruncated  = errors.New("protocol: truncated field")
	ErrBadKind    = errors.New("protocol: unknown or unsupported field kind")
	ErrBadLength  = errors.New("protocol: field length out of range")
	ErrTrailing   = errors.New("protocol: trailing bytes after last field")
	ErrFieldCount = errors.New("protocol: unexpected field count")
	ErrFieldKind  = errors.New("protocol: unexpected field kind")
)

// MaxStringLen bounds a decoded string/blob payload.
const MaxStringLen = 1 << 20

// Encode appends the wire form of f to dst.
func (f Field) Encode(dst []byte) []byte {
	dst = append(dst, f.Kind.Tag())
	switch f.Kind {
	case KindNumeric:
		return appendUvarint(dst, zigzagEncode(f.Num))
	case KindUint32:
		return appendUvarint(dst, uint64(f.U32))
	case KindOpaque8:
		return append(dst, f.Opaque[:]...)
	case KindString:
		dst = appendUvarint(dst, uint64(len(f.Str)))
		return append(dst, f.Str...)
	default:
		return dst
	}
}

// DecodeField decodes exactly one field from b and returns the rest.
func DecodeField(b []byte) (Field, []byte, error) {
	if len(b) == 0 {
		return Field{}, nil, ErrTruncated
	}
	kindVal, n := uvarint(b)
	if n <= 0 {
		return Field{}, nil, ErrTruncated
	}
	// Validate before the uint8 conversion: zigzagDecode can yield a negative
	// or out-of-range number, and truncating it would silently turn a hostile
	// tag into a valid kind (0x1bff decodes to -3584, i.e. kind 0 after a cast).
	k := zigzagDecode(kindVal)
	switch k {
	case int64(KindNumeric), int64(KindUint32), int64(KindOpaque8), int64(KindString):
	default:
		return Field{}, nil, ErrBadKind
	}
	kind := Kind(k)
	rest := b[n:]
	f := Field{Kind: kind}
	switch kind {
	case KindNumeric:
		v, n2 := uvarint(rest)
		if n2 <= 0 {
			return Field{}, nil, ErrTruncated
		}
		f.Num = zigzagDecode(v)
		return f, rest[n2:], nil
	case KindUint32:
		v, n2 := uvarint(rest)
		if n2 <= 0 {
			return Field{}, nil, ErrTruncated
		}
		if v > 0xffffffff {
			return Field{}, nil, ErrBadLength
		}
		f.U32 = uint32(v)
		return f, rest[n2:], nil
	case KindOpaque8:
		if len(rest) < 8 {
			return Field{}, nil, ErrTruncated
		}
		copy(f.Opaque[:], rest[:8])
		return f, rest[8:], nil
	case KindString:
		l, n2 := uvarint(rest)
		if n2 <= 0 {
			return Field{}, nil, ErrTruncated
		}
		if l > MaxStringLen {
			return Field{}, nil, ErrBadLength
		}
		rest = rest[n2:]
		if uint64(len(rest)) < l {
			return Field{}, nil, ErrTruncated
		}
		f.Str = string(rest[:l])
		return f, rest[l:], nil
	default:
		return Field{}, nil, ErrBadKind
	}
}

// DecodeFields decodes a whole field sequence. It requires the payload to be
// consumed exactly; trailing bytes are an error, never ignored.
func DecodeFields(b []byte) ([]Field, error) {
	out := make([]Field, 0, 4)
	for len(b) > 0 {
		f, rest, err := DecodeField(b)
		if err != nil {
			return nil, err
		}
		out = append(out, f)
		b = rest
	}
	return out, nil
}

// EncodeFields serialises a field sequence.
func EncodeFields(fields []Field) []byte {
	var out []byte
	for _, f := range fields {
		out = f.Encode(out)
	}
	return out
}

func zigzagEncode(v int64) uint64 { return uint64(v<<1) ^ uint64(v>>63) }

func zigzagDecode(v uint64) int64 { return int64(v>>1) ^ -int64(v&1) }

func appendUvarint(dst []byte, v uint64) []byte {
	for v >= 0x80 {
		dst = append(dst, byte(v)|0x80)
		v >>= 7
	}
	return append(dst, byte(v))
}

// uvarint decodes an unsigned LEB128 value. n == 0 means truncated or
// non-canonical. Overlong forms are refused so one value cannot have two wire
// encodings: a multi-byte LEB128 never ends in a zero byte.
func uvarint(b []byte) (uint64, int) {
	var v uint64
	var s uint
	for i := 0; i < len(b); i++ {
		c := b[i]
		if c < 0x80 {
			if i > 9 || (i == 9 && c > 1) {
				return 0, 0
			}
			if i > 0 && c == 0 {
				return 0, 0
			}
			return v | uint64(c)<<s, i + 1
		}
		v |= uint64(c&0x7f) << s
		s += 7
		if s >= 64 {
			return 0, 0
		}
	}
	return 0, 0
}
