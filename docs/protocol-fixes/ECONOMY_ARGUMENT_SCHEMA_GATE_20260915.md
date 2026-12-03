# Economy argument schema gate (2026-09-15)

## Scope

This record covers the economy and commerce RPC argument boundaries on both
the legacy native RPC path and the AES framed world path:

- `RequestBalanceUpdate`
- `RequestProductList`
- `RequestPurchase`
- `RequestSteamPurchase`
- `RequestSteamPurchaseFinalize`
- `RequestSteamPurchaseCancel`
- `RequestStoreURL`
- `RequestPaymentMethods`
- `RequestEntitlementRefresh`
- `SellItem`, `OnSell`, `OnBuy`
- `OnClaim`, `OnClaimAll`

## Evidence-derived schemas

The installed 1.0.1110 IDA/decompiler records establish these ordered
argument shapes:

```text
RequestProductList             [string]
RequestPurchase                [string, string, numeric]
RequestSteamPurchase           [string, string, opaque8, plain uint32]
RequestSteamPurchaseFinalize   [opaque8, opaque8, plain uint32]
RequestSteamPurchaseCancel     [opaque8, opaque8, plain uint32]
RequestStoreURL                [string]
RequestPaymentMethods         []
RequestEntitlementRefresh      [opaque8, string, string]
RequestBalanceUpdate           []
SellItem / OnSell              [numeric, numeric, numeric]
OnBuy                         [numeric]
OnClaim                       [string]
OnClaimAll                    []
```

For framed RPCs, type tags are ZigZag encoded: string is type 4, numeric is
type 0, opaque fixed data is type 3, and the Steam uint32 argument is type 1.
The opaque value is exactly eight raw bytes and is not interpreted as an
entity ID.

The initially recorded finalize/cancel rows above were corrected on
2026-09-16 after auditing native serializer `0xC49D40`; see
`ECONOMY_FRAMED_NATIVE_TAG_AND_STEAM_COMPLETION_SCHEMA_20260916.md`.

## Change

- Added strict legacy field-count and field-kind validation before every
  economy handler reaches its evidence-gated business rejection.
- Preserved raw eight-byte legacy type-3 values and added parsing for legacy
  type-1 plain uint32 fields.
- Added a framed-only economy decoder with exact ordered schemas, bounded
  UTF-8 strings, fixed-size opaque values, ZigZag numerics, and plain uint32
  range checks.
- Routed framed purchase, Steam, store URL, payment-method, entitlement, and
  product-list requests through the strict decoder.
- Kept `RequestBalanceUpdate` and all unconfigured commerce operations
  one-way/fail-closed. No client-supplied price, entitlement, balance,
  reward, or payment result is treated as authoritative.

## Verification

No test file was added or retained.

```text
gofmt -w protocol/message.go handlers/legacy_gate.go handlers/economy.go server/economy_rpc.go server/class_catalog.go server/service_rpc.go
go test ./server ./handlers -run '^$' -count=1 -timeout 120s
go vet ./server ./handlers
go build ./...
```

All focused compile/static checks passed.
