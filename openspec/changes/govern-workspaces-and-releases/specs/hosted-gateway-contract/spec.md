## MODIFIED Requirements

### Requirement: Authenticated routing binds one principal to one tenant cell
The hosted gateway contract SHALL derive the destination tenant cell only from an authenticated control-plane principal, its memberships and the workspace that its grant names. Only a verified trusted context supplier MAY select, for each request, a workspace within the member's memberships. Any other caller MUST NOT select a tenant by any request field, and the destination cell MUST verify that the trusted routing context matches its configured cell identity before executing any operation.

#### Scenario: Authenticated principal has one active cell
- **WHEN** an authenticated principal with one active membership invokes an Exomem operation
- **THEN** the gateway forwards the operation only to that mapped private cell
- **AND** the cell verifies the trusted cell identity before executing the command

#### Scenario: Public request attempts a tenant override
- **WHEN** a caller that is not a verified trusted context supplier, or one that names a tenant outside the member's memberships, supplies a tenant or cell selector in a body, path, query parameter, cookie, or untrusted header
- **THEN** the selector does not influence routing
- **AND** the request is rejected before any cell operation executes, with the same error as for a workspace that does not exist

#### Scenario: Principal has several memberships and no selection
- **WHEN** a trusted context supplier acts for a member with more than one active membership and has no selection for its work context
- **THEN** the gateway forwards no content request
- **AND** it returns a bounded page of authorised workspaces for the principal to select from

#### Scenario: Principal mapping is absent or ambiguous
- **WHEN** an authenticated principal has no active membership, or its selection resolves to more than one active destination
- **THEN** routing fails closed with a stable machine-readable error
- **AND** the gateway does not fall back to a default, previously used, or neighboring tenant cell

### Requirement: Idempotency is tenant and principal scoped end to end
The gateway SHALL preserve a caller-supplied idempotency key across forwarding and automatic retries. The effective idempotency namespace MUST include the configured tenant cell, the authenticated member actor and the work context so identical public keys cannot replay or collide across tenants, members or contexts. Existing canonical-payload mismatch rejection and failed-mutation retry behavior SHALL remain authoritative at the cell mutation boundary.

#### Scenario: Gateway retries after a lost acknowledgement
- **WHEN** the gateway retries the same mutation for the same tenant, member, context, command, canonical arguments, and idempotency key after losing the first acknowledgement
- **THEN** the cell returns the recorded successful result without executing the mutation leaf twice

#### Scenario: Same key is used by another tenant
- **WHEN** two tenants use the same public idempotency-key value for their own mutations
- **THEN** each tenant has an independent idempotency record and neither can receive or suppress the other's result

#### Scenario: Same key is used by another member of one tenant
- **WHEN** two members of one tenant send the same mutation with the same idempotency key through one client
- **THEN** each member has an independent idempotency record and neither can receive or suppress the other's result

#### Scenario: Same scoped key is reused for different input
- **WHEN** one tenant and member reuse an idempotency key with a different command or canonical payload
- **THEN** the cell rejects the request with `IDEMPOTENCY_KEY_REUSED`
- **AND** the previously recorded result is not disclosed for the mismatched request

#### Scenario: Forwarded mutation fails before completion
- **WHEN** a forwarded mutation fails without committing and is retried with the same scoped key
- **THEN** the retry remains executable rather than replaying a successful result that does not exist

## ADDED Requirements

### Requirement: Membership revisions reach the cell as signed documents
The control plane SHALL deliver each membership revision to its cell through a private authenticated command, as a signed full member list that names its tenant and cell, a monotonic number and a random identifier. The cell SHALL apply it through its writer, SHALL refuse one with a bad signature, another tenant or cell, or no newer number, and SHALL return a receipt. The gateway SHALL sign only confirmed revisions.

#### Scenario: The receipt for a revision is lost
- **WHEN** the control plane resends a revision whose receipt it did not receive
- **THEN** the cell returns the original receipt for that revision identifier
- **AND** it applies the revision once

#### Scenario: A restored cell holds an older revision
- **WHEN** a cell becomes ready after a restore with an older revision than the control plane holds
- **THEN** the cell reports its revision
- **AND** the control plane delivers the current revision again before it routes requests at that revision

#### Scenario: A request carries a revision the cell has not applied
- **WHEN** a request's signed revision is newer than the cell's current revision
- **THEN** the cell reports the workspace as unavailable
- **AND** it does not serve the request from the older membership
