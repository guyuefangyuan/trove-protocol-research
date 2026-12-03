# Framed `RequestPVPSession` zero-field gate (2026-09-16)

## Change

The framed service dispatcher now rejects any non-empty `RequestPVPSession`
argument payload instead of decoding arbitrary gameplay arguments:

```text
RequestPVPSession -> []
```

Transport recognition and the existing evidence-gated no-op remain intact.
The server does not create a PVP session or emit a fabricated success ACK.

## Evidence

IDA function `0xBAB9E0` initializes an empty request body and dispatches the
method without serializing request fields. The legacy handler already used
the same zero-field gate; the framed path is now consistent with it.

## Verification

No test file was added. The final verification uses `gofmt`, `go vet`, and
`go build` only.

