# `CancelFishing` zero-field evidence gate (2026-09-17)

## Verified schema

The client constructor at `0x7C3880` emits `CancelFishing` with field count `0` and body length `0`. The remaining observed logic is client-local fishing animation and state handling.

## Server behavior

`handlers/misc.go` strictly requires zero fields and consumes the request as a one-way no-op. The server has no authoritative fishing session to cancel, so it does not mutate inventory, rewards, fuel, or world state and does not send a guessed acknowledgement.

## Verification

This behavior is already implemented. No test source file was created or retained.
