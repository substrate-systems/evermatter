## MODIFIED Requirements

### Requirement: Owners retrieve originals only with their own authority

The web app SHALL require the owner's signed-in session for `GET /api/evermatter/cloud/download`. For a signed-in owner, the route SHALL redirect to the gateway's `/download` with a short-lived ticket bound as design D8 of `add-cloud-media-store` states. The gateway's `/download` SHALL accept the owner's OAuth access token, that browser ticket for the exact path, or an agent ticket for the exact path, and SHALL forward an accepted request to the cell. The cell SHALL hydrate an evicted original if needed and stream it with byte-range support. The cell SHALL stream the original from its copy on the volume and SHALL NOT write another full copy for the download. When that copy matches its recorded cache identity, the cell SHALL NOT hash it again. Otherwise the cell SHALL hash it before the first byte. The cell SHALL stop the response when the file changes before the last byte. A tool result MAY carry the web app's link because the link itself requires the owner's signed-in session. A tool result MAY carry the gateway's `/download` address and an agent ticket, as two separate values in `fetch` only. The address alone SHALL open nothing. A tool result SHALL NOT carry an address that holds a ticket, any other bearer link, a presigned URL or ciphertext metadata. `evermatter cloud download` SHALL fetch an original over OAuth, stream it to a temporary file, verify size and SHA-256 against the record, and rename it into place only after both match; any failure SHALL delete the partial file.

When the gateway declares a valid `https` app origin in its trusted header and the cell's upload bridge is on, `download_files` SHALL include `link`. It SHALL omit `link` when the header is absent, when the declared origin is not a valid `https` origin, or when the upload bridge is off. The reply SHALL carry no `next_step` command. The outcome SHALL lead with the link for every client.

#### Scenario: A link is opened without a session

- **WHEN** someone without the owner's signed-in session opens the web app's download link
- **THEN** the web app sends them to sign-in, mints no ticket, and contacts neither the gateway nor the cell

#### Scenario: A reply carries the signed-in link

- **WHEN** the gateway sends a valid `https` app origin and the cell's upload bridge is on
- **THEN** `download_files` carries `link` and no `next_step`

#### Scenario: A reply without the app-origin header carries no link

- **WHEN** the gateway sends no app-origin header
- **THEN** `download_files` carries no `link`

#### Scenario: A reply with an invalid app origin carries no link

- **WHEN** the gateway sends an app origin that is not a valid `https` origin
- **THEN** `download_files` carries no `link`

#### Scenario: A reply with the upload bridge off carries no link

- **WHEN** the cell's upload bridge is off
- **THEN** `download_files` carries no `link` and no `fetch`

#### Scenario: A conversation client receives the link first

- **WHEN** `download_files` answers a conversation or unknown client on a cell where the link applies
- **THEN** its outcome leads with the link

#### Scenario: A coding client receives the same outcome

- **WHEN** `download_files` answers a coding client on a cell where the link applies
- **THEN** its outcome leads with the link and names no command
- **AND** the values that the client's shell needs stand in `fetch`

#### Scenario: A reply carries no address that opens a file by itself

- **WHEN** a reply carries `fetch` and someone requests `fetch.url` without the ticket
- **THEN** the gateway answers 401 and does not contact the cell
- **AND** no address in the reply holds the ticket

#### Scenario: A browser seeks in a recording

- **WHEN** a signed-in owner plays an evicted recording and seeks to a later timestamp
- **THEN** the cell answers the byte-range request after hydration

#### Scenario: A download writes no second copy

- **WHEN** an owner downloads a 5 GiB evicted original
- **THEN** volume use rises by the hydrated copy alone, and the route serves that copy

#### Scenario: Seeks in a hydrated recording

- **WHEN** an owner seeks three times in a hydrated 5 GiB recording whose cache identity matches
- **THEN** the cell answers each byte-range request without hashing the file

#### Scenario: A local agent downloads an original

- **WHEN** an agent runs `evermatter cloud download` for an original
- **THEN** the file appears only after its size and SHA-256 match the record
