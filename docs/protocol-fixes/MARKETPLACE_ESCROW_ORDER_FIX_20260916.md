# Marketplace escrow/order protocol fix 鈥?2026-09-16

## Scope

Completed the authoritative legacy marketplace mutation paths:

- `SellItem` / `OnSell`
- `OnBuy`
- `OnClaim`
- `OnClaimAll`
- `CancelListingInternal`

The handler no longer returns the former fail-closed rejection for these
verified legacy schemas. Invalid business requests now receive the native
typed marketplace failure callback and do not cause an additional generic
`OnError`.

## Client evidence

The 1.0.1110 marketplace dispatcher at `0xC6B560` confirms these callback
layouts:

```text
OnAddListingSuccess       [opaque8, string, string]
OnAddListingFailure       [opaque8, numeric, string]
OnCancelListingSuccess    [opaque8, string]
OnCancelListingFailure    [opaque8, numeric, string]
OnPurchaseListingSuccess  [opaque8, string, string, numeric, string, numeric]
OnPurchaseListingFailure  [opaque8, numeric, string]
OnClaimListingSuccess     [opaque8, string, numeric]
OnClaimListingFailure     [opaque8, numeric, string]
```

The verified request schemas remain:

```text
SellItem / OnSell          [numeric, numeric, numeric]
OnBuy                      [numeric]
OnClaim                    [string]
CancelListingInternal      [opaque8, numeric]
```

`CancelListingInternal` carries a fixed eight-byte correlation token followed by the client-local listing index; the token is echoed for correlation and is not a durable listing identity.

## Durable state

Added `marketplace_listings` and `marketplace_orders` to the database schema.
Listing state is:

```text
creating -> active -> sold -> claimed
active -> cancelled
```

Listings escrow the complete server-owned item snapshot (item id, quantity,
source slot, rarity, level, appearance, stats, and bound flag). A listing can
only contain an owned, unlocked, unbound item. The source inventory stack is
removed through `RunPlayerMutation` and is restored on any failed commit.

The verified legacy marketplace request has no currency field, so this server
uses the authoritative `credits` balance for newly-created listings. The
seller-provided price is accepted only after native-range validation. Purchase
reserves the active row, creates an order, debits credits, grants the escrowed
item, and records the completed purchase in `PurchaseHistory`. Failed buyer
mutations atomically reopen the listing and reverse the order.

Claiming conditionally changes `sold` to `claimed` before crediting the seller;
failed seller-credit persistence restores the row to `sold`. `OnClaimAll`
processes every currently claimable row independently and emits one typed
success/failure callback per row.

## Implementation files

- `database/accounts.go`
- `database/marketplace.go`
- `server/marketplace.go`
- `handlers/economy.go`
- `handlers/extended.go`

## Verification

```text
gofmt -w database/accounts.go database/marketplace.go server/marketplace.go handlers/economy.go handlers/extended.go
go vet ./server ./handlers
go build ./...
```

All three commands completed successfully. No test source file was added or
retained.

## Not included in this record

Store product catalog/payment-provider/Steam completion remains evidence-gated
as previously recorded. `AddListingInternal`, `PurchaseListingInternal`, and
`ClaimListingInternal` are client-side helper entry points; this server only
implements the verified legacy request routes listed above. Framed world/PVP
state-machine routes remain owned by their existing framed lifecycle.



