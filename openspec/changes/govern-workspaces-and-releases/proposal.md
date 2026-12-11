# Proposal

## Why

An account can work in several workspaces, but a sign-in alone cannot identify
which organisation, matter, or person owns the current request. People who
want to reuse a lesson across a protected boundary need a way to share the
lesson while keeping the source protected.

## What Changes

- Give one account access to every workspace that it can use. An embedded
  product that proves a clean work context reaches them through one
  connection. A direct connector reaches the workspace that the member chose
  when connecting. Resolve and verify the workspace on every request.
- Let personal vault owners keep ordinary recall open within their vault and
  add restrictions where they choose. Let organisations require closed
  defaults and scoped authority within their workspaces.
- Let a workspace share approved material once and hold private memory for
  each member. Apply the same restrictions before returning content, derived
  results, and effects from any entry point.
- Let administrators who control a boundary disable transfers in either
  direction or admit an approved version of a derived lesson for a named
  destination and audience.
- Keep shared-policy evaluation deterministic. Drafting a lesson uses the
  active agent under existing access and provider rules.

## Capabilities

### New Capabilities

- `governed-workspaces`: Resolve workspace authority, reuse authorised shared
  material, and publish an approved item across boundaries that permit it.

### Modified Capabilities

- `hosted-gateway-contract`: Route each request to the one workspace that
  the grant names, or that a trusted context supplier selects within the
  member's memberships. Scope
  idempotency to the member and the work context. Deliver membership
  revisions to the cell through a signed private command.

## Impact

Reuse the principal, scope, classification, egress, and write-receipt
contracts. Build on canonical store visibility and the connector ceiling
where active. This design adds no model call. Existing vaults keep their
current settings and storage placement. An operator can test the new
contract in newly configured workspaces before any data migration.

The companion control plane owns accounts, memberships and the public
gateway. It needs its own specification change to replace its one-tenant
rules for identities, grants and cells, and to own the gateway behaviour
that this change names. The cell accepts the new claims only when an
operator configures it to, so the gateway can switch each cell after that
cell runs a compatible release.
