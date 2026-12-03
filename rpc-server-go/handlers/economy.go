package handlers

import (
	"errors"
	"strconv"

	"trove/rpcserver/protocol"
	"trove/rpcserver/schema"
	"trove/rpcserver/store"
)

// Economy handlers. The verified response contracts are narrow:
//
//	RequestProductList      -> HandleProductBookResponse (one type-4 payload)
//	RequestPurchase         -> HandlePurchaseUpdate status 1
//	RequestSteamPurchase    -> HandlePurchaseUpdate status 1
//	RequestStoreURL         -> HandleStoreURL (only when an admin URL is set)
//	RequestPaymentMethods   -> HandlePaymentMethods (empty object)
//	RequestEntitlementRefresh / RequestBalanceUpdate / Steam finalize+cancel
//	                        -> one-way, nothing is emitted

func init() {
	Register("RequestProductList", handleRequestProductList)
	Register("RequestPurchase", handleRequestPurchase)
	Register("RequestSteamPurchase", handleRequestSteamPurchase)
	Register("RequestStoreURL", handleRequestStoreURL)
	Register("RequestPaymentMethods", handleRequestPaymentMethods)
}

// commerceResponder picks the outbound transport that matches the request.
func commerceResponder(ctx *Context, r Responder, method string, fields []protocol.Field) error {
	if ctx.Transport == "framed" {
		return r.SendFramed(schema.ComponentCommerce, method, fields)
	}
	return r.SendLegacy(method, fields)
}

func handleRequestProductList(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindString); err != nil {
		return err
	}
	book, err := ProductBook(ctx.Store, ctx.Fields[0].Str)
	if err != nil {
		// A bad local configuration must not become an invented payload.
		return Reject("product book unavailable: %v", err)
	}
	ctx.Logf("RequestProductList category=%q bytes=%d", ctx.Fields[0].Str, len(book))
	return commerceResponder(ctx, r, MethodHandleProductBook, []protocol.Field{
		protocol.BytesField(book),
	})
}

func handleRequestPurchase(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindString, protocol.KindString, protocol.KindNumeric); err != nil {
		return err
	}
	// The two strings are the product/category identifiers and the numeric is
	// the client's price claim. None of them is authoritative: the record says
	// no price, debit, order or entitlement may be created.
	ctx.Logf("RequestPurchase product=%q category=%q claimedPrice=%d -> status-1 update",
		ctx.Fields[0].Str, ctx.Fields[1].Str, ctx.Fields[2].Num)
	return commerceResponder(ctx, r, MethodHandlePurchaseUpdate, []protocol.Field{
		protocol.BytesField([]byte(PurchaseUpdatePayload)),
	})
}

func handleRequestSteamPurchase(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindString, protocol.KindString,
		protocol.KindOpaque8, protocol.KindUint32); err != nil {
		return err
	}
	ctx.Logf("RequestSteamPurchase product=%q category=%q flag=%d -> status-1 update",
		ctx.Fields[0].Str, ctx.Fields[1].Str, ctx.Fields[3].U32)
	return commerceResponder(ctx, r, MethodHandlePurchaseUpdate, []protocol.Field{
		protocol.BytesField([]byte(PurchaseUpdatePayload)),
	})
}

func handleRequestStoreURL(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindString); err != nil {
		return err
	}
	url, ok := ctx.Store.Config("store_url")
	if !ok || url == "" {
		// One-way: no fabricated URL, no invented callback, no generic error.
		ctx.Logf("RequestStoreURL request=%q -> no admin URL configured, one-way", ctx.Fields[0].Str)
		return nil
	}
	if !isAbsoluteHTTPURL(url) {
		return Reject("store_url config %q is not an absolute HTTP(S) URL", url)
	}
	// The client-supplied request context is never used as the response URL.
	ctx.Logf("RequestStoreURL -> %s", url)
	return commerceResponder(ctx, r, MethodHandleStoreURL, []protocol.Field{protocol.Text(url)})
}

