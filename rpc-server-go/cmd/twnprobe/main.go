// Command twnprobe is a diagnostic client for the TWN transport.
//
// It exists because the server cannot be exercised end to end until a real
// connection speaks the frame format: the game client is the only other
// implementation, and using it to debug the server is a slow loop. twnprobe
// sends one frame carrying the msgIds you name, then prints every message that
// comes back with its numeric id and body.
//
// Typical use, calibrating a name table against a live server:
//
//	twnprobe -addr 127.0.0.1:6560 -ids 1,2 -body 08011e
//
// Typical use, checking the server is really listening on the real port:
//
//	twnprobe -addr 127.0.0.1:6560 -ids 0x06a9613b -body 0f
package main

import (
	"bytes"
	"compress/zlib"
	"encoding/hex"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"strconv"
	"strings"
	"time"

	"trove/rpcserver/protocol"
)

func main() {
	var (
		addr     = flag.String("addr", "127.0.0.1:6560", "server address")
		keyHex   = flag.String("key", protocol.DefaultKeyHex, "AES-128 key (hex)")
		ivHex    = flag.String("iv", protocol.DefaultIVHex, "AES-128 IV (hex)")
		ids      = flag.String("ids", "", "comma separated msgIds, decimal or 0x-prefixed")
		bodyHex  = flag.String("body", "", "hex body attached to every message")
		repeat   = flag.Int("repeat", 1, "how many frames to send")
		wait     = flag.Duration("wait", 3*time.Second, "how long to wait for responses")
		compress = flag.Bool("compress", false,
			"put the payloads in a zlib stream (flag&1), as the client does")
	)
	flag.Parse()

	table, err := parseIDs(*ids)
	if err != nil {
		fmt.Fprintln(os.Stderr, "ids:", err)
		os.Exit(2)
	}
	body, err := hex.DecodeString(strings.TrimSpace(*bodyHex))
	if err != nil {
		fmt.Fprintln(os.Stderr, "body:", err)
		os.Exit(2)
	}

	conn, err := net.DialTimeout("tcp", *addr, *wait)
	if err != nil {
		fmt.Fprintln(os.Stderr, "dial:", err)
		os.Exit(1)
	}
	defer conn.Close()

	stream, err := protocol.NewTWNStream(*keyHex, *ivHex)
	if err != nil {
		fmt.Fprintln(os.Stderr, "stream:", err)
		os.Exit(1)
	}
	defer stream.Close()

	frame := make([]byte, 0, 64)
	for _, id := range table {
		frame = append(frame, protocol.BuildMessage(id, body)...)
	}
	payload := frame
	flagByte := byte(0)
	if *compress {
		payload, err = deflate(frame)
		if err != nil {
			fmt.Fprintln(os.Stderr, "compress:", err)
			os.Exit(1)
		}
		flagByte = 1
	}

	for i := 0; i < *repeat; i++ {
		if err := stream.WriteFrameFlag(conn, payload, flagByte); err != nil {
			fmt.Fprintln(os.Stderr, "write:", err)
			os.Exit(1)
		}
	}
	fmt.Fprintf(os.Stderr, "sent %d frame(s), %d message(s), %d body bytes\n",
		*repeat, len(table), len(frame))

	deadline := time.Now().Add(*wait)
	for {
		_ = conn.SetReadDeadline(deadline)
		plain, err := stream.ReadFrame(conn)
		if err != nil {
			if err == io.EOF || isTimeout(err) {
				return
			}
			fmt.Fprintln(os.Stderr, "read:", err)
			return
		}
		msgs, tail := protocol.SplitMessages(plain)
		for _, m := range msgs {
			fmt.Printf("msgId=0x%08x len=%d body=%s\n", m.ID, len(m.Body),
				hex.EncodeToString(m.Body))
		}
		if len(tail) > 0 {
			fmt.Fprintf(os.Stderr, "warning: %d trailing bytes\n", len(tail))
		}
	}
}

func parseIDs(s string) ([]uint32, error) {
	s = strings.TrimSpace(s)
	if s == "" {
		return nil, fmt.Errorf("at least one id is required")
	}
	var out []uint32
	for _, tok := range strings.Split(s, ",") {
		tok = strings.TrimSpace(tok)
		if tok == "" {
			continue
		}
		base := 10
		if strings.HasPrefix(tok, "0x") || strings.HasPrefix(tok, "0X") {
			base = 16
			tok = tok[2:]
		}
		v, err := strconv.ParseUint(tok, base, 32)
		if err != nil {
			return nil, fmt.Errorf("bad id %q", tok)
		}
		out = append(out, uint32(v))
	}
	if len(out) == 0 {
		return nil, fmt.Errorf("at least one id is required")
	}
	return out, nil
}

func isTimeout(err error) bool {
	ne, ok := err.(net.Error)
	return ok && ne.Timeout()
}

// deflate produces one complete zlib block. A single frame is its own stream
// here, which the server handles: it restarts the decompressor when a block
// ends instead of treating the end as a connection failure.
func deflate(b []byte) ([]byte, error) {
	var out bytes.Buffer
	zw := zlib.NewWriter(&out)
	if _, err := zw.Write(b); err != nil {
		return nil, err
	}
	if err := zw.Close(); err != nil {
		return nil, err
	}
	return out.Bytes(), nil
}
