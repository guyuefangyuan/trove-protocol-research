# Legacy Steam completion schema fix (2026-09-16)

## Scope

This pass aligns the legacy native RPC validators for:

- RequestSteamPurchaseFinalize
- RequestSteamPurchaseCancel

## Native evidence

Both native senders use serializer 0xC49D40 before dispatching the request
name. The serializer writes, in order:

~~~text
type-3 fixed eight bytes
type-3 fixed eight bytes
type-1 plain uint32
~~~

The two type-3 values are written by 0xACE000 and the final value by
0x801F10. The same native body schema applies to the legacy RPC parser;
these fields are not two strings.

## Change

- Changed both legacy validators from [opaque8, string, string] to
  [opaque8, opaque8, plain uint32].
- Removed logging that interpreted the second field as a request/order string.
- Kept the handlers fail-closed: no Steam order is created and no fabricated
  completion, cancellation, entitlement, price, or success response is sent.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

