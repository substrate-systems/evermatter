## ADDED Requirements

### Requirement: A held upload belongs to the login that asked for it

On a personal server, an upload ticket, its status, the file it holds and a copy that waits to be saved SHALL belong to the login that asked for the ticket. Refreshing an access token SHALL preserve that ownership while the login remains active. A login SHALL be one refresh family of one client, issuer, audience and session generation. Only the access token that verified the current request SHALL prove a login; work that runs without one SHALL carry the login that its ticket recorded.

#### Scenario: The access token is renewed while a file is held

- **WHEN** an upload ends as a held file and the same login renews its access token once or several times
- **THEN** the login reads the status, saves the file with the held `file`, or cancels it, as it could before the renewal
- **AND** the count of files that wait to be saved includes the file once

#### Scenario: The file arrives after a renewal

- **WHEN** the login renews its access token between the ticket and the send, in one request or in parts
- **THEN** the renewed login owns the held file and its status

#### Scenario: Somebody else presents the handle or the status name

- **WHEN** another client, another login of the same client or another person presents it, with a first or a renewed access token
- **THEN** it gets the answer for an upload that does not exist, and the held file stays as it is

#### Scenario: A login sends files across a renewal

- **WHEN** a login that used part of its quota of held files, tickets or upload sessions renews its access token
- **THEN** the renewed login has only the rest of that quota

#### Scenario: An earlier release wrote the record

- **WHEN** a stored upload record names no login
- **THEN** only the access session that it names owns it

### Requirement: An upload ticket outlives the access token that asked for it

When the file of a ticket arrives, the service SHALL recheck the login that asked for the ticket. The active login SHALL stand in for the end of its access token until the ticket expires. Delegated downloads SHALL keep the end of the access token as their own.

#### Scenario: The access token ends before the file arrives

- **WHEN** the access token ends after the ticket was issued and the login remains active
- **THEN** the service takes the file as the ticket says

#### Scenario: The login ended before the file arrives

- **WHEN** the login is closed, its access session is revoked, or the server's session generation changed
- **THEN** the service refuses the file and holds nothing
