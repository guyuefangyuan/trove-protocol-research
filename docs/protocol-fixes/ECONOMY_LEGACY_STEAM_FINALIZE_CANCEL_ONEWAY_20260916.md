# Legacy Steam finalize/cancel one-way handling (2026-09-16)

## Scope

This pass completes the validated legacy transport behavior for:

- `RequestSteamPurchaseFinalize`
- `RequestSteamPurchaseCancel`

## Evidence

- Both request serializers use the exact native body layout
  `[opaque8, opaque8, plain uint32]`.
- The component-83 receive dispatcher exposes the generic purchase update,
  payment-method, product-book, store-URL, deals-expiration, and scheduled
  event callbacks. It does not expose a dedicated finalize or cancel result
  callback.
- The local server creates no Steam order and therefore has no authoritative
  order state to complete or cancel.

## Change

- Legacy handlers still enforce the exact native argument schema.
- A valid finalize/cancel request is now consumed as a one-way transport
  request, matching the already-established framed path.
- Invalid schemas still fail through the existing exact argument gate.
- No order, balance, entitlement, item, price, or success response is
  fabricated.

## Verification

No test source or test artifact was created or retained.

```text
gofmt -w handlers/economy.go
go vet ./server ./handlers
go build ./...
```

