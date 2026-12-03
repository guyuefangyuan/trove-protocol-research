# Framed commerce native tags and Steam completion schema fix (2026-09-16)

## Scope

This pass corrects the framed component-83 commerce argument decoder used by
`RequestProductList`, purchase, Steam, store URL, payment, and entitlement
requests. It also corrects the exact request shape for:

- `RequestSteamPurchaseFinalize`
- `RequestSteamPurchaseCancel`

## Native evidence

The installed 1.0.1110 serializer helpers establish the decoded native type
identifiers, not merely their order in a Go switch:

~~~text
0  signed numeric   0x904900 -> 0x9BD3D0(0), then ZigZag value
1  plain uint32     0x801F10 -> 0x9BD3D0(1), then unsigned LEB128 value
3  eight raw bytes  0xACE000 -> 0x9BD3D0(3) -> 0x4D9910
4  UTF-8 string     0xACE1A0 -> 0x9BD3D0(4), length + raw bytes
~~~

`0x9BD3D0` ZigZag-encodes the type identifier before writing it. `0x4D9910`
always writes exactly eight bytes, so a type-3 commerce field is not a
length-prefixed arbitrary blob.

Both Steam completion request senders use serializer `0xC49D40`. Its wire
order is two `0xACE000` fields followed by one `0x801F10` field:

~~~text
RequestSteamPurchaseFinalize  [opaque8, opaque8, plain uint32]
RequestSteamPurchaseCancel    [opaque8, opaque8, plain uint32]
~~~

By contrast, entitlement refresh serializer `0xC49DD0` remains
`[opaque8, string, string]`.

## Change

- Replaced the accidental `iota` ordering in `server/economy_rpc.go` with
  explicit native decoded type identifiers.
- Corrected framed Steam finalize/cancel validation to the two-opaque-plus-
  uint32 native layout.
- Removed logging that mislabeled the nonexistent string fields as an
  account value.
- Kept finalize/cancel one-way and evidence-gated: this server creates no
  Steam order, so it sends no invented order result, cancellation result,
  price, debit, entitlement, or success callback.

This also makes the existing exact-schema handling for product list,
purchase, Steam checkout, store URL, and entitlement refresh reachable by
valid native framed traffic instead of rejecting it due to mismatched enum
values.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w server/economy_rpc.go server/service_rpc.go
go vet ./server ./handlers
go build ./...
~~~

