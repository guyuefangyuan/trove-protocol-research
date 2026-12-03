package protocol

// Legacy message chaining.
//
// A TWN plaintext frame carries a sequence of messages:
//
//	[u32 payload length][u32 msgId][payload]
//
// where payload length counts the four msgId bytes plus the body. One frame may
// carry dozens of messages, and a message never straddles a frame.
//
// The audit records name methods, not numeric ids. Routing by name therefore
// needs an explicit name<->id table, supplied by the operator; this file only
// moves the bytes and never invents an id.

import (
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

// Message is one legacy RPC message.
type Message struct {
	ID   uint32
	Body []byte
}

// MaxMessagesPerFrame bounds how many RPCs one frame may carry. Frames are
// bounded at 8 MiB, so without this a peer could demand tens of thousands of
// dispatches from a single read. The live client's busiest frame carries a few
// dozen.
const MaxMessagesPerFrame = 4096

// SplitMessages parses a plaintext frame into messages. The second return value
// is the unparsed remainder: empty when the frame ended on a message boundary,
// non-empty when the sender truncated one. Callers must not silently discard
// it, because a truncated tail is the symptom of a frame layer that handed over
// a partial payload.
func SplitMessages(b []byte) ([]Message, []byte) {
	out := make([]Message, 0, 8)
	for len(b) >= 8 {
		plen := binary.LittleEndian.Uint32(b[:4])
		if plen < 4 || uint64(len(b)) < 4+uint64(plen) {
			break
		}
		id := binary.LittleEndian.Uint32(b[4:8])
		body := b[8 : 4+plen]
		out = append(out, Message{ID: id, Body: body})
		b = b[4+plen:]
	}
	if len(b) == 0 {
		return out, nil
	}
	return out, b
}

// BuildMessage renders one message.
func BuildMessage(id uint32, body []byte) []byte {
	out := make([]byte, 8, 8+len(body))
	binary.LittleEndian.PutUint32(out, uint32(4+len(body)))
	binary.LittleEndian.PutUint32(out[4:], id)
	return append(out, body...)
}

// JoinMessages concatenates messages into one frame payload.
func JoinMessages(msgs []Message) []byte {
	var out []byte
	for _, m := range msgs {
		out = append(out, BuildMessage(m.ID, m.Body)...)
	}
	return out
}

// NameTable maps RPC names to legacy message ids and back.
//
// The table is operator supplied because the audit records establish names and
// argument schemas, not numeric dispatch ids. Loading it from a file keeps the
// mapping auditable instead of hard-coding guesses.
type NameTable struct {
	byName map[string]uint32
	byID   map[uint32]string
}

// LoadNameTable reads a JSON object of {"MethodName": 12345}.
//
// Keys starting with "_" are documentation and are skipped before the value is
// interpreted, which is what lets the shipped example file carry a comment and
// a sample block: decoding straight into map[string]uint32 would fail on the
// comment string instead of ignoring it.
func LoadNameTable(path string) (*NameTable, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	var doc map[string]json.RawMessage
	if err := json.Unmarshal(raw, &doc); err != nil {
		return nil, fmt.Errorf("name table: %w", err)
	}
	mapped := make(map[string]uint32, len(doc))
	for name, val := range doc {
		if strings.HasPrefix(name, "_") {
			continue
		}
		var id uint32
		if err := json.Unmarshal(val, &id); err != nil {
			return nil, fmt.Errorf("name table: %q is not a uint32 id: %w", name, err)
		}
		mapped[name] = id
	}
	return NewNameTable(mapped)
}

// NewNameTable builds a table from an in-memory mapping. Ids must be unique and
// non-zero: a zero id would collide with the "absent" value used by callers.
func NewNameTable(m map[string]uint32) (*NameTable, error) {
	t := &NameTable{byName: make(map[string]uint32, len(m)), byID: make(map[uint32]string, len(m))}
	for name, id := range m {
		if name == "" || id == 0 {
			return nil, fmt.Errorf("name table: invalid entry %q=%d", name, id)
		}
		if prev, dup := t.byID[id]; dup {
			return nil, fmt.Errorf("name table: id %d used by both %q and %q", id, prev, name)
		}
		t.byName[name] = id
		t.byID[id] = name
	}
	return t, nil
}

// ID resolves a method name.
func (t *NameTable) ID(name string) (uint32, bool) {
	if t == nil {
		return 0, false
	}
	id, ok := t.byName[name]
	return id, ok
}

// Name resolves a message id.
func (t *NameTable) Name(id uint32) (string, bool) {
	if t == nil {
		return "", false
	}
	name, ok := t.byID[id]
	return name, ok
}

// Len reports how many names the table holds.
func (t *NameTable) Len() int {
	if t == nil {
		return 0
	}
	return len(t.byName)
}
