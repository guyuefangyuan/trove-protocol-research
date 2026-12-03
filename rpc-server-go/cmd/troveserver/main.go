// Command troveserver is an evidence-gated RPC server for the Trove protocol
// surface covered by 宝藏世界/protocol-fixes.
//
// It never guesses a transaction. Every registered method either
//   - enforces its verified native argument schema and then runs a proven,
//     server-authoritative handler, or
//   - enforces the schema and refuses with the verified generic OnError(1), or
//   - is consumed as a verified one-way request, or
//   - rejects on dispatch context alone because no schema is proven.
//
// Use "dump" to print the registry, which is the machine-readable form of the
// 60 audit records.
package main

import (
	"bufio"
	"encoding/hex"
	"encoding/json"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"time"

	"trove/rpcserver/handlers"
	"trove/rpcserver/protocol"
	"trove/rpcserver/schema"
	"trove/rpcserver/server"
	"trove/rpcserver/store"
)

func main() {
	var (
		transport = flag.String("transport", "stdio", "stdio | tcp | twn")
		listen    = flag.String("listen", ":6560", "listen address for tcp/twn")
		keyHex    = flag.String("key", protocol.DefaultKeyHex, "TWN AES-128 key (hex)")
		ivHex     = flag.String("iv", protocol.DefaultIVHex, "TWN AES-128 IV (hex)")
		msgIDs    = flag.String("msgids", "", "JSON name->msgId table, required by -transport=twn")
		twnIdle   = flag.Duration("twn-timeout", 2*time.Minute, "idle timeout per frame read/write on a twn connection")
		storeURL  = flag.String("store-url", "", "administrator-owned store URL for RequestStoreURL")
		book      = flag.String("product-book", "", "optional hex product-book payload")
		rpcCmd    = flag.String("rpc", "", "execute a single RPC command directly and exit, e.g. \"fields RequestPurchase s:starter s:classes n:999\"")
		verbose   = flag.Bool("v", true, "log dispatches")
	)
	flag.Parse()

	if errs := schema.ValidateRegistry(); len(errs) > 0 {
		for _, err := range errs {
			fmt.Fprintln(os.Stderr, "registry:", err)
		}
		os.Exit(1)
	}
	if errs := handlers.Coverage(); len(errs) > 0 {
		for _, err := range errs {
			fmt.Fprintln(os.Stderr, "handlers:", err)
		}
		os.Exit(1)
	}

	st := store.New()
	if *storeURL != "" {
		st.SetConfig("store_url", *storeURL)
	}
	if *book != "" {
		st.SetConfig("product_book", *book)
	}

	logf := func(format string, args ...any) {
		if *verbose {
			fmt.Fprintf(os.Stderr, "[srv] "+format+"\n", args...)
		}
	}
	eng := server.New(st, logf)

	singleCmd := *rpcCmd
	if singleCmd == "" && len(flag.Args()) > 0 {
		singleCmd = strings.Join(flag.Args(), " ")
	}
	if singleCmd != "" {
		runSingleCommand(eng, singleCmd, os.Stdout)
		return
	}

	stats := schema.Stats()
	logf("registry: total=%d implemented=%d one-way=%d reject=%d context-only=%d server-only=%d",
		stats["total"], stats["gate:implemented"], stats["gate:one-way"],
		stats["gate:reject"], stats["gate:context-only"], stats["gate:server-to-client"])
	logf("implemented routes: %s", strings.Join(handlers.Implemented(), ", "))

	switch *transport {
	case "dump":
		dumpRegistry(os.Stdout)
	case "stdio":
		runStdio(eng, os.Stdin, os.Stdout)
	case "tcp":
		runTCP(eng, *listen)
	case "twn":
		if *msgIDs == "" {
			fmt.Fprintln(os.Stderr, "-transport=twn requires -msgids (the audit records prove method names, not numeric ids)")
			os.Exit(2)
		}
		runTWN(eng, *listen, *keyHex, *ivHex, *msgIDs, *twnIdle)
	default:
		fmt.Fprintf(os.Stderr, "unknown transport %q\n", *transport)
		os.Exit(2)
	}
}

