# Marketplace cancel correlation/local-index fix (2026-09-16)

## Scope

This pass corrects the legacy `CancelListingInternal` request path. It does
not infer a durable marketplace listing id from the request's opaque token.

## IDA evidence

The installed 1.0.1110 client shows:

```text
CancelListingInternal [opaque8, numeric]
```

- `0xC6BEC0` increments the client's internal request sequence and creates the
  first `opaque8` value for response correlation.
- `0xC448C0` converts the second argument to a signed numeric value.
- `0x978960` validates that numeric value as a non-negative, in-range index of
  the client's local listing array and checks the local listing object/status.
- `0x9C7E00` serializes the opaque token first and the numeric local index
  second.

Therefore the first field is not a durable database listing id, and the second
field is not a durable listing id either.

## Change

- Added a session-scoped `MarketplaceLocalListings` map for an explicitly
  authoritative local-index-to-durable-id synchronization.
- Added server methods to bind, resolve, and consume that mapping. No mapping
  is guessed from a request token, numeric index, inventory slot, or database
  row order.
- `CancelListingInternal` now reads the numeric local index, resolves it only
  through the explicit mapping, and returns a typed `OnCancelListingFailure`
  when no authoritative mapping exists.
- Successful and failed cancel responses echo the original eight opaque bytes.
  `OnCancelListingSuccess` no longer returns `MarketplaceOpaque8(listingID)`.
- A successful cancellation removes the consumed session-local mapping.
- Reconnect/snapshot application clears the session-local mapping because it is
  client-session state, not durable account state.

This preserves fail-closed behavior until a verified listing synchronization
route supplies the local index mapping, while preventing cancellation of an
unrelated listing.

## Verification

No test source was created or retained.

```text
gofmt -w server/session.go server/persistence.go server/marketplace.go handlers/economy.go handlers/extended.go
go vet ./server ./handlers
go build ./...
```

All checks passed.
