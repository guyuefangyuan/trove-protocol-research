// Package server dispatches decoded RPC requests against the audited schema
// registry and turns the outcome into outbound RPCs.
//
// The dispatch order is fixed and is the core safety property of this server:
//
//  1. look up the registry entry           -> unknown methods never run
//  2. reject inbound server-to-client names
//  3. context-only routes never decode fields
//  4. decode and enforce the exact schema  -> malformed input never reaches a handler
//  5. run the handler, or the gate default (typed OnError / silent one-way)
package server

import (
	"errors"
	"fmt"
	"sync"

	"trove/rpcserver/handlers"
	"trove/rpcserver/protocol"
	"trove/rpcserver/schema"
	"trove/rpcserver/store"
)

// Transport names used in logs and Context.
const (
	TransportLegacy = "legacy"
	TransportFramed = "framed"
)

// Request is one inbound RPC.
type Request struct {
	Transport string
	SessionID string

	// Legacy: the dispatch name and the raw typed-field body.
	Name string
	Body []byte

	// Framed: component, method name, optional entity, and the raw argument
	// payload that follows the envelope.
	Component uint32
	Method    string
	Entity    [8]byte
	HasEntity bool

	// Fields, when non-nil, bypasses body decoding. Used by the framed path,
	// whose envelope parser already split the arguments.
	Fields []protocol.Field
}

// Response is one outbound RPC produced by a handler.
type Response struct {
	Transport string
	Name      string
	Component uint32
	Fields    []protocol.Field
}

// Outcome classifies what happened, for logging and metrics.
type Outcome string

const (
	OutcomeImplemented Outcome = "implemented"
	OutcomeOneWay      Outcome = "one-way"
	OutcomeRejected    Outcome = "rejected"
	OutcomeServerOnly  Outcome = "server-to-client"
	OutcomeError       Outcome = "error"
)

// Result is the full dispatch result.
type Result struct {
	Outcome   Outcome
	Responses []Response
	Reason    string
}

// Engine holds the shared server state.
type Engine struct {
	Store *store.Store
	Logf  func(format string, args ...any)

	mu       sync.Mutex
	seenOnce map[string]struct{}
}

// New creates an engine over a store.
func New(st *store.Store, logf func(string, ...any)) *Engine {
	if logf == nil {
		logf = func(string, ...any) {}
	}
	return &Engine{Store: st, Logf: logf, seenOnce: map[string]struct{}{}}
}

// Dispatch runs one request.
func (e *Engine) Dispatch(req *Request) (*Result, error) {
	if req == nil {
		return nil, errors.New("server: nil request")
	}
	if req.SessionID == "" {
		req.SessionID = "default"
	}

	entry, ok := e.lookup(req)
	if !ok {
		return &Result{Outcome: OutcomeError, Reason: "unregistered method"}, nil
	}

	switch entry.Gate {
	case schema.GateServerToClient:
		// A client-originated request under a notification name is rejected
		// without reading a body (LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md).
		return &Result{Outcome: OutcomeServerOnly, Reason: entry.Reason}, nil

	case schema.GateContextOnly:
		// The record proves no field layout. Decoding here would turn
		// malformed input into default zeros, which the audit explicitly
		// forbids (LEGACY_REJECTION_ARGUMENT_READ_CLEANUP_20260915.md).
		e.logOnce(entry.Name, "context-only route rejected: %s", entry.Reason)
		return &Result{Outcome: OutcomeRejected, Reason: entry.Reason}, nil
	}

	// Decode the exact schema.
	fields, err := e.fieldsFor(req)
	if err != nil {
		return &Result{Outcome: OutcomeRejected, Reason: "undecodable body: " + err.Error()}, nil
	}
	if err := matchAny(entry.Schemas(), fields); err != nil {
		return &Result{Outcome: OutcomeRejected,
			Reason: fmt.Sprintf("schema mismatch: %v", err)}, nil
	}

	ctx := &handlers.Context{
		Method:    entry.Name,
		Transport: req.Transport,
		RPC:       entry,
		Fields:    fields,
		Store:     e.Store,
		Session:   e.Store.Session(req.SessionID),
		Entity:    req.Entity,
		HasEntity: req.HasEntity,
		Logf:      e.Logf,
	}

	h, hasHandler := handlers.Lookup(entry.Name)
	if !hasHandler {
		switch entry.Gate {
		case schema.GateOneWay:
			return &Result{Outcome: OutcomeOneWay, Reason: entry.Reason}, nil
		case schema.GateReject:
			return &Result{Outcome: OutcomeRejected, Reason: entry.Reason}, nil
		default:
			return &Result{Outcome: OutcomeError,
				Reason: "no handler for gate " + entry.Gate.String()}, nil
		}
	}

	rec := &recorder{engine: e, transport: req.Transport, component: req.Component, ctx: ctx}
	if err := h(ctx, rec); err != nil {
		var rej *handlers.Rejected
		if errors.As(err, &rej) {
			return &Result{Outcome: OutcomeRejected, Responses: rec.responses,
				Reason: rej.Reason}, nil
		}
		return &Result{Outcome: OutcomeError, Responses: rec.responses,
			Reason: err.Error()}, nil
	}
	return &Result{Outcome: OutcomeImplemented, Responses: rec.responses}, nil
}

