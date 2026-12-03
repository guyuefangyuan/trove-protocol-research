# Legacy purchase failure callbacks (2026-09-16)

## Scope

This pass completes the native/legacy failure response for:

- RequestPurchase
- RequestSteamPurchase

## Native evidence

The component-83 receiver dispatches HandlePurchaseUpdate through the typed
MTXPurchaseUpdate decoder. Its native status callback treats status 1 as the
purchase-failed branch. The existing property payload sets field 2 to status
1 and terminates the typed object without asserting a price, currency, or
failure-specific backend code.

The native request serializers remain strictly validated:

~~~text
RequestPurchase       [string, string, numeric]
RequestSteamPurchase  [string, string, opaque8, plain uint32]
~~~

## Change

- Legacy RequestPurchase now sends HandlePurchaseUpdate with the same verified
  status-1 MTXPurchaseUpdate used by the framed path.
- Legacy RequestSteamPurchase uses the same typed failure callback.
- Both paths remain non-mutating: no order, balance debit, entitlement grant,
  item grant, price, or Steam transaction is created.
- Malformed schemas still fail the exact legacy argument gate.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w server/commerce_response.go handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

