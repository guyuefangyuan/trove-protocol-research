// Package handlers implements the per-method behaviour that the audit records
// permit after a request has passed its argument schema.
//
// Only GateImplemented routes have handlers here. Every other route is served
// by the generic gate in package server, which is what keeps the fail-closed
// boundary honest: there is no handler to accidentally add speculative
// behaviour to.
package handlers

import (
	"fmt"

	"trove/rpcserver/protocol"
	"trove/rpcserver/schema"
	"trove/rpcserver/store"
)

// Responder is the outbound half of a session. Implementations live in package
// server; handlers stay transport agnostic.
type Responder interface {
	// SendLegacy emits a native RPC with the given name and typed fields.
	SendLegacy(name string, fields []protocol.Field) error
	// SendFramed emits a framed RPC on a component.
	SendFramed(component uint32, method string, args []protocol.Field) error
	// SendError emits the verified generic OnError(1), whose body is 00 02.
	SendError(code int64) error
}

// Context carries everything a handler is allowed to look at.
type Context struct {
	// Method is the dispatch name that was invoked.
	Method string
	// Transport is "legacy" or "framed".
	Transport string
	// RPC is the registry entry, never nil for a dispatched request.
	RPC *schema.RPC
	// Fields holds the decoded arguments. It is only populated when the
	// registry entry has a verified schema; for GateContextOnly it is nil.
	Fields []protocol.Field
	// Store is the authoritative state.
	Store *store.Store
	// Session is the caller.
	Session *store.Session
	// Entity is the framed entity id, when the transport carried one.
	Entity    [8]byte
	HasEntity bool
	// Logf writes a server-side diagnostic. It is never sent to the client.
	Logf func(format string, args ...any)
}

// Player returns the caller's player, or nil for a context-only dispatch.
func (c *Context) Player() *store.Player {
	if c.Session == nil {
		return nil
	}
	return c.Session.Player
}

// AccountID returns the caller's account id.
func (c *Context) AccountID() string {
	if c.Session == nil {
		return ""
	}
	return c.Session.AccountID
}

// Handler is the signature of an implemented route.
type Handler func(*Context, Responder) error

// Rejected is returned by a handler that wants the generic failure path with a
// specific server-side reason. The reason is logged, never sent: the audit
// record for OnError proves the client reads only a numeric code.
type Rejected struct {
	Code   int64
	Reason string
}

func (e *Rejected) Error() string { return e.Reason }

// Reject builds a Rejected error.
func Reject(reason string, args ...any) error {
	return &Rejected{Code: 1, Reason: fmt.Sprintf(reason, args...)}
}

var handlers = map[string]Handler{}

// Register binds a handler to a method name.
func Register(name string, h Handler) {
	if _, dup := handlers[name]; dup {
		panic("handlers: duplicate registration for " + name)
	}
	handlers[name] = h
}

// Lookup finds a handler by method name.
func Lookup(name string) (Handler, bool) {
	h, ok := handlers[name]
	return h, ok
}

// Coverage verifies that exactly the GateImplemented routes have handlers and
// that no handler is registered for a route that is not implemented. It is
// called at startup so the binary cannot silently drift from the registry.
func Coverage() []error {
	var errs []error
	for _, r := range schema.All() {
		_, has := handlers[r.Name]
		switch {
		case r.Gate == schema.GateImplemented && !has:
			errs = append(errs, fmt.Errorf("handlers: %s is implemented in the registry but has no handler", r.Name))
		case r.Gate != schema.GateImplemented && has:
			errs = append(errs, fmt.Errorf("handlers: %s has a handler but gate is %s", r.Name, r.Gate))
		}
	}
	for name := range handlers {
		if _, ok := schema.Lookup(name); !ok {
			errs = append(errs, fmt.Errorf("handlers: %s has no registry entry", name))
		}
	}
	return errs
}

// Implemented lists the routes with real behaviour, for startup logs.
func Implemented() []string {
	out := make([]string, 0, len(handlers))
	for name := range handlers {
		out = append(out, name)
	}
	sortStrings(out)
	return out
}

func sortStrings(v []string) {
	for i := 1; i < len(v); i++ {
		for j := i; j > 0 && v[j] < v[j-1]; j-- {
			v[j], v[j-1] = v[j-1], v[j]
		}
	}
}

// MatchSchema reports whether fields match the ordered kinds exactly. A nil
// kinds slice means "no verified schema" and never matches.
func MatchSchema(kinds []protocol.Kind, fields []protocol.Field) error {
	if kinds == nil {
		return protocol.ErrFieldCount
	}
	if len(fields) != len(kinds) {
		return fmt.Errorf("%w: want %d, got %d", protocol.ErrFieldCount, len(kinds), len(fields))
	}
	for i, k := range kinds {
		if fields[i].Kind != k {
			return fmt.Errorf("%w: field %d want %s, got %s",
				protocol.ErrFieldKind, i, k, fields[i].Kind)
		}
	}
	return nil
}
