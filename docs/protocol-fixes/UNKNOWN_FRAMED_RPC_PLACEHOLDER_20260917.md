# Unknown framed RPC placeholder boundary (2026-09-17)

## Scope

This records Module 5, the terminal handling boundary for structurally valid framed entity RPCs whose component, method, arguments, authority model, and reply contract are not supported by current client evidence.

## Change

- Added `processUnknownFramedRPC` as the explicit terminal placeholder reached only after all evidence-backed framed dispatchers and handlers decline the request.
- Unknown traffic is logged once per session component/method key with entity ID, component ID, method name, and argument length only. Raw unknown argument bytes are not interpreted or logged.
- The placeholder performs no argument decoding, gameplay mutation, inventory or currency change, entitlement grant, persistence, broadcast, or fabricated success/error response.
- Framed envelope validation and active-world entity ownership checks remain in `processFramedRPC` before the placeholder is reachable.
- No speculative protocol implementation was added. Future behavior requires authoritative client disassembly or captured original traffic proving the exact schema and semantics.

## Verification

No test source file was created or retained. Verification uses `gofmt`, `go vet`, and `go build`.
