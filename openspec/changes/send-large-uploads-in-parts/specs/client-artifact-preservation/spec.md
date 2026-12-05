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

When `upload_files` on a personal server declares `size_bytes` above the single-request limit and within the per-file limit, the tool SHALL return a resumable handoff for the Evidence, Source and import lanes. Its `next` steps SHALL open the session, send the file in parts and check the result, as POSIX shell lines that need only `sh` and `curl`. The session SHALL end as a one-request send under the same ticket ends.

#### Scenario: Held Evidence sent in parts from a shell

- **WHEN** an agent asks for Evidence above the single-request limit and runs the `open`, `send` and `check` lines in order
- **THEN** the check reports a held file with the declared digest and size
- **AND** `save_evidence` with that file stores the exact bytes

#### Scenario: An Evidence ticket that names its destination

- **WHEN** an agent asks for Evidence above the single-request limit with a scope and a category, and runs the three lines
- **THEN** the session saves the file there
- **AND** the ticket's status reports `saved` with the same digest

#### Scenario: An import archive sent in parts

- **WHEN** an agent sends an import archive above the single-request limit through the three lines
- **THEN** `imports.file` with the ticket's token finds the archive and unpacks its files

#### Scenario: A file above the old 2 GiB session default

- **WHEN** the per-file setting is unset and an agent declares an Evidence file of 3 GiB
- **THEN** the tool returns a resumable handoff
- **AND** the listener opens a session for the declared length

### Requirement: One setting bounds a file on every upload route

On a standalone server, `EXOMEM_UPLOAD_SESSION_MAX_BYTES` SHALL bound one file on every upload route: an upload session, a plain `/upload` request on either listener, a held upload and a pulled file handle. Its default SHALL be 10 GiB. No single-request limit SHALL exceed it. The tool SHALL refuse a declared file above it with `TOO_LARGE` and name the file's size, the limit and the setting.

#### Scenario: A file above the setting

- **WHEN** the setting is 4,096 bytes and an agent declares a file of 4,097 bytes
- **THEN** `upload_files` refuses with `TOO_LARGE`, naming both sizes and `EVERMATTER_UPLOAD_SESSION_MAX_BYTES`
- **AND** a direct preserve of 4,097 bytes refuses with `TOO_LARGE`

#### Scenario: A setting below the single-request limit

- **WHEN** the setting is below `EXOMEM_UPLOAD_MAX_BYTES`
- **THEN** one request on the public and the loopback listener carries at most the setting