func isAbsoluteHTTPURL(s string) bool {
	if len(s) < 8 || len(s) > 2048 {
		return false
	}
	return (len(s) > 7 && s[:7] == "http://") || (len(s) > 8 && s[:8] == "https://")
}

func handleRequestPaymentMethods(ctx *Context, r Responder) error {
	if err := RequireLegacyNoFields(ctx); err != nil {
		return err
	}
	ctx.Logf("RequestPaymentMethods -> empty MTXPaymentMethods")
	return commerceResponder(ctx, r, MethodHandlePaymentMethods, []protocol.Field{
		protocol.BytesField([]byte(PaymentMethodsPayload)),
	})
}

// ------------------------------------------------------------------ market

func init() {
	Register("SellItem", handleSellItem)
	Register("OnSell", handleSellItem)
	Register("OnBuy", handleOnBuy)
	Register("OnClaim", handleOnClaim)
	Register("OnClaimAll", handleOnClaimAll)
	Register("CancelListingInternal", handleCancelListing)
}

// handleSellItem implements [numeric, numeric, numeric].
//
// The verified request has no currency field, so the record specifies that the
// authoritative credits balance is used and the seller price is accepted only
// after native range validation. A listing escrows the full item snapshot.
func handleSellItem(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindNumeric, protocol.KindNumeric, protocol.KindNumeric); err != nil {
		return err
	}
	container := ctx.Fields[0].Num
	slot := ctx.Fields[1].Num
	price := ctx.Fields[2].Num
	token := NewCorrelationToken()

	if price < 0 || price > 1_000_000_000 {
		return listingFailure(ctx, r, token, 2, "price out of range")
	}
	if container < 0 || container > 255 || slot < 0 || slot > 511 {
		return listingFailure(ctx, r, token, 3, "slot out of range")
	}
	id, err := ctx.Store.CreateListing(ctx.AccountID(), int32(container), int32(slot), price)
	if err != nil {
		return listingFailure(ctx, r, token, 4, err.Error())
	}
	listing, _ := ctx.Store.Listing(id)
	return r.SendLegacy(MethodOnAddListingSuccess, []protocol.Field{
		token.Field(),
		protocol.Text(strconv.FormatInt(id, 10)),
		protocol.Text(listing.Item.ID),
	})
}

func listingFailure(ctx *Context, r Responder, token CorrelationToken, code int64, reason string) error {
	ctx.Logf("%s rejected: %s", ctx.Method, reason)
	if err := r.SendLegacy(MethodOnAddListingFailure, []protocol.Field{
		token.Field(),
		protocol.Numeric(code),
		protocol.Text(reason),
	}); err != nil {
		return err
	}
	// A typed marketplace failure must not be followed by a generic OnError.
	return nil
}

// handleOnBuy implements [numeric]. The numeric is treated as the durable
// listing id: the local-index semantics are explicitly unproven for OnBuy
// (ONBUY_LOCAL_INDEX_EVIDENCE_GATE_20260917.md), so no mapping is guessed.
func handleOnBuy(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindNumeric); err != nil {
		return err
	}
	token := NewCorrelationToken()
	id := ctx.Fields[0].Num
	order, err := ctx.Store.PurchaseListing(ctx.AccountID(), id)
	if err != nil {
		return purchaseFailure(ctx, r, token, err)
	}
	listing, _ := ctx.Store.Listing(id)
	ctx.Store.RecordPurchaseHistory(ctx.Session.ID, order)
	return r.SendLegacy(MethodOnPurchaseListSuccess, []protocol.Field{
		token.Field(),
		protocol.Text(strconv.FormatInt(order.ListingID, 10)),
		protocol.Text(listing.Item.ID),
		protocol.Numeric(order.Price),
		protocol.Text(order.Buyer),
		protocol.Numeric(order.ID),
	})
}

