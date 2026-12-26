# oauth-session-longevity Specification

## Purpose
Let OAuth session lifetime follow the provider's capabilities by removing the Exomem-specific forced access-token expiry, while keeping the GitHub account verifier, signing key and shared storage. The public path continues to reject local-ingress sessions.

## Requirements

### Requirement: OAuth session lifetime follows provider capabilities
The system SHALL construct the remote OAuth proxy without imposing an Exomem-specific fallback access-token expiry, allowing the OAuth implementation to select lifetime and refresh behavior from the upstream token response.

#### Scenario: GitHub OAuth token has no refresh metadata
- **WHEN** the upstream GitHub OAuth token response omits `expires_in` and `refresh_token`
- **THEN** Exomem does not force the downstream connection to expire after 30 days
- **AND** the OAuth implementation's no-refresh fallback policy applies

#### Scenario: Upstream provider supplies expiry or refresh metadata
- **WHEN** the upstream token response supplies an expiry or refresh token
- **THEN** the OAuth implementation uses that provider metadata without an Exomem fallback overriding it

### Requirement: Existing authentication safeguards remain intact
The system SHALL preserve the configured GitHub account verifier, stable JWT signing key, and optional shared OAuth storage when removing the forced expiry.

#### Scenario: Authenticated remote server is constructed
- **WHEN** required GitHub and Exomem authentication settings are present
- **THEN** the proxy retains the single-user verifier and existing signing/storage configuration
- **AND** only the fixed fallback-expiry override is absent

### Requirement: The public path rejects local-ingress sessions

The public OAuth session authority SHALL continue to refuse any session whose issuer or
audience is not its own, so a local-ingress session SHALL never authenticate a request on
the public path, and issuing local sessions SHALL NOT change how public sessions are
issued, refreshed, validated or revoked.

#### Scenario: A local token presented on the public path
- **WHEN** a request on the public path presents a valid local-ingress token
- **THEN** it receives the ordinary 401 with the OAuth `resource_metadata` challenge

#### Scenario: Revoke all ends both kinds
- **WHEN** the operator runs `exomem auth revoke --all`
- **THEN** public and local sessions both stop validating

### Requirement: A session writes only when its scopes allow it
The system SHALL refuse over MCP each call that writes, as the command registry classifies the invocation, when the session has `exomem:read` and not `exomem:write`. The refusal SHALL come before the command runs, and SHALL name the missing scope. Calls that read, previews and downloads SHALL stay available. A session with neither scope, a session issued before this rule and its renewals, and every other way to sign in SHALL keep what they could do.

#### Scenario: An app with the read scope alone saves
- **WHEN** a session with only `exomem:read` calls a command that writes
- **THEN** the reply says that nothing was saved and names `exomem:write`, and the vault does not change

#### Scenario: An app with the read scope alone reads
- **WHEN** the same session lists a folder, or checks a save with `validate_only`
- **THEN** it gets the ordinary reply

#### Scenario: An app that asks for renewal alone
- **WHEN** a session whose only scope is `offline_access` calls a command that writes
- **THEN** the command runs, because the session names no scope of this service

#### Scenario: A session from before the rule
- **WHEN** a session that an earlier release issued calls a command that writes, before or after a renewal
- **THEN** the command runs as before

### Requirement: A sign-in for reading alone stays so
A sign-in that allows reading alone SHALL stay so through every renewal, whatever scopes the renewal names.

#### Scenario: A renewal that does not name the read scope
- **WHEN** a sign-in with `offline_access` and `exomem:read` is renewed for `offline_access` alone, once or again, and calls a command that writes
- **THEN** the call is refused as before the renewal