func (e *Engine) lookup(req *Request) (*schema.RPC, bool) {
	switch req.Transport {
	case TransportFramed:
		name := req.Method
		if name == "" {
			name = req.Name
		}
		return schema.LookupFramed(req.Component, name)
	default:
		return schema.Lookup(req.Name)
	}
}

func (e *Engine) fieldsFor(req *Request) ([]protocol.Field, error) {
	if req.Fields != nil {
		return req.Fields, nil
	}
	return protocol.DecodeFields(req.Body)
}

func matchAny(schemas [][]protocol.Kind, fields []protocol.Field) error {
	var first error
	for _, kinds := range schemas {
		if err := handlers.MatchSchema(kinds, fields); err == nil {
			return nil
		} else if first == nil {
			first = err
		}
	}
	if first == nil {
		first = protocol.ErrFieldCount
	}
	return first
}

func (e *Engine) logOnce(key, format string, args ...any) {
	e.mu.Lock()
	_, seen := e.seenOnce[key]
	if !seen {
		e.seenOnce[key] = struct{}{}
	}
	e.mu.Unlock()
	if !seen {
		e.Logf(format, args...)
	}
}

// recorder collects a handler's outbound RPCs.
type recorder struct {
	engine    *Engine
	transport string
	component uint32
	ctx       *handlers.Context
	responses []Response
}

func (r *recorder) SendLegacy(name string, fields []protocol.Field) error {
	r.responses = append(r.responses, Response{
		Transport: TransportLegacy,
		Name:      name,
		Fields:    fields,
	})
	return nil
}

func (r *recorder) SendFramed(component uint32, method string, fields []protocol.Field) error {
	r.responses = append(r.responses, Response{
		Transport: TransportFramed,
		Component: component,
		Name:      method,
		Fields:    fields,
	})
	return nil
}

// SendError emits the verified generic failure: OnError with body 00 02, which
// is a signed numeric field carrying 1 (not a plain uint32).
func (r *recorder) SendError(code int64) error {
	return r.SendLegacy("OnError", []protocol.Field{protocol.Numeric(code)})
}

// EncodeResponse renders a response as legacy bytes (name is not part of the
// body; the transport supplies the msgId).
func EncodeResponse(resp Response) []byte {
	return protocol.EncodeFields(resp.Fields)
}

// ErrorResponse builds the verified generic failure response: 00 02.
func ErrorResponse() Response {
	return Response{
		Transport: TransportLegacy,
		Name:      "OnError",
		Fields:    []protocol.Field{protocol.Numeric(1)},
	}
}
