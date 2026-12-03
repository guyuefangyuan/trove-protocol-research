# Legacy entitlement refresh one-way handling (2026-09-16)

## Scope

This pass completes the validated legacy transport handling for
RequestEntitlementRefresh.

## Native evidence

- The native sender uses serializer 0xC49DD0 with the exact body shape
  [opaque8, string, string].
- The component-83 receive dispatcher 0x906CF0 has no dedicated
  HandleEntitlementRefresh response name. It exposes product-book,
  purchase-update, payment-method, deals-expiration, store-URL, and scheduled
  event handlers only.
- No reliable evidence identifies a separate success/failure response for this
  request.

## Change

- Legacy RequestEntitlementRefresh still enforces the exact native argument
  schema.
- A valid request is now treated as one-way transport and does not trigger the
  generic OnError path merely because the local entitlement backend is absent.
- No entitlement, item, price, order, or success response is fabricated.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

