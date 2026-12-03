package server

import (
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"time"

	"trove/rpcserver/protocol"
)

// TWNSession drives one encrypted client connection.
//
// It lives here rather than in package main so the full path - frame layer,
// message chain, name table, dispatch, response encoding - can be exercised by
// a test without starting a process. main only accepts sockets.
type TWNSession struct {
	Engine *Engine
	Table  *protocol.NameTable

	KeyHex string
	IVHex  string

	// ReadTimeout bounds one frame read, WriteTimeout one frame write. Zero
	// disables the deadline, which is only appropriate when the peer is a test
	// fixture.
	ReadTimeout  time.Duration
	WriteTimeout time.Duration

	// MaxMessagesPerFrame bounds how much work one frame can demand. Zero means
	// protocol.MaxMessagesPerFrame.
	MaxMessagesPerFrame int

	// SessionID names the caller in store state. main sets it to the peer
	// address; an empty value falls back to "twn".
	SessionID string

	Logf func(format string, args ...any)
}

// TWNStats counts what one connection did, for logging and assertions.
type TWNStats struct {
	Frames     int
	Messages   int
	Dispatched int
	Unmapped   int
	Responses  int
	Truncated  int
}

func (s *TWNSession) logf(format string, args ...any) {
	if s.Logf != nil {
		s.Logf(format, args...)
	}
}

// Serve runs the connection until the peer closes it or the stream breaks. It
// never panics on hostile input: every framing problem is returned as an error.
func (s *TWNSession) Serve(conn io.ReadWriter) (TWNStats, error) {
	var stats TWNStats
	if s.Engine == nil || s.Table == nil {
		return stats, errors.New("twn session: engine and name table are required")
	}
	key, iv := s.KeyHex, s.IVHex
	if key == "" {
		key = protocol.DefaultKeyHex
	}
	if iv == "" {
		iv = protocol.DefaultIVHex
	}
	stream, err := protocol.NewTWNStream(key, iv)
	if err != nil {
		return stats, err
	}
	defer stream.Close()

	maxMsgs := s.MaxMessagesPerFrame
	if maxMsgs <= 0 {
		maxMsgs = protocol.MaxMessagesPerFrame
	}
	sessionID := s.SessionID
	if sessionID == "" {
		sessionID = "twn"
	}

	for {
		if d, ok := conn.(interface{ SetReadDeadline(time.Time) error }); ok && s.ReadTimeout > 0 {
			_ = d.SetReadDeadline(time.Now().Add(s.ReadTimeout))
		}
		plain, err := stream.ReadFrame(conn)
		if err != nil {
			if errors.Is(err, io.EOF) {
				return stats, nil
			}
			return stats, err
		}
		if len(plain) == 0 {
			// Keepalive or a frame that only completed part of a zlib block.
			continue
		}
		stats.Frames++

		msgs, tail := protocol.SplitMessages(plain)
		if len(tail) > 0 {
			stats.Truncated++
			s.logf("twn: frame ended mid-message, %d trailing bytes", len(tail))
		}
		if len(msgs) > maxMsgs {
			return stats, fmt.Errorf("twn: frame carries %d messages, limit is %d", len(msgs), maxMsgs)
		}

		for _, msg := range msgs {
			stats.Messages++
			name, ok := s.Table.Name(msg.ID)
			if !ok {
				stats.Unmapped++
				if stats.Unmapped <= 8 {
					s.logf("twn: unmapped msgId 0x%08x body=%s", msg.ID, hex.EncodeToString(msg.Body))
				} else if stats.Unmapped == 9 {
					s.logf("twn: further unmapped msgIds are not logged individually")
				}
				continue
			}
			res, err := s.Engine.Dispatch(&Request{
				Transport: TransportLegacy,
				Name:      name,
				Body:      msg.Body,
				SessionID: sessionID,
			})
			if err != nil {
				continue
			}
			stats.Dispatched++
			out := res.Responses
			if res.Outcome == OutcomeRejected || res.Outcome == OutcomeError {
				out = append(out, ErrorResponse())
			}
			for _, resp := range out {
				id, ok := s.Table.ID(resp.Name)
				if !ok {
					s.logf("twn: no msgId for outbound %s, dropped", resp.Name)
					continue
				}
				frame := protocol.BuildMessage(id, protocol.EncodeFields(resp.Fields))
				if d, ok := conn.(interface{ SetWriteDeadline(time.Time) error }); ok && s.WriteTimeout > 0 {
					_ = d.SetWriteDeadline(time.Now().Add(s.WriteTimeout))
				}
				if err := stream.WriteFrame(conn, frame); err != nil {
					return stats, err
				}
				stats.Responses++
			}
		}
	}
}
