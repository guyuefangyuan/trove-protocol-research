# Legacy payment-method callback (2026-09-16)

## Scope

This pass completes the native/legacy RequestPaymentMethods response path.

## Native evidence

The component-83 receiver dispatches HandlePaymentMethods through the native
typed MTXPaymentMethods decoder. The empty terminated property object is a
valid zero-method response and does not require a payment URL, provider ID,
currency, or card record.

## Change

- Legacy RequestPaymentMethods now sends HandlePaymentMethods with one type-4
  field containing the empty verified MTXPaymentMethods object.
- The response is non-mutating and does not invent a payment provider.
- Invalid legacy requests still fail the exact no-argument gate.

## Verification

No test source or test artifact was created or retained.

~~~text
gofmt -w handlers/economy.go
go vet ./server ./handlers
go build ./...
~~~

