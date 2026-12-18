## MODIFIED Requirements

### Requirement: A personal Source handoff can carry a large original

When a Source request to `upload_files` specifies `size_bytes` above the one-shot limit on a verified personal HTTP listener, the tool SHALL offer a tus resumable handoff up to the configured session maximum. With `hold=true` or an import identity, the resumable upload SHALL end as a held file handle and SHALL NOT publish a Source. The descriptor SHALL name the endpoint, required metadata, limits and next action. The prepared response SHALL report `committed=false`.

#### Scenario: The client requests a Source larger than the one-shot limit

- **WHEN** the owner requests a Source above the one-shot limit and supplies its expected SHA-256
- **THEN** the tool returns a resumable handoff with the exact declared size and the session limits
- **AND** the handoff accepts chunks no larger than the listener's request limit

#### Scenario: The requested maximum exceeds the session ceiling

- **WHEN** the owner declares a Source larger than the listener's upload session maximum
- **THEN** the tool reports that ceiling without opening a session

#### Scenario: The caller requires a hold

- **WHEN** a Source request specifies `hold=true` and exceeds the one-shot limit
- **THEN** the tool offers a resumable handoff whose completed upload returns a held handle and stores no Source

#### Scenario: An import identity exceeds the one-shot limit

- **WHEN** a Source request specifies an import identity and exceeds the one-shot limit
- **THEN** the tool offers a resumable handoff whose completed upload returns a held handle that keeps the import identity
- **AND** a second import of the same file under that identity finds the Source that the first one stored

#### Scenario: The listener does not serve resumable Source handoffs

- **WHEN** an owner requests a large Source on an ingress that offers only the multipart handoff
- **THEN** the tool reports that ingress's size limit without accepting an upload

## ADDED Requirements

### Requirement: Every personal upload lane sends a large file in parts

When `upload_files` on a personal server declares `size_bytes` above the ticket's request limit and within the per-file limit, the tool SHALL return a resumable handoff for the Evidence, Source and import lanes. Its `next` steps SHALL open the session, send the file in parts and check the result, as POSIX shell lines that need only `sh` and `curl`. The session SHALL end as a one-request send under the same ticket ends.

#### Scenario: Held Evidence sent in parts from a shell

- **WHEN** an agent asks for Evidence above the request limit and runs the `open`, `send` and `check` lines in order
- **THEN** the check reports a held file with the declared digest and size
- **AND** `save_evidence` with that file stores the exact bytes

#### Scenario: An Evidence ticket that names its destination

- **WHEN** an agent asks for Evidence above the request limit with a scope and a category, and runs the three lines
- **THEN** the session saves the file there
- **AND** the ticket's status reports `saved` with the same digest

#### Scenario: An import archive sent in parts

- **WHEN** an agent sends an import archive above the request limit through the three lines
- **THEN** `imports.file` with the ticket's token finds the archive and unpacks its files

#### Scenario: A file above the old 2 GiB session default

- **WHEN** the per-file setting is unset and an agent declares an Evidence file of 3 GiB
- **THEN** the tool returns a resumable handoff
- **AND** the listener opens a session for the declared length

#### Scenario: A login that cannot open an upload in parts

- **WHEN** a login without the owner's unrestricted access declares a file above the request limit
- **THEN** `upload_files` refuses with `UPLOAD_HANDOFF_UNAVAILABLE`
- **AND** the reason says that this login cannot open an upload in parts, that the owner's login can, and which size goes in one request

#### Scenario: A send page ticket above the request limit without a digest

- **WHEN** an agent asks for an Evidence ticket with a destination and no `expected_sha256`, for a file above the request limit
- **THEN** `upload_files` refuses with `INVALID_UPLOAD_HANDOFF`
- **AND** the reason says that a sandbox can send the file in parts with its digest, or that the person can run `evermatter attach` on the server

### Requirement: A batch routes each item by its own lane

When `upload_files` receives `uploads`, each item above one request on a personal server SHALL receive the same part-sending ticket and steps that a single call gives it. The batch pre-check SHALL refuse only what a single call would refuse for that item. When any item goes in parts, the batch reply SHALL carry the item's own steps. The batch SHALL remain all-or-none, with its disk-floor and hold-quota admission over the full sizes.

#### Scenario: A mixed batch sends in parts and in one request

- **WHEN** a held Evidence batch has one item above one request and one within it
- **THEN** the large item's steps send it in parts, the small item sends once, and both held files reach their saves

#### Scenario: A batch item above the per-file cap

- **WHEN** one batch item is above `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
- **THEN** the batch is refused with the per-file cap's wording and no ticket is issued

### Requirement: A ticket stays within the proxy edge's request limit

A ticket SHALL send in one request at most the smaller of `EVERMATTER_UPLOAD_MAX_BYTES` and `EVERMATTER_UPLOAD_EDGE_MAX_BYTES`, whose default SHALL be 100 MiB, and SHALL send a larger declared file in parts. Parts SHALL be the fixed part size, which is within the default edge limit; the edge setting SHALL decide routing, not the part size.

#### Scenario: A raised single-request setting

- **WHEN** `EVERMATTER_UPLOAD_MAX_BYTES` is 1 GiB, the edge setting is unset, and an agent declares a file of 200 MiB
- **THEN** `upload_files` returns a resumable handoff
- **AND** with the edge setting also at 1 GiB, it returns a one-request ticket

### Requirement: One setting bounds a file on the session, request, hold and pull routes

On a standalone server, `EVERMATTER_UPLOAD_SESSION_MAX_BYTES` SHALL bound one file in an upload session, a plain `/upload` request on either listener, a held upload and a pulled file handle. Its default SHALL be 10 GiB. No single-request limit SHALL exceed it. The tool SHALL refuse a declared file above it with `TOO_LARGE` and name the file's size, the limit and the setting.

#### Scenario: A file above the setting

- **WHEN** the setting is 4,096 bytes and an agent declares a file of 4,097 bytes
- **THEN** `upload_files` refuses with `TOO_LARGE`, naming both sizes and `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
- **AND** a direct preserve of 4,097 bytes refuses with `TOO_LARGE`

#### Scenario: A setting below the single-request limit

- **WHEN** the setting is below `EVERMATTER_UPLOAD_MAX_BYTES`
- **THEN** one request on the public and the loopback listener carries at most the setting

### Requirement: An import ticket refuses an archive larger than one import unpacks

`upload_files` with lane `import` SHALL refuse a declared `size_bytes` above `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES` with `ARCHIVE_TOO_LARGE`, before any byte is sent, and SHALL name the limit and the setting. `imports.file` SHALL keep refusing an archive that unpacks past that setting, and a zip member above 2 GiB.

#### Scenario: An archive above the expansion cap

- **WHEN** the setting is unset and an agent declares an import archive of 512 MiB and one byte
- **THEN** `upload_files` refuses with `ARCHIVE_TOO_LARGE`, naming `EVERMATTER_IMPORT_MAX_EXPANDED_BYTES`

### Requirement: A held session's commit keeps one copy of the file

A held session's commit SHALL give its verified part a name in the hold store without copying its bytes where the volume allows, so the file is one copy on disk until a save makes the vault's copy. Where it must copy, it SHALL check the room for that copy first.

#### Scenario: A file saved on arrival

- **WHEN** a destination ticket's session commits and starts its save
- **THEN** the private state holds one copy of the file
