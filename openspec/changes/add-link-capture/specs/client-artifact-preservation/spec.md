# Spec Delta

## MODIFIED Requirements

### Requirement: A personal Source handoff can carry a large original

When a Source request to `upload_files` specifies `size_bytes` above the one-shot limit on a verified personal HTTP listener, the tool SHALL offer a tus resumable handoff up to the configured session maximum. With `hold=true`, the resumable upload SHALL end as a held file handle and SHALL NOT publish a Source. The descriptor SHALL name the endpoint, required metadata, limits and next action. The prepared response SHALL report `committed=false`.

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
- **THEN** the tool reports that limit without issuing an upload that would publish directly

#### Scenario: The listener does not serve resumable Source handoffs

- **WHEN** an owner requests a large Source on an ingress that offers only the multipart handoff
- **THEN** the tool reports that ingress's size limit without accepting an upload

### Requirement: A verified resumable Source enters custody once

The listener SHALL verify the complete SHA-256. For a held ticket it SHALL return a held file handle, and `save_source` SHALL publish the original through the governed Source commit. For any other ticket it SHALL publish the original through that commit itself. Sending every byte SHALL not by itself report that a Source is stored. The terminal receipt SHALL identify the Source, artifact and verified digest.

#### Scenario: Canonical publication completed before the acknowledgement was interrupted

- **WHEN** the canonical Source commit completed before an interruption
- **THEN** the listener reuses the exact receipt without duplicating the Source
- **AND** the same command can retrieve its receipt for 24 hours after settlement

#### Scenario: A partial publication cannot prove its outcome

- **WHEN** a stop leaves canonical files without complete evidence of their commit
- **THEN** the listener retains the uploaded bytes and reports an unknown Source outcome

#### Scenario: A held resumable upload is redeemed once
- **WHEN** a held resumable upload completes and `save_source` redeems its handle with a title, url and link record
- **THEN** one Source is stored with those fields and the handle cannot be redeemed again
