# Legacy CancelListingInternal argument schema gate (2026-09-15)

## Scope

This pass covers the legacy `CancelListingInternal` RPC.

## IDA evidence

The 1.0.1110 client constructor at `0xC6BEC0` builds the body through
`sub_9C7E00`:

```text
v20[0] = &a2
v20[1] = &v21
sub_9C7E00(v20)
```

`sub_9C7E00` serializes exactly two fields in this order:

1. `sub_ACE000((int)this, *a2[1], a2[1][1])`
2. `sub_904900((int)this, **a2)`

The serializer definitions prove the native field kinds:

- `sub_ACE000` writes type tag `3` and copies exactly 8 bytes through
  `sub_4D9910(..., 8u)`, so field 0 is an opaque 8-byte value.
- `sub_904900` writes type tag `0` and encodes the numeric value through
  `sub_9BD3D0`, so field 1 is a numeric value.

The verified request schema is therefore:

```text
[opaque8, numeric]
```

## Change

- Added `requireLegacySchema` to `handleCancelListing`.
- The handler now rejects malformed or differently typed requests before any
  business processing.
- The handler remains fail-closed after schema validation because marketplace
  listing ownership, cancellation authorization, durable state, and the
  success/failure response schema are still not verified.
- No listing is cancelled and no synthetic success response is emitted.

## Verification

No test file was added or retained. Final repository verification is performed
after the remaining audit pass.
