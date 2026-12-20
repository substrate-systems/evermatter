## MODIFIED Requirements

### Requirement: An Audio Read Never Restores An Evicted Original Inside The Request

The audio read and the fetch of its excerpt SHALL restore an evicted original as the local video read does: the checks that need no transfer first, then the background restore in the serving process and `MEDIA_RESTORING` in 2 seconds or less. A second read during the restore SHALL never get `STORE_BUSY`.

If a restore would register a new canonical Source copy on a read-only vault, the read SHALL instead answer `MEDIA_RESTORE_READ_ONLY` without starting a restore.

#### Scenario: A read needs a new canonical Source copy

- **WHEN** the caller can read the original but its restore needs new custody on a read-only vault
- **THEN** the read reports the read-only restriction and starts no transfer

#### Scenario: An evicted recording

- **WHEN** a client asks for audio from a recording whose original is evicted and eligible for restore
- **THEN** the call answers `MEDIA_RESTORING` in 2 seconds or less, names the call to retry, and carries the estimate

### Requirement: An Excerpt Fetch Takes The Download Slot Without Waiting

A fetch of an excerpt handle SHALL take the download route's slot without blocking. A busy slot SHALL answer HTTP 503 with the code `EXCERPT_BUSY` and a `Retry-After` header. A restoring original SHALL answer HTTP 503 with the code `MEDIA_RESTORING`, its estimate and a `Retry-After` header. Neither SHALL become `ORIGINAL_UNAVAILABLE`.

If a read-only vault must defer a restore to avoid creating a canonical Source copy, an authorised fetch SHALL answer HTTP 409 with `MEDIA_RESTORE_READ_ONLY`.

#### Scenario: The vault cannot restore the excerpt in read-only mode

- **WHEN** an authorised fetch needs a new canonical Source copy on a read-only vault
- **THEN** the response gives the read-only reason without a retry timer

#### Scenario: Two excerpt fetches at once

- **WHEN** a second excerpt fetch arrives while the download slots are taken
- **THEN** it answers HTTP 503 with `EXCERPT_BUSY` and a `Retry-After` header at once

#### Scenario: A link opened while the original is restoring

- **WHEN** a person opens an excerpt link while its original is being restored
- **THEN** the fetch answers HTTP 503 with `MEDIA_RESTORING` and a `Retry-After` header, not `ORIGINAL_UNAVAILABLE`
