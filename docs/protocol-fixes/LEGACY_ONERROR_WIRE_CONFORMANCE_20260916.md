# Legacy OnError wire-conformance fix (2026-09-16)

## Scope

Correct the shared legacy OnError response used by fail-closed handlers,
including commerce and marketplace requests.

## Verified client evidence

- The native receiver dispatches the OnError name in sub_A4DA20 (VA 0xA4DA20).
- That receiver calls sub_7BCAA0 (VA 0x7BCAA0), which accepts one tagged
  numeric parameter and then invokes the client callback.
- The matching direct client sender sub_A4DDE0 (VA 0xA4DDE0) uses
  sub_904900 to write a fixed field tag 0 followed by one zig-zag numeric
  code. sub_904900 calls sub_9BD3D0(0) and sub_9BD3D0(code) in that order.
- The verified generic failure body is therefore protocol.UInt(1), encoded as
  bytes 00 02. The native receiver does not read a text field.

## Change

server/server.go now emits only the verified numeric OnError code. It no
longer appends a diagnostic string that the client does not consume.

The RPC name and detailed failure reason continue to be recorded by the
server-side dispatcher log rather than being represented as unverified client
protocol fields.

## Guarantees

- Legacy fail-closed commerce, marketplace, upgrade, and inventory handlers
  use the exact generic failure structure.
- The change does not debit currency, alter inventory, create an order, grant
  entitlement, or manufacture a successful response.
- No test files were created or retained.

## Validation

    gofmt -w server/server.go
    go vet ./server ./handlers
    go build ./...

