# Store URL callback fix (2026-09-16)

## Scope

This pass completes the framed component-83 `RequestStoreURL` response path.

## Native evidence

- `RequestStoreURL` constructor `0xC490F0` serializes exactly one string using `sub_ACE1A0`.
- Component-83 receive dispatcher `0x906CF0` routes `HandleStoreURL` to
  `0x6661F0`.
- `0x6661F0` parses exactly one native string (`0xACE440`) and immediately
  invokes the client callback. It is not a typed-byte property object, so the
  response is the direct string argument `[4][length][bytes]`.
- The client callback at `0x49FFA0` is installed through the same one-string
  parser; there is no status, product, payment, or entitlement field in this
  response.

## Change

- Added SQL-backed `server_config.store_url` to the server configuration
  namespace. It is intentionally empty by default.
- `RequestStoreURL` now validates its native one-string request schema, then
  resolves an administrator-owned absolute HTTP(S) URL from
  `server_config.store_url`.
- If no valid URL is configured, the request remains evidence-gated and no
  fabricated URL or success callback is sent.
- If a valid URL is configured, the server sends component-83
  `HandleStoreURL` with the direct native string argument.
- The client-supplied request context is never used as the response URL.

No currency, order, entitlement, item, or payment-provider state is changed.

## Validation

No test source was created or retained.

```text
gofmt -w server/persistence.go server/commerce_response.go server/service_rpc.go
go vet ./server ./handlers
go build ./...
```

All checks passed.

