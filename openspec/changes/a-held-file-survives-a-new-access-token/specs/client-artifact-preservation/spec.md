## ADDED Requirements

### Requirement: A held upload belongs to the login that asked for it

On a personal server, an upload ticket, its link, its status, the file it holds and a copy that waits to be saved SHALL belong to the login that asked for the ticket. Renewing an access token SHALL preserve that ownership while the login remains active. Only the access token that verified the current request SHALL prove a login. Work that runs without one SHALL carry the login that its ticket recorded.

#### Scenario: The access token is renewed while a file is held

- **WHEN** an upload ends as a held file and the same login renews its access token once or several times
- **THEN** the login reads the status, saves the file with the held `file`, or cancels it, as it could before the renewal
- **AND** the count of files that wait to be saved includes the file once

#### Scenario: The file arrives after a renewal

- **WHEN** the login renews its access token between the ticket and the send, in one request or in parts
- **THEN** the renewed login owns the held file and its status

#### Scenario: The login ends a link after a renewal

- **WHEN** the login renews its access token after the link was given and then cancels the upload by its status name
- **THEN** the link ends, and a cancel call of another login leaves it open

#### Scenario: Somebody else presents the handle or the status name

- **WHEN** another client, another login of the same client or another person presents it, with a first or a renewed access token
- **THEN** it gets the answer for an upload that does not exist, and the held file stays as it is

#### Scenario: A login sends files across a renewal

- **WHEN** a login that used part of its quota of held files, tickets or upload sessions renews its access token
- **THEN** the renewed login has only the rest of that quota

#### Scenario: An earlier release wrote the record

- **WHEN** a stored upload record names no login
- **THEN** only the access session that it names owns it

### Requirement: An upload record names its login by one value

The value SHALL cover the refresh family, client, issuer, audience, session generation and authorization session of the verified access token. A record SHALL name the access session beside it. A durable session without a refresh family is never renewed, so it has no such value: its records SHALL name the access session alone, which owns them.

#### Scenario: A session has no refresh family

- **WHEN** a durable session without a refresh family asks for a ticket
- **THEN** the records of the upload name no login, and that session reads the status and saves the file until they expire

#### Scenario: One part of the login differs

- **WHEN** a request shows the same client and person under another issuer, audience, session generation or authorization session
- **THEN** it does not own the upload

### Requirement: An upload ticket outlives the access token that asked for it

When the file of a ticket or a link arrives, the service SHALL recheck the login that asked for it. The active login SHALL stand in for the end of its access token until the ticket or the link expires. A record that names no login SHALL end with its access session. A renewal that gives up writing SHALL NOT end a ticket or a link issued before; they live at most 15 minutes and one hour. Delegated downloads SHALL keep the end of the access token as their own.

#### Scenario: The access token ends before the file arrives

- **WHEN** the access token ends after the ticket was issued and the login remains active
- **THEN** the service takes the file as the ticket says

#### Scenario: The login ended before the file arrives

- **WHEN** the login is closed, its access session is revoked, or the server's session generation changed
- **THEN** the service refuses the file and holds nothing, also when that happens while the file is arriving

#### Scenario: A ticket names no login

- **WHEN** the access session of a ticket that names no login ends before the file arrives in one request
- **THEN** the service refuses the file and holds nothing

#### Scenario: The session store cannot be read

- **WHEN** the service cannot read whether the login is still open
- **THEN** it answers 503, keeps nothing and says to try again
- **AND** the ticket still takes the file, and no answer calls it used

### Requirement: A new upload in parts replaces the login's older one of the same file

On a personal server, opening an upload in parts SHALL end an older upload in parts of the same login that carries the same bytes to the same place and still waits for parts. Its slot and its room SHALL be free before the new one is counted. An older upload whose part is being written, or whose bytes have all arrived, SHALL stay.

#### Scenario: The login sends the file again after a lost send

- **WHEN** a login with every slot taken opens an upload of a file whose older upload in parts was given up
- **THEN** the new upload opens, and the older one ends with `UPLOAD_SESSION_SUPERSEDED`

#### Scenario: The login sends another file

- **WHEN** a login with every slot taken opens an upload of a file that none of them carries
- **THEN** it is refused with `UPLOAD_SESSION_QUOTA`, and every open upload stays

### Requirement: A ticket of an earlier release keeps its rule when it is sent in parts

A ticket of an earlier release names no login. When it is sent in parts, the service SHALL ask only that the login is still open, as that release did. This is the one exception to the rule that a record with no login ends with its access session.

#### Scenario: A ticket of an earlier release is sent in parts

- **WHEN** a ticket that names no login opens an upload in parts after its access token ended, and its login is still open
- **THEN** the service takes the file, as the earlier release did

## MODIFIED Requirements

### Requirement: The upload handoff has an import lane

`upload_files` SHALL accept the lane `import` on a personal server, which SHALL imply a held upload and require `expected_sha256`. An Exomem Cloud principal SHALL be refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command. The reply SHALL keep the handoff descriptor and add `send`, the values for the packaged block, and `next`, the `manage_memory` `imports.file` call with the descriptor's token as `upload`. It SHALL carry no shell line.

#### Scenario: Import bytes keep their own rules

- **WHEN** an import archive is held
- **THEN** only `imports.file` redeems it, for the login that holds it, and it charges no media allowance
- **AND** the bearer upload routes and `exomem attach` do not accept the lane
- **AND** the held upload keeps the held-upload cap, count and one-hour life

#### Scenario: An import upload is admitted over a full media allowance

- **WHEN** the media allowance is exhausted and an agent sends an archive with the lane `import`
- **THEN** the upload is held, and an upload with the lane `source` of the same size is refused with `MEDIA_ALLOWANCE_EXCEEDED`

#### Scenario: Exomem Cloud refuses the lane

- **WHEN** a Cloud principal calls `upload_files` with the lane `import`
- **THEN** the call is refused with `UPLOAD_LANE_UNAVAILABLE`, which names no command, and no ticket is issued

#### Scenario: The reply names both steps

- **WHEN** an agent calls `upload_files` with the lane `import`
- **THEN** the reply carries `send` values and a `next` that names the `imports.file` call with the descriptor's token
- **AND** the reply holds no shell line
