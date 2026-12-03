# Framed commerce failure and payment-method callbacks (2026-09-16)

## Scope

This pass completes the two framed commerce requests for which the installed
1.0.1110 client provides an unambiguous typed response contract:

- `RequestPurchase`
- `RequestPaymentMethods`

It does not fabricate a product price, currency debit, Steam result, order,
entitlement, payment method, payment URL, or successful transaction.

## Native evidence

- The commerce dispatcher at `0x906CF0` dispatches `HandlePurchaseUpdate`
  through typed-byte-object decoding into `MTXPurchaseUpdate`, and dispatches
  `HandlePaymentMethods` through the same typed-object path.
- `MTXPurchaseUpdate` property reflection at `0x960F10` includes field 2
  (`KPurchaseStatus`).  The native UI callback at `0xC49380` takes status 1
  through its purchase-failed path; an omitted/default failure-reason field
  maps to the client's existing unknown-error presentation.
- `MTXPaymentMethods` is constructed at `0x961300` and decoded by
  `0x481530`; its empty terminated property object is a valid zero-method
  response.

## Change

- Added `server/commerce_response.go`.
- A valid framed `RequestPurchase` now receives component-83
  `HandlePurchaseUpdate` with an `MTXPurchaseUpdate` whose field 2 is status
  1 (failure).  No durable/player state is mutated.
- A valid framed `RequestPaymentMethods` now receives component-83
  `HandlePaymentMethods` with an empty `MTXPaymentMethods` object.
- The signed property payloads are respectively `20 02 1E` and `1E`; after
  the existing typed-byte wrapper they are `08 03 20 02 1E` and `08 01 1E`.
- Invalid schemas remain ignored by the framed argument gate, and all other
  unconfigured commerce operations remain evidence-gated.

## Verification

No test source was created or retained.  The stale generated
`server.test.exe` artifact was removed.

```text
gofmt -w server/commerce_response.go server/service_rpc.go
go vet ./server ./handlers
go build ./...
```

All three checks passed.

