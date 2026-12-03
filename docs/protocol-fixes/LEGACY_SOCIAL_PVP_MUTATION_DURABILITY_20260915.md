# Legacy social PVP mutation durability (2026-09-15)

## Scope

This pass covers:

- `InvitePlayerToPVPTeam`
- `RespondToPVPInvite`

## Change

- Wrapped PVP invitation creation in `GameServer.RunPlayerMutation`.
- Wrapped pending-invitation consumption in `GameServer.RunPlayerMutation`.
- Added `PendingPVPInvites` to the rollback snapshot. It remains
  session-scoped and is not serialized, but a failed durable commit now
  restores the exact pre-mutation invitation set.
- The notification is sent only after the corresponding durable player
  snapshot has committed.
- Existing validation remains unchanged: both players must be distinct,
  online, in-world, and in the same world; responses require a pending
  invitation.

## Behavior boundary

The handler persists only the invitation state. PVP team membership and
session creation remain owned by the framed backend. No guessed team mutation
or success acknowledgement was added.

## Verification

No test file was added or retained.