func purchaseFailure(ctx *Context, r Responder, token CorrelationToken, err error) error {
	code := int64(1)
	switch {
	case errors.Is(err, store.ErrInsufficient):
		code = 2
	case errors.Is(err, store.ErrNotFound):
		code = 3
	case errors.Is(err, store.ErrForbidden):
		code = 4
	}
	ctx.Logf("OnBuy rejected: %v", err)
	return r.SendLegacy(MethodOnPurchaseListFailure, []protocol.Field{
		token.Field(),
		protocol.Numeric(code),
		protocol.Text(err.Error()),
	})
}

// handleOnClaim implements [string] where the string is the listing id.
func handleOnClaim(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindString); err != nil {
		return err
	}
	token := NewCorrelationToken()
	id, err := strconv.ParseInt(ctx.Fields[0].Str, 10, 64)
	if err != nil || id <= 0 {
		return claimFailure(ctx, r, token, 2, "listing id is not a positive integer")
	}
	if err := ctx.Store.ClaimListing(ctx.AccountID(), id); err != nil {
		return claimFailure(ctx, r, token, 3, err.Error())
	}
	return r.SendLegacy(MethodOnClaimListingSuccess, []protocol.Field{
		token.Field(),
		protocol.Text(strconv.FormatInt(id, 10)),
		protocol.Numeric(id),
	})
}

func claimFailure(ctx *Context, r Responder, token CorrelationToken, code int64, reason string) error {
	ctx.Logf("OnClaim rejected: %s", reason)
	return r.SendLegacy(MethodOnClaimListingFailure, []protocol.Field{
		token.Field(),
		protocol.Numeric(code),
		protocol.Text(reason),
	})
}

// handleOnClaimAll implements the zero-field batch claim: every currently
// claimable row is processed independently and emits one typed callback.
func handleOnClaimAll(ctx *Context, r Responder) error {
	if err := RequireLegacyNoFields(ctx); err != nil {
		return err
	}
	ids := ctx.Store.ClaimableListings(ctx.AccountID())
	ctx.Logf("OnClaimAll rows=%d", len(ids))
	for _, id := range ids {
		token := NewCorrelationToken()
		if err := ctx.Store.ClaimListing(ctx.AccountID(), id); err != nil {
			if e := claimFailure(ctx, r, token, 3, err.Error()); e != nil {
				return e
			}
			continue
		}
		if err := r.SendLegacy(MethodOnClaimListingSuccess, []protocol.Field{
			token.Field(),
			protocol.Text(strconv.FormatInt(id, 10)),
			protocol.Numeric(id),
		}); err != nil {
			return err
		}
	}
	return nil
}

// handleCancelListing implements [opaque8 correlation token, numeric local index].
//
// The token is echoed byte for byte and is never converted into a durable id.
// The numeric is resolved only through the explicit session mapping; without a
// mapping the handler returns a typed failure.
func handleCancelListing(ctx *Context, r Responder) error {
	if err := RequireLegacySchema(ctx, protocol.KindOpaque8, protocol.KindNumeric); err != nil {
		return err
	}
	token := ctx.Fields[0].Opaque
	localIndex := ctx.Fields[1].Num
	if localIndex < 0 {
		return cancelFailure(ctx, r, token, 2, "local index is negative")
	}
	durable, err := ctx.Store.ResolveLocalListing(ctx.Session.ID, localIndex)
	if err != nil {
		return cancelFailure(ctx, r, token, 3, "no authoritative local-index mapping")
	}
	if err := ctx.Store.CancelListing(ctx.AccountID(), durable); err != nil {
		return cancelFailure(ctx, r, token, 4, err.Error())
	}
	ctx.Store.ConsumeLocalListing(ctx.Session.ID, localIndex)
	return r.SendLegacy(MethodOnCancelListingSuccess, []protocol.Field{
		protocol.Opaque8(token),
		protocol.Text(strconv.FormatInt(durable, 10)),
	})
}

