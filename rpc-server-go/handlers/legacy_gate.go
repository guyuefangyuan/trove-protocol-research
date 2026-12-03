package handlers

import (
	"fmt"

	"trove/rpcserver/protocol"
)

// The helpers in this file are the executable form of the legacy gate records:
//
//	LEGACY_CANCEL_LISTING_ARGUMENT_SCHEMA_GATE_20260915.md
//	LEGACY_UPGRADE_ARGUMENT_SCHEMA_GATE_20260915.md
//	LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md
//	LEGACY_REMAINING_CONTEXT_GATE_20260915.md
//	LEGACY_SILENT_ROUTE_CONTEXT_GATE_20260915.md
//
// They exist so a handler can re-assert its boundary locally, which keeps the
// intent readable next to the business code even though the dispatcher already
// validated the same schema.

// RequireLegacyRPC verifies the handler received the expected RPC context and
// method name (requireLegacyRPC in LEGACY_REMAINING_CONTEXT_GATE_20260915.md).
func RequireLegacyRPC(ctx *Context, want string) error {
	if ctx == nil {
		return fmt.Errorf("legacy gate: nil context")
	}
	if ctx.Transport != "legacy" {
		return fmt.Errorf("legacy gate: %s arrived on %s transport", want, ctx.Transport)
	}
	if ctx.Method != want {
		return fmt.Errorf("legacy gate: handler for %s received %s", want, ctx.Method)
	}
	if ctx.RPC == nil || ctx.RPC.Name != want {
		return fmt.Errorf("legacy gate: %s has no matching registry entry", want)
	}
	return nil
}

// RequireLegacyNoFields enforces the verified zero-field body. A request that
// carries bytes is rejected before any business path is reached.
func RequireLegacyNoFields(ctx *Context) error {
	if len(ctx.Fields) != 0 {
		return fmt.Errorf("%w: %s must carry zero fields, got %d",
			protocol.ErrFieldCount, ctx.Method, len(ctx.Fields))
	}
	return nil
}

// RequireLegacySchema enforces one exact ordered kind list.
func RequireLegacySchema(ctx *Context, kinds ...protocol.Kind) error {
	return MatchSchema(kinds, ctx.Fields)
}

// RequireLegacySchemaAlternative enforces that the body matches one of a finite
// list of verified constructor shapes. The audit record added this specifically
// for Upgrade and UpgradeItem, whose client call sites serialise differently.
func RequireLegacySchemaAlternative(ctx *Context, alts ...[]protocol.Kind) error {
	var first error
	for _, kinds := range alts {
		if err := MatchSchema(kinds, ctx.Fields); err == nil {
			return nil
		} else if first == nil {
			first = err
		}
	}
	return fmt.Errorf("%w: %s matched none of %d verified shapes (%v)",
		protocol.ErrFieldKind, ctx.Method, len(alts), first)
}

// ParseLegacyStringField reads exactly one non-empty native string, as required
// by parseAppearancePath and RequestSwitchCategory.
func ParseLegacyStringField(ctx *Context, purpose string) (string, error) {
	if len(ctx.Fields) != 1 || ctx.Fields[0].Kind != protocol.KindString {
		return "", fmt.Errorf("%w: %s requires exactly one string", protocol.ErrFieldKind, purpose)
	}
	if ctx.Fields[0].Str == "" {
		return "", fmt.Errorf("%w: %s requires a non-empty string", protocol.ErrBadLength, purpose)
	}
	return ctx.Fields[0].Str, nil
}

// Transfer is the verified five-field single-item transfer request.
//
// The audit record (LEGACY_INVENTORY_TRANSFER_METHOD_GATE_20260915.md) proves
// the five-field count, the integer checks, the target-entity check, the
// player-inventory container check, the slot bounds and the non-negative
// quantity check. It does not name the fields, so the mapping below is the
// natural one for a single transfer and every field is validated before use.
type Transfer struct {
	FromContainer int32
	FromSlot      int32
	ToContainer   int32
	ToSlot        int32
	Quantity      int32
}

// ParseLegacyInventoryTransfer parses the five-field transfer body and binds it
// to the method name, so a correctly shaped TakeFrom body cannot be accepted by
// the GiveTo path or vice versa.
func ParseLegacyInventoryTransfer(ctx *Context, want string) (Transfer, error) {
	if err := RequireLegacyRPC(ctx, want); err != nil {
		return Transfer{}, err
	}
	if len(ctx.Fields) != 5 {
		return Transfer{}, fmt.Errorf("%w: %s expects 5 fields, got %d",
			protocol.ErrFieldCount, want, len(ctx.Fields))
	}
	vals := make([]int64, 5)
	for i, f := range ctx.Fields {
		if f.Kind != protocol.KindNumeric {
			return Transfer{}, fmt.Errorf("%w: %s field %d is %s, want numeric",
				protocol.ErrFieldKind, want, i, f.Kind)
		}
		if f.Num < 0 {
			return Transfer{}, fmt.Errorf("%w: %s field %d is negative (%d)",
				protocol.ErrBadLength, want, i, f.Num)
		}
		if f.Num > 0x7fffffff {
			return Transfer{}, fmt.Errorf("%w: %s field %d out of int32 range",
				protocol.ErrBadLength, want, i)
		}
		vals[i] = f.Num
	}
	t := Transfer{
		FromContainer: int32(vals[0]),
		FromSlot:      int32(vals[1]),
		ToContainer:   int32(vals[2]),
		ToSlot:        int32(vals[3]),
		Quantity:      int32(vals[4]),
	}
	if t.Quantity <= 0 {
		return Transfer{}, fmt.Errorf("%w: %s quantity must be positive", protocol.ErrBadLength, want)
	}
	// Slot bounds follow the client's inventory container width.
	const maxSlot = 512
	if t.FromSlot >= maxSlot || t.ToSlot >= maxSlot {
		return Transfer{}, fmt.Errorf("%w: %s slot out of bounds", protocol.ErrBadLength, want)
	}
	return t, nil
}
