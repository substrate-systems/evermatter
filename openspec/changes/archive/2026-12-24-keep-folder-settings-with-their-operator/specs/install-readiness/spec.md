# Install Readiness Delta

## MODIFIED Requirements

### Requirement: Service-Aware Local Client Registration

Local setup SHALL resolve one MCP client route in this order: an explicit valid service
URL, a valid service origin in a cwd `.env` that it may read, a valid inherited `EXOMEM_BASE_URL`,
then the manual stdio fallback. An explicit stdio selection MUST override automatic
service discovery. Claude Code and Codex service routes SHALL use their native streamable-HTTP
configuration and MUST NOT persist OAuth bearer tokens. A present invalid configured URL
MUST fail before configuration mutation.

#### Scenario: Configured service becomes the shared client route

- **WHEN** setup runs with a valid `--mcp-url` or configured `EXOMEM_BASE_URL`
- **THEN** Claude Code and Codex receive the normalized `/mcp` HTTP endpoint
- **AND** their configuration does not launch a full Exomem stdio process
- **AND** setup prints the native client authentication follow-up

#### Scenario: Local-only setup retains stdio

- **WHEN** no valid service URL is configured or the caller explicitly selects stdio
- **THEN** setup registers the existing durable stdio command
- **AND** the plugin does not start a second Exomem core

#### Scenario: Unsafe service URL is rejected before configuration mutation

- **WHEN** a service URL contains credentials, a query, a fragment, an unrelated path,
  malformed authority, or public plain HTTP
- **THEN** setup rejects it with an actionable error
- **AND** existing client and plugin configuration remains unchanged

#### Scenario: Another project's file names a service

- **WHEN** setup runs in a folder whose `.env` it may not read and that file names a service origin
- **THEN** setup ignores that origin and names the file on stderr
