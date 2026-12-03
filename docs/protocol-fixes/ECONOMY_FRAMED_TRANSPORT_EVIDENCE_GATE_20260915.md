# Framed economy transport evidence gate (2026-09-15)

## Scope

This pass covers the framed service routes:

- `RequestPurchase`
- `RequestSteamPurchase`
- `RequestSteamPurchaseFinalize`
- `RequestSteamPurchaseCancel`
- `RequestStoreURL`
- `RequestPaymentMethods`
- `RequestEntitlementRefresh`
- `RequestBalanceUpdate`
- `UpdateFeaturedProduct`

## Change

- Preserved the exact framed argument decoders and their bounds checks.
- Changed commerce logs from “accepted for backend processing” to explicit
  transport-recognition/evidence-gate wording.
- Recorded that these routes do not commit a purchase, payment, entitlement,
  balance, or product mutation and do not emit a success ACK.
- Kept the framed stream alive for valid transport requests while leaving the
  unconfigured backend operation fail-closed.
- Kept `RequestProductList` on its separate class-catalog response path.

## Verification

No test file was added or retained.

