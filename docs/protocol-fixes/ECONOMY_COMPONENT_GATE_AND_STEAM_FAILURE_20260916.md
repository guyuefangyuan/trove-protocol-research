# Component-83 commerce gate and Steam checkout failure callback (2026-09-16)

## Scope

This pass covers the framed component-83 commerce request family:

- `RequestPurchase`
- `RequestSteamPurchase`
- `RequestSteamPurchaseFinalize`
- `RequestSteamPurchaseCancel`
- `RequestStoreURL`
- `RequestPaymentMethods`
- `RequestEntitlementRefresh`

## Native evidence

- The 1.0.1110 component identity function at `0x6FF590` returns `83`.
- The component vtable contains the request senders at `0xC48E30` through
  `0xC49180`, including `RequestSteamPurchase` at `0xC48EE0`.
- The same component's receive dispatcher at `0x906CF0` has the generic
  typed `HandlePurchaseUpdate` path.  Its status-1 failure behavior is
  established by the native UI callback at `0xC49380`.

## Change

- Bound every framed commerce request route to component 83.  A matching name
  on any other component no longer enters the commerce service handler.
- A valid `RequestSteamPurchase` now receives the same status-1
  `HandlePurchaseUpdate` failure callback used for an unavailable local
  checkout.
- No Steam order, authorization, price, balance change, entitlement, or item
  grant is created.  Finalize/cancel requests remain schema-validated and
  evidence-gated because this server never creates an order for them.

## Verification

No test source was created or retained.

```text
gofmt -w server/service_rpc.go
go vet ./server ./handlers
go build ./...
```

All checks passed.