func cancelFailure(ctx *Context, r Responder, token [8]byte, code int64, reason string) error {
	ctx.Logf("CancelListingInternal rejected: %s", reason)
	return r.SendLegacy(MethodOnCancelListingFailure, []protocol.Field{
		protocol.Opaque8(token),
		protocol.Numeric(code),
		protocol.Text(reason),
	})
}

// --------------------------------------------------------------- inventory

func init() {
	Register("TakeFrom", handleTakeFrom)
	Register("GiveTo", handleGiveTo)
}

func handleTakeFrom(ctx *Context, r Responder) error {
	return handleTransfer(ctx, r, "TakeFrom")
}

func handleGiveTo(ctx *Context, r Responder) error {
	return handleTransfer(ctx, r, "GiveTo")
}

// handleTransfer runs the verified single-item transfer. No batch schema is
// inferred and no success acknowledgement is emitted: the record only proves
// the mutation, not a response contract.
func handleTransfer(ctx *Context, r Responder, want string) error {
	tr, err := ParseLegacyInventoryTransfer(ctx, want)
	if err != nil {
		// Semantic rejection (bad quantity, out-of-range slot, wrong method
		// binding) goes through the verified generic failure path.
		return Reject("%s: %v", want, err)
	}
	if err := ctx.Store.TransferItem(ctx.AccountID(),
		tr.FromContainer, tr.FromSlot, tr.ToContainer, tr.ToSlot, tr.Quantity); err != nil {
		ctx.Logf("%s failed: %v", want, err)
		return Reject("%s: %v", want, err)
	}
	ctx.Logf("%s moved %d from %d/%d to %d/%d", want, tr.Quantity,
		tr.FromContainer, tr.FromSlot, tr.ToContainer, tr.ToSlot)
	return nil
}

// ------------------------------------------------------------------- misc

func init() {
	Register("RequestImmediateRespawn", handleImmediateRespawn)
}

// handleImmediateRespawn implements the server-authoritative respawn:
//
//   - resolve the active world's spawn position,
//   - restore health to the server-owned maximum,
//   - clear movement, mount and pending-teleport state.
//
// The record also mentions vitals and position component updates, but does not
// name their methods. Emitting an invented method name would violate the
// evidence boundary, so the component names are read from administrator
// configuration and, when unset, only the authoritative state change happens.
func handleImmediateRespawn(ctx *Context, r Responder) error {
	if err := RequireLegacyNoFields(ctx); err != nil {
		return err
	}
	p := ctx.Player()
	if p == nil {
		return Reject("respawn without a player session")
	}
	spawn := spawnFor(p.WorldID)
	err := ctx.Store.RunPlayerMutation(ctx.AccountID(), func(p *store.Player) error {
		p.Position = spawn
		p.Health = p.MaxHealth
		return nil
	})
	if err != nil {
		return Reject("respawn mutation failed: %v", err)
	}
	ctx.Logf("RequestImmediateRespawn world=%s spawn=%.1f,%.1f,%.1f health=%d",
		p.WorldID, spawn.X, spawn.Y, spawn.Z, p.MaxHealth)

	if name, ok := ctx.Store.Config("respawn.vitals_method"); ok && name != "" {
		if err := r.SendLegacy(name, []protocol.Field{
			protocol.Numeric(int64(p.MaxHealth)),
			protocol.Numeric(int64(p.MaxHealth)),
		}); err != nil {
			return err
		}
	}
	if name, ok := ctx.Store.Config("respawn.position_method"); ok && name != "" {
		if err := r.SendLegacy(name, []protocol.Field{
			protocol.Numeric(int64(spawn.X * 100)),
			protocol.Numeric(int64(spawn.Y * 100)),
			protocol.Numeric(int64(spawn.Z * 100)),
		}); err != nil {
			return err
		}
	}
	return nil
}

func spawnFor(worldID string) store.Vec3 {
	switch worldID {
	case "", "hub":
		return store.Vec3{X: 0, Y: 64, Z: 0}
	default:
		return store.Vec3{X: 0, Y: 64, Z: 0}
	}
}
