package protocol

import (
	"os"
	"path/filepath"
	"testing"
)

// TestLoadNameTableFile covers the operator-facing file: comments are skipped,
// and every ambiguous entry is refused rather than silently resolved.
func TestLoadNameTableFile(t *testing.T) {
	dir := t.TempDir()
	path := filepath.Join(dir, "msgids.json")
	body := `{
  "_comment": "documentation keys are ignored",
  "_source": "hand derived from a capture",
  "RequestPaymentMethods": 286331153,
  "OnError": 1
}`
	if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
		t.Fatalf("write: %v", err)
	}
	table, err := LoadNameTable(path)
	if err != nil {
		t.Fatalf("load: %v", err)
	}
	if table.Len() != 2 {
		t.Fatalf("len = %d, want 2", table.Len())
	}
	id, ok := table.ID("RequestPaymentMethods")
	if !ok || id != 286331153 {
		t.Fatalf("lookup = %d, %v", id, ok)
	}
	if name, ok := table.Name(1); !ok || name != "OnError" {
		t.Fatalf("reverse lookup = %q, %v", name, ok)
	}
	if _, ok := table.ID("_comment"); ok {
		t.Fatal("comment key became a mapping")
	}
}

func TestLoadNameTableRejectsBadFiles(t *testing.T) {
	dir := t.TempDir()
	cases := map[string]string{
		"not json":   `{`,
		"zero id":    `{"A": 0}`,
		"duplicate":  `{"A": 1, "B": 1}`,
		"empty name": `{"": 5}`,
		"wrong type": `{"A": "5"}`,
		"bare array": `[1,2]`,
	}
	for name, body := range cases {
		path := filepath.Join(dir, "x.json")
		if err := os.WriteFile(path, []byte(body), 0o600); err != nil {
			t.Fatalf("%s: write: %v", name, err)
		}
		if _, err := LoadNameTable(path); err == nil {
			t.Errorf("%s: accepted", name)
		}
	}
	if _, err := LoadNameTable(filepath.Join(dir, "missing.json")); err == nil {
		t.Error("missing file accepted")
	}
}

func TestNilNameTableIsSafe(t *testing.T) {
	var table *NameTable
	if _, ok := table.ID("x"); ok {
		t.Fatal("nil table resolved an id")
	}
	if _, ok := table.Name(1); ok {
		t.Fatal("nil table resolved a name")
	}
	if table.Len() != 0 {
		t.Fatal("nil table reported entries")
	}
}

// TestShippedExampleNameTableLoads guards the artifact an operator copies first:
// it is comment-only, so it must load cleanly and define no mappings.
func TestShippedExampleNameTableLoads(t *testing.T) {
	table, err := LoadNameTable(filepath.Join("..", "msgids.example.json"))
	if err != nil {
		t.Fatalf("the shipped example must parse: %v", err)
	}
	if table.Len() != 0 {
		t.Fatalf("example file defines %d mappings; it must stay comment-only", table.Len())
	}
}

// TestSplitMessagesReportsTail pins that a truncated chain is reported, not
// silently dropped: the caller needs to know the frame layer gave it a partial
// payload.
func TestSplitMessagesReportsTail(t *testing.T) {
	full := BuildMessage(7, []byte{1, 2, 3})
	msgs, tail := SplitMessages(full)
	if len(msgs) != 1 || len(tail) != 0 {
		t.Fatalf("complete chain: %d messages, tail %x", len(msgs), tail)
	}

	short := full[:len(full)-1]
	msgs, tail = SplitMessages(short)
	if len(msgs) != 0 {
		t.Fatalf("truncated chain parsed %d messages", len(msgs))
	}
	if len(tail) != len(short) {
		t.Fatalf("tail = %x, want the whole input", tail)
	}

	// A declared length below four can never describe a message.
	if _, tail := SplitMessages([]byte{3, 0, 0, 0, 0, 0, 0, 0}); len(tail) != 8 {
		t.Fatalf("bad length header: tail %x", tail)
	}
}

func TestMaxMessagesPerFrameIsSane(t *testing.T) {
	// One minimum-size message is eight bytes, so the cap must stay below what
	// an 8 MiB frame could otherwise demand.
	if MaxMessagesPerFrame*8 > MaxFrameSize {
		t.Fatalf("MaxMessagesPerFrame %d exceeds a frame of %d bytes",
			MaxMessagesPerFrame, MaxFrameSize)
	}
}
