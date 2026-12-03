# Legacy store-URL callback (2026-09-16)

## Scope

This pass completes the native/legacy RequestStoreURL response path.

## Native evidence

- RequestStoreURL serializes one type-4 string.
- HandleStoreURL is decoded by the native one-string parser 0x6661F0 and
  invokes the client callback; it is not an MTX property object.

## Change

- Legacy RequestStoreURL now reads an administrator-owned absolute HTTP(S)
  URL from server_config.store_url and sends HandleStoreURL as one direct
  type-4 string field.
- The client-supplied request context is never used as the returned URL.
- If no valid URL is configured, the request remains one-way with no invented
  callback or generic error payload.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w server/service_rpc.go handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

