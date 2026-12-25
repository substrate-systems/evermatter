# Local Client Ingress Delta

## MODIFIED Requirements

### Requirement: Local tokens are issued, listed and revoked on the owner's machine

`exomem auth issue-local --client <name> --output <file>` SHALL mint a non-expiring local
session for the configured owner identity, create the file exclusively with mode 0600 and
never print or log the token. A failure to write the file SHALL revoke the new session.
`exomem auth sessions` SHALL list local sessions and name their ingress, `exomem auth revoke
<id>` SHALL end one, and `exomem auth revoke --all` SHALL end every session of the store it names.

#### Scenario: Issue a token
- **WHEN** a process running as the owner's user with the service configuration issues a token for client label `home`
- **THEN** a 0600 file holds it, the command prints only its session id, client label and output path, and the next local request with it is accepted

#### Scenario: Revoke a token
- **WHEN** that session is revoked, or all sessions are revoked
- **THEN** the next local request with the token receives a 401

#### Scenario: The store that the commands act on
- **WHEN** one of these commands runs without `FASTMCP_HOME` and `FASTMCP_ENV_FILE` in its environment
- **THEN** it takes `FASTMCP_HOME` from the service's `service.env`, and never from a `.env` in the folder it runs in

#### Scenario: An unknown session
- **WHEN** `auth revoke <id>` names a session that the store does not hold
- **THEN** it says so and exits with code 1

#### Scenario: A store that does not know the signing key
- **WHEN** `auth revoke --all` runs and the store holds no record of the signing key, or a damaged one
- **THEN** no session ends, the message names the store or the damaged record, and the exit code is 1

#### Scenario: The folder names another store
- **WHEN** `auth revoke` or `auth issue-local` runs in a folder whose `.env` sets a `FASTMCP_HOME` other than the store in force, or in one whose unused `.env` names another shared storage or holds a line for either that needs a name from the environment other than `HOME`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA` or `PROGRAMDATA`
- **THEN** it exits with code 2 before it writes anything, and names the store in force
- **AND** `auth sessions` prints a warning and lists the sessions of the store in force

#### Scenario: The service's settings file cannot be read
- **WHEN** `service.env` cannot be read, or sets `FASTMCP_ENV_FILE` and no `FASTMCP_HOME`, or a `FASTMCP_HOME` that is not a full path, or a shared storage, or `EVERMATTER_SERVICE_ENV` names a missing file, and the environment names no store
- **THEN** `auth revoke` and `auth issue-local` exit with code 2 before they write anything, and `auth sessions` prints a warning
