package handlers

// This file holds the byte-exact commerce payloads that the audit records
// establish. Do not "tidy" these constants: each one is quoted verbatim from
// an IDA-backed record and the exact bytes are the whole point.
//
//	ECONOMY_FRAMED_FAILURE_CALLBACK_20260916.md
//	ECONOMY_LEGACY_PURCHASE_FAILURE_CALLBACK_20260916.md
//	ECONOMY_COMPONENT_GATE_AND_STEAM_FAILURE_20260916.md
//	ECONOMY_FRAMED_STORE_URL_CALLBACK_20260916.md
//	ECONOMY_LEGACY_PRODUCT_LIST_CALLBACK_20260916.md

import (
	"crypto/rand"
	"encoding/binary"
	"encoding/hex"
	"errors"
	"fmt"
	"time"

	"trove/rpcserver/protocol"
)

// Outbound method names, as proven by the component-83 receive dispatcher at
// 0x906CF0.
const (
	MethodHandlePurchaseUpdate   = "HandlePurchaseUpdate"
	MethodHandlePaymentMethods   = "HandlePaymentMethods"
	MethodHandleStoreURL         = "HandleStoreURL"
	MethodHandleProductBook      = "HandleProductBookResponse"
	MethodOnAddListingSuccess    = "OnAddListingSuccess"
	MethodOnAddListingFailure    = "OnAddListingFailure"
	MethodOnCancelListingSuccess = "OnCancelListingSuccess"
	MethodOnCancelListingFailure = "OnCancelListingFailure"
	MethodOnPurchaseListSuccess  = "OnPurchaseListingSuccess"
	MethodOnPurchaseListFailure  = "OnPurchaseListingFailure"
	MethodOnClaimListingSuccess  = "OnClaimListingSuccess"
	MethodOnClaimListingFailure  = "OnClaimListingFailure"
)

// PurchaseUpdatePayload is the signed property payload 20 02 1E. Wrapped as one
// native type-4 field it becomes the verified wire body 08 03 20 02 1E.
// Status 1 is the native purchase-failed branch at 0xC49380. No price,
// currency or failure-specific backend code is asserted.
const PurchaseUpdatePayload = "\x20\x02\x1e"

// PurchaseUpdateFailureWire is the complete wire form, kept for assertions.
const PurchaseUpdateFailureWire = "\x08\x03\x20\x02\x1e"

// PaymentMethodsPayload is the empty MTXPaymentMethods object. Wrapped as one
// native type-4 field it becomes 08 01 1E, a valid zero-method response.
const PaymentMethodsPayload = "\x1e"

// PaymentMethodsEmptyWire is the complete wire form, kept for assertions.
const PaymentMethodsEmptyWire = "\x08\x01\x1e"

// EmptyPropertyObject is the terminated empty property object on its own.
const EmptyPropertyObject = "\x1e"

// OnErrorBody is the verified generic failure body: 00 02.
//
// LEGACY_ONERROR_WIRE_CONFORMANCE_20260916.md states the body is
// "protocol.UInt(1), encoded as bytes 00 02". Byte 00 is native type 0 and 02
// is the ZigZag encoding of 1, so the wire form is a signed numeric field, not
// a plain uint32. The native receiver accepts one tagged numeric parameter and
// reads no text field, so no diagnostic string may be appended.
var OnErrorBody = protocol.Numeric(1).Encode(nil)

// CorrelationToken is an opaque eight-byte value echoed for request/response
// correlation. The audit records are explicit that it is not a durable id.
type CorrelationToken [8]byte

// NewCorrelationToken mints a token. It is server-generated for routes whose
// request carries no token; CancelListingInternal echoes the client's.
func NewCorrelationToken() CorrelationToken {
	var t CorrelationToken
	if _, err := rand.Read(t[:]); err != nil {
		// Deterministic fallback keeps the server usable without a CSPRNG.
		binary.LittleEndian.PutUint64(t[:], uint64(time.Now().UnixNano()))
	}
	return t
}

// Field returns the token as a native opaque8 field.
func (t CorrelationToken) Field() protocol.Field { return protocol.Opaque8(t) }

// Opaque8Field builds a type-3 field from raw bytes, clamping to eight.
func Opaque8Field(b []byte) protocol.Field {
	var v [8]byte
	copy(v[:], b)
	return protocol.Opaque8(v)
}

// ProductBook returns the payload for HandleProductBookResponse.
//
// The response is one RPC string field containing the raw typed product-book
// bytes, not JSON and not a purchase acknowledgement. An unsupported category
// returns the empty book. A locally configured starter catalogue may be
// supplied as hex in server_config.product_book; it is validated before use so
// a malformed configuration cannot emit an invented payload.
func ProductBook(store_ interface {
	Config(string) (string, bool)
}, category string) ([]byte, error) {
	if category != "" && category != "starter" && category != "classes" {
		return []byte(EmptyPropertyObject), nil
	}
	cfg, ok := store_.Config("product_book")
	if !ok || cfg == "" {
		return []byte(EmptyPropertyObject), nil
	}
	raw, err := hex.DecodeString(cfg)
	if err != nil {
		return nil, fmt.Errorf("product_book config is not hex: %w", err)
	}
	if len(raw) == 0 || len(raw) > 64*1024 {
		return nil, errors.New("product_book config length out of range")
	}
	return raw, nil
}
