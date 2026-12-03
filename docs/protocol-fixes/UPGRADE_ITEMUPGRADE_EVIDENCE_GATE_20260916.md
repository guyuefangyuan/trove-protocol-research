# `itemupgrade` evidence gate (2026-09-16)

`itemupgrade` remains registered and fail-closed. IDA confirms the client
string at `0xFBD224` and a data reference, but the available evidence does
not provide a complete request serializer, cost/resource rule, durable item
mutation, or success/failure callback.

The handler therefore validates only the dispatch name and rejects without
reading guessed fields, changing inventory or stats, charging currency, or
sending an upgrade acknowledgement.
