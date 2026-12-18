## MODIFIED Requirements

### Requirement: A Video Read Never Restores An Evicted Original Inside The Request

A local video read SHALL call `media_store.open_original` with `restore="background"` and the request deadline. When the original is evicted, the read SHALL NOT restore it inside the request. It SHALL start one background restore and answer `MEDIA_RESTORING` in 2 seconds or less.

If a restore would register a new canonical Source copy on a read-only vault, the read SHALL instead answer `MEDIA_RESTORE_READ_ONLY` without starting a restore.

#### Scenario: A read needs a new canonical Source copy

- **WHEN** the caller can read the original but its restore needs new custody on a read-only vault
- **THEN** the read reports the read-only restriction and starts no transfer

#### Scenario: An evicted original

- **WHEN** a client calls `read_media` for a video whose original is evicted from local disk and eligible for restore
- **THEN** the call answers `MEDIA_RESTORING` in 2 seconds or less and names the call to retry
- **AND** a restore of that original is running