func runSingleCommand(eng *server.Engine, line string, w io.Writer) {
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	req, err := parseCommand(line)
	if err != nil {
		_ = enc.Encode(map[string]any{"error": err.Error()})
		os.Exit(1)
	}
	res, err := eng.Dispatch(req)
	if err != nil {
		_ = enc.Encode(map[string]any{"error": err.Error()})
		os.Exit(1)
	}
	_ = enc.Encode(res)
}

func dumpRegistry(w io.Writer) {
	type row struct {
		Name      string   `json:"name"`
		Transport string   `json:"transport"`
		Component uint32   `json:"component,omitempty"`
		Schema    string   `json:"schema"`
		Alt       []string `json:"alt,omitempty"`
		Gate      string   `json:"gate"`
		Doc       string   `json:"doc"`
		Reason    string   `json:"reason"`
	}
	out := make([]row, 0, 80)
	for _, r := range schema.All() {
		rr := row{
			Name:      r.Name,
			Transport: r.Transport.String(),
			Component: r.Component,
			Schema:    schema.FormatSchema(r.Schema),
			Gate:      r.Gate.String(),
			Doc:       r.Doc,
			Reason:    r.Reason,
		}
		for _, a := range r.Alt {
			rr.Alt = append(rr.Alt, schema.FormatSchema(a))
		}
		out = append(out, rr)
	}
	enc := json.NewEncoder(w)
	enc.SetIndent("", "  ")
	_ = enc.Encode(out)
}

// runStdio reads one command per line:
//
//	legacy <Name> [bodyHex]
//	framed <component> <Method> [argsHex]
//	fields <Name> <field>...        (field = n:<int> | u:<uint> | s:<text> | o:<hex8>)
//
// and writes one JSON result per line.
func runStdio(eng *server.Engine, r io.Reader, w io.Writer) {
	in := bufio.NewScanner(r)
	in.Buffer(make([]byte, 0, 64*1024), 4<<20)
	out := bufio.NewWriter(w)
	defer out.Flush()
	enc := json.NewEncoder(out)

	for in.Scan() {
		line := strings.TrimSpace(in.Text())
		if line == "" || strings.HasPrefix(line, "#") {
			continue
		}
		req, err := parseCommand(line)
		if err != nil {
			_ = enc.Encode(map[string]any{"error": err.Error()})
			continue
		}
		res, err := eng.Dispatch(req)
		if err != nil {
			_ = enc.Encode(map[string]any{"error": err.Error()})
			continue
		}
		_ = enc.Encode(renderResult(res))
	}
	if err := in.Err(); err != nil {
		fmt.Fprintln(os.Stderr, "stdin:", err)
	}
}

type jsonResponse struct {
	Transport string `json:"transport"`
	Component uint32 `json:"component,omitempty"`
	Name      string `json:"name"`
	BodyHex   string `json:"body_hex"`
	BodyLen   int    `json:"body_len"`
}

type jsonResult struct {
	Outcome   string         `json:"outcome"`
	Reason    string         `json:"reason,omitempty"`
	Responses []jsonResponse `json:"responses,omitempty"`
}

func renderResult(res *server.Result) jsonResult {
	jr := jsonResult{Outcome: string(res.Outcome), Reason: res.Reason}
	for _, r := range res.Responses {
		body := protocol.EncodeFields(r.Fields)
		jr.Responses = append(jr.Responses, jsonResponse{
			Transport: r.Transport,
			Component: r.Component,
			Name:      r.Name,
			BodyHex:   hex.EncodeToString(body),
			BodyLen:   len(body),
		})
	}
	return jr
}

