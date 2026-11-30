## MODIFIED Requirements

### Requirement: Uploads keep a free-space floor on the vault disk

The service SHALL apply the configured `upload_floor_bytes` to payload allocations on the vault volume. This includes multipart spools, resumable parts, final storage copies, signed-container extraction, archive members, direct preserve and hydration. Refusals SHALL report `MEDIA_SPACE_BUSY` with free space, the floor applied, the size and a retry hint. A vault without the key SHALL apply no floor. A small save meets the lower hard floor that its own requirement sets.

#### Scenario: An upload that would cross the floor

- **WHEN** the next upload allocation would consume the available room above the floor
- **THEN** the allocation is refused with `MEDIA_SPACE_BUSY` and a retry hint
- **AND** the listener retains any bytes it acknowledged on prior resumable requests

#### Scenario: Another write needs space reserved for a completed upload

- **WHEN** a final part has reserved space for its ordinary or pooled commit stages
- **THEN** another upload or hydration cannot spend that room
- **AND** a space refusal during commit leaves the full original available to the background retry

## ADDED Requirements

### Requirement: A small save meets a hard floor, not the upload floor

A save of at most `small_save_bytes` (default 1 MiB) SHALL meet only the lower of the upload floor and `small_save_floor_bytes` (default 1 GiB). Larger media SHALL keep the upload floor. A page move's own page bytes SHALL NOT count toward that size, and the move SHALL still meet the hard floor. The size is that of one original, or of the originals one commit writes. Both keys sit in the vault's media store policy.

#### Scenario: A small save between the two floors

- **WHEN** free space is above the hard floor and below the upload floor and a 2 KB evidence original is saved
- **THEN** the save succeeds

#### Scenario: Media between the two floors

- **WHEN** free space is in the same range and a 2 MiB media upload arrives
- **THEN** it is refused with `MEDIA_SPACE_BUSY` that reports the upload floor

#### Scenario: A small save below the hard floor

- **WHEN** free space is below the hard floor and a 2 KB evidence original is saved
- **THEN** it is refused with `MEDIA_SPACE_BUSY` that reports the hard floor

#### Scenario: A page move between the two floors

- **WHEN** free space is in the range between the floors and a page whose body exceeds 1 MiB is moved
- **THEN** the move succeeds and its page bytes do not count as media
