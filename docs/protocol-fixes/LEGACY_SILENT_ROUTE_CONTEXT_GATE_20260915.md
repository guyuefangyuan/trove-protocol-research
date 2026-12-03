# Legacy silent-route context gate (2026-09-15)

## Scope

Closed the remaining legacy handlers that could silently accept an invalid
or client-originated notification without checking the dispatch context.
No test file was added or retained.

## Changes

- `OnInvited` now requires a matching legacy RPC context and complete message
  context, then rejects the client-originated request because `OnInvited` is
  a server-to-client notification.
- The legacy `ReceiveItemRPCFromClient` handler now validates its RPC and
  message context, then fails closed.  Component-202 on the AES framed
  transport remains the only authoritative item-RPC path.
- `CancelInteractionRPC` now requires the verified zero-field legacy shape
  and a complete non-zero session/message context.  After validation it
  retains the native one-way, no-response cancellation semantics.

## Evidence boundary

IDA shows `OnInvited` being constructed as a server notification and consumed
by the client notification dispatcher.  The client item dispatcher routes
`ReceiveItemRPCFromClient` through component 202, while the framed server
already owns that implementation.  The client cancellation constructors emit
an empty-argument `CancelInteractionRPC` notification.

No client-supplied invitation, item operation, interaction target, success
acknowledgement, or durable state transition was inferred from these
notifications.

## Verification

Final verification is limited to:

```text
gofmt
go vet ./server ./handlers
go build ./...
```
