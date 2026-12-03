// Package schema is the declarative registry of every RPC the protocol-fixes
// audit records cover, together with the evidence boundary each one landed on.
//
// The registry is the single source of truth for:
//   - which transport(s) carry the method,
//   - the exact ordered native argument schema,
//   - what the server is allowed to do once the schema validates.
//
// Adding a route without an audit record is forbidden by policy: every entry
// carries the Doc field naming the record that justifies it.
package schema

import (
	"fmt"

	"trove/rpcserver/protocol"
)

// Transport is a bit set of the transports a method is reachable on.
type Transport uint8

const (
	Legacy Transport = 1 << 0 // native RPC path, method name + typed fields
	Framed Transport = 1 << 1 // AES framed path, component + method + entity + args
)

// Has reports whether t includes other.
func (t Transport) Has(other Transport) bool { return t&other != 0 }

// String renders the transport set.
func (t Transport) String() string {
	switch t {
	case Legacy:
		return "legacy"
	case Framed:
		return "framed"
	case Legacy | Framed:
		return "legacy+framed"
	default:
		return "none"
	}
}

// Gate is what the server does after a request passes its argument schema.
//
// The audit records only ever permit four outcomes. In particular there is no
// "guess a success response" outcome, and no route may mutate authoritative
// state without a verified transaction contract.
type Gate uint8

const (
	// GateReject validates the schema and then refuses the action with the
	// verified generic OnError(1). Used where the business contract (cost
	// table, ownership, authorization, response payload) is unproven.
	GateReject Gate = iota

	// GateOneWay validates the schema and then consumes the request silently.
	// Used where the client constructor proves an empty or fire-and-forget
	// request and the server has no authoritative state to change.
	GateOneWay

	// GateImplemented validates the schema and runs a verified transaction.
	GateImplemented

	// GateContextOnly has no verified argument schema at all: the handler may
	// only check the dispatch context, then reject. Reading fields here would
	// turn malformed input into default zeros.
	GateContextOnly

	// GateServerToClient marks a name that is a server-originated
	// notification. An inbound client request under this name is rejected.
	GateServerToClient
)

// String renders a gate.
func (g Gate) String() string {
	switch g {
	case GateReject:
		return "reject"
	case GateOneWay:
		return "one-way"
	case GateImplemented:
		return "implemented"
	case GateContextOnly:
		return "context-only"
	case GateServerToClient:
		return "server-to-client"
	default:
		return "unknown"
	}
}

// Framed component identities proven by the audit records.
const (
	// ComponentCommerce is the component-83 commerce family
	// (ECONOMY_COMPONENT_GATE_AND_STEAM_FAILURE_20260916.md: the component
	// identity function at 0x6FF590 returns 83).
	ComponentCommerce uint32 = 83

	// ComponentItemRPC is the authoritative framed item path
	// (LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md: "Component-202 on the
	// AES framed transport remains the only authoritative item-RPC path").
	ComponentItemRPC uint32 = 202

	// ComponentAny matches by method name on any component.
	ComponentAny uint32 = 0
)

// RPC is one audited method.
type RPC struct {
	// Name is the dispatch name, exactly as the client registers it.
	Name string

	// Transport is the set of transports the method appears on.
	Transport Transport

	// Component is the framed component id, or ComponentAny when the record
	// does not pin the method to a component.
	Component uint32

	// Schema is the exact ordered native argument shape. A nil Schema means
	// no schema has been verified (only valid with GateContextOnly).
	// A non-nil but empty Schema means the verified shape is zero fields.
	Schema []protocol.Kind

	// Alt holds additional verified constructor shapes. The audit records
	// require this for Upgrade and UpgradeItem, whose client call sites use
	// more than one serializer.
	Alt [][]protocol.Kind

	// Gate is the permitted post-validation behaviour.
	Gate Gate

	// Doc names the audit record that justifies this entry.
	Doc string

	// Reason states the evidence boundary in one line.
	Reason string
}

// Schemas returns every accepted shape, primary first.
func (r RPC) Schemas() [][]protocol.Kind {
	out := make([][]protocol.Kind, 0, 1+len(r.Alt))
	if r.Schema != nil {
		out = append(out, r.Schema)
	}
	out = append(out, r.Alt...)
	return out
}

// ZeroField reports whether the only verified shape is an empty body.
func (r RPC) ZeroField() bool {
	if r.Schema == nil || len(r.Schema) != 0 {
		return false
	}
	return len(r.Alt) == 0
}

// Validate checks internal consistency of a registry entry.
func (r RPC) Validate() error {
	if r.Name == "" {
		return fmt.Errorf("schema: empty RPC name")
	}
	if r.Transport == 0 {
		return fmt.Errorf("schema: %s has no transport", r.Name)
	}
	switch r.Gate {
	case GateContextOnly:
		if r.Schema != nil || len(r.Alt) > 0 {
			return fmt.Errorf("schema: %s is context-only but declares a schema", r.Name)
		}
	case GateServerToClient:
		// Schema is optional; such a name must never be treated as an
		// inbound request regardless of shape.
	default:
		if r.Schema == nil {
			return fmt.Errorf("schema: %s gate %s requires a verified schema", r.Name, r.Gate)
		}
	}
	if r.Transport.Has(Framed) && r.Component == ComponentAny && r.Reason == "" {
		// A framed name that is not pinned to a component is allowed, but the
		// entry must say why (some records only prove the method name).
		return fmt.Errorf("schema: %s is framed without a component and without a reason", r.Name)
	}
	return nil
}

// FormatSchema renders a schema for logs and docs.
func FormatSchema(kinds []protocol.Kind) string {
	if kinds == nil {
		return "<unverified>"
	}
	if len(kinds) == 0 {
		return "[]"
	}
	s := "["
	for i, k := range kinds {
		if i > 0 {
			s += ", "
		}
		s += k.String()
	}
	return s + "]"
}