func parseCommand(line string) (*server.Request, error) {
	parts := strings.Fields(line)
	if len(parts) == 0 {
		return nil, fmt.Errorf("empty command")
	}
	switch parts[0] {
	case "legacy":
		if len(parts) < 2 {
			return nil, fmt.Errorf("legacy needs a method name")
		}
		body, err := decodeHexOpt(parts, 2)
		if err != nil {
			return nil, err
		}
		return &server.Request{Transport: server.TransportLegacy, Name: parts[1], Body: body,
			SessionID: "stdio"}, nil
	case "framed":
		if len(parts) < 3 {
			return nil, fmt.Errorf("framed needs a component and a method")
		}
		comp, err := strconv.ParseUint(parts[1], 10, 32)
		if err != nil {
			return nil, fmt.Errorf("bad component %q", parts[1])
		}
		req := &server.Request{Transport: server.TransportFramed, Component: uint32(comp),
			Method: parts[2], SessionID: "stdio"}
		// Optional e:<hex8> carries the framed entity, which no handler reads
		// yet but which a real envelope does provide.
		rest := make([]string, 0, len(parts))
		for _, tok := range parts[3:] {
			if raw, ok := strings.CutPrefix(tok, "e:"); ok {
				b, err := hex.DecodeString(raw)
				if err != nil || len(b) != 8 {
					return nil, fmt.Errorf("bad entity %q", raw)
				}
				copy(req.Entity[:], b)
				req.HasEntity = true
				continue
			}
			rest = append(rest, tok)
		}
		// Either an explicit field list (s:/n:/u:/o:) or a hex argument blob.
		if len(rest) > 0 {
			if strings.Contains(rest[0], ":") {
				fields, err := parseFields(rest)
				if err != nil {
					return nil, err
				}
				req.Fields = fields
				return req, nil
			}
			args, err := hex.DecodeString(rest[0])
			if err != nil {
				return nil, err
			}
			req.Body = args
		}
		return req, nil
	case "fields":
		if len(parts) < 2 {
			return nil, fmt.Errorf("fields needs a method name")
		}
		fields, err := parseFields(parts[2:])
		if err != nil {
			return nil, err
		}
		return &server.Request{Transport: server.TransportLegacy, Name: parts[1],
			Fields: fields, SessionID: "stdio"}, nil
	default:
		return nil, fmt.Errorf("unknown command %q", parts[0])
	}
}

func decodeHexOpt(parts []string, idx int) ([]byte, error) {
	if len(parts) <= idx {
		return nil, nil
	}
	return hex.DecodeString(parts[idx])
}

func parseFields(tokens []string) ([]protocol.Field, error) {
	out := make([]protocol.Field, 0, len(tokens))
	for _, tok := range tokens {
		k, v, ok := strings.Cut(tok, ":")
		if !ok {
			return nil, fmt.Errorf("bad field %q", tok)
		}
		switch k {
		case "n":
			n, err := strconv.ParseInt(v, 10, 64)
			if err != nil {
				return nil, fmt.Errorf("bad numeric %q", v)
			}
			out = append(out, protocol.Numeric(n))
		case "u":
			n, err := strconv.ParseUint(v, 10, 32)
			if err != nil {
				return nil, fmt.Errorf("bad uint32 %q", v)
			}
			out = append(out, protocol.UInt(uint32(n)))
		case "s":
			out = append(out, protocol.Text(v))
		case "o":
			raw, err := hex.DecodeString(v)
			if err != nil || len(raw) != 8 {
				return nil, fmt.Errorf("bad opaque8 %q", v)
			}
			var b [8]byte
			copy(b[:], raw)
			out = append(out, protocol.Opaque8(b))
		default:
			return nil, fmt.Errorf("unknown field kind %q", k)
		}
	}
	return out, nil
}

// runTCP serves a simple length-prefixed driver protocol, useful for tests and
// for wiring the engine into an existing transport:
//
//	request : [u32 len][u8 nameLen][name][body]
//	response: repeated [u32 len][u8 nameLen][name][body]
func runTCP(eng *server.Engine, addr string) {
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "listen:", err)
		os.Exit(1)
	}
	eng.Logf("tcp listening on %s", addr)
	for {
		conn, err := ln.Accept()
		if err != nil {
			eng.Logf("accept: %v", err)
			return
		}
		go serveConn(eng, conn)
	}
}

