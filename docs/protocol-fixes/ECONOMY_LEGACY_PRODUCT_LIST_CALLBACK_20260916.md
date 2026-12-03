# Legacy product-list callback (2026-09-16)

## Scope

This pass completes the native/legacy RequestProductList response path.

## Native evidence

- The component-83 sender RequestProductList serializes one string.
- The component-83 receiver HandleProductBookResponse calls the typed-byte
  decoder 0xACE0D0 with a single type-4 payload, then passes the decoded book
  to the product-book handler.
- The existing verified starter catalog builder produces the same product-book
  bytes already used by the framed component-83 response.

Therefore the legacy response is one RPC string field containing the raw
typed product-book bytes. It is not a JSON response, a price field, or a
purchase acknowledgement.

## Change

- Added the exported server-side StarterProductBook bridge so both transports
  share one catalog payload.
- Changed legacy RequestProductList to send HandleProductBookResponse with one
  type-4 byte payload.
- Unsupported categories return an empty book; only the verified local starter
  class catalog is exposed.
- No price, currency debit, entitlement grant, order, or purchase result is
  created by this request.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w server/class_catalog.go handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