func serveConn(eng *server.Engine, conn net.Conn) {
	defer conn.Close()
	session := conn.RemoteAddr().String()
	r := bufio.NewReader(conn)
	w := bufio.NewWriter(conn)
	for {
		name, body, err := readTLV(r)
		if err != nil {
			if err != io.EOF {
				eng.Logf("read: %v", err)
			}
			return
		}
		req := &server.Request{Transport: server.TransportLegacy, Name: name, Body: body,
			SessionID: session}
		res, err := eng.Dispatch(req)
		if err != nil {
			return
		}
		if res.Outcome == server.OutcomeRejected || res.Outcome == server.OutcomeError {
			res.Responses = append(res.Responses, server.ErrorResponse())
		}
		for _, resp := range res.Responses {
			if err := writeTLV(w, resp.Name, protocol.EncodeFields(resp.Fields)); err != nil {
				return
			}
		}
		if err := w.Flush(); err != nil {
			return
		}
	}
}

func readTLV(r *bufio.Reader) (string, []byte, error) {
	var hdr [4]byte
	if _, err := io.ReadFull(r, hdr[:]); err != nil {
		return "", nil, err
	}
	n := int(hdr[0]) | int(hdr[1])<<8 | int(hdr[2])<<16 | int(hdr[3])<<24
	if n < 1 || n > protocol.MaxFrameSize {
		return "", nil, fmt.Errorf("bad length %d", n)
	}
	buf := make([]byte, n)
	if _, err := io.ReadFull(r, buf); err != nil {
		return "", nil, err
	}
	nameLen := int(buf[0])
	if 1+nameLen > len(buf) {
		return "", nil, fmt.Errorf("bad name length")
	}
	return string(buf[1 : 1+nameLen]), buf[1+nameLen:], nil
}

func writeTLV(w *bufio.Writer, name string, body []byte) error {
	if len(name) > 255 {
		return fmt.Errorf("method name is %d bytes, the driver caps it at 255", len(name))
	}
	n := 1 + len(name) + len(body)
	hdr := []byte{byte(n), byte(n >> 8), byte(n >> 16), byte(n >> 24)}
	if _, err := w.Write(hdr); err != nil {
		return err
	}
	if err := w.WriteByte(byte(len(name))); err != nil {
		return err
	}
	if _, err := w.WriteString(name); err != nil {
		return err
	}
	_, err := w.Write(body)
	return err
}

// runTWN serves the real client framing. The RPC layer is unchanged: a frame
// may carry several length-prefixed messages, each dispatched independently.
//
// Routing needs the operator-supplied name<->msgId table because the audit
// records establish method names and argument schemas, not numeric dispatch ids.
func runTWN(eng *server.Engine, addr, keyHex, ivHex, msgIDsPath string, timeout time.Duration) {
	table, err := protocol.LoadNameTable(msgIDsPath)
	if err != nil {
		fmt.Fprintln(os.Stderr, "msgids:", err)
		os.Exit(1)
	}
	if table.Len() == 0 {
		fmt.Fprintln(os.Stderr, "msgids: the table defines no mappings; fill it from a capture "+
			"before starting twn mode, otherwise every frame is unroutable")
		os.Exit(2)
	}
	ln, err := net.Listen("tcp", addr)
	if err != nil {
		fmt.Fprintln(os.Stderr, "listen:", err)
		os.Exit(1)
	}
	eng.Logf("twn listening on %s (key=%s iv=%s names=%d timeout=%s)",
		addr, keyHex, ivHex, table.Len(), timeout)
	for {
		conn, err := ln.Accept()
		if err != nil {
			eng.Logf("accept: %v", err)
			return
		}
		go func() {
			defer conn.Close()
			peer := conn.RemoteAddr().String()
			eng.Logf("twn client %s", peer)
			sess := &server.TWNSession{
				Engine:       eng,
				Table:        table,
				KeyHex:       keyHex,
				IVHex:        ivHex,
				ReadTimeout:  timeout,
				WriteTimeout: timeout,
				SessionID:    peer,
				Logf:         eng.Logf,
			}
			stats, err := sess.Serve(conn)
			eng.Logf("twn client %s closed: frames=%d messages=%d dispatched=%d "+
				"unmapped=%d responses=%d truncated=%d err=%v",
				peer, stats.Frames, stats.Messages, stats.Dispatched,
				stats.Unmapped, stats.Responses, stats.Truncated, err)
		}()
	}
}
