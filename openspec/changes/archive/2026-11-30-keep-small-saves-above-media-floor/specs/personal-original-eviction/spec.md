## MODIFIED Requirements

### Requirement: Uploads keep a free-space floor on the vault disk

The service SHALL apply the configured `upload_floor_bytes` to payload allocations on the vault volume. This includes multipart spools, resumable parts, final storage copies, signed-container extraction, archive members, direct preserve and hydration. Refusals SHALL report `MEDIA_SPACE_BUSY` with free space, the floor applied, the size and a retry hint. A vault without the key SHALL apply no floor. A small original meets the lower hard floor that its own requirement sets.

#### Scenario: An upload that would cross the floor

- **WHEN** the next upload allocation would consume the available room above the floor
- **THEN** the allocation is refused with `MEDIA_SPACE_BUSY` and a retry hint
- **AND** the listener retains any bytes it acknowledged on prior resumable requests

#### Scenario: Another write needs space reserved for a completed upload

- **WHEN** a final part has reserved space for its ordinary or pooled commit stages
- **THEN** another upload or hydration cannot spend that room
- **AND** a space refusal during commit leaves the full original available to the background retry

## ADDED Requirements

### Requirement: A small original meets a hard floor, not the upload floor

An allocation whose largest single original is at most `small_save_bytes` (default 1 MiB) SHALL meet only the lower of the upload floor and `small_save_floor_bytes` (default the larger of 1 GiB and `max_temporary_bytes`). A larger original SHALL keep the upload floor. This covers every metered allocation, including hydration, held uploads, client downloads and spools. An invalid value SHALL fall back to its default with one warning.

#### Scenario: A small save between the two floors

- **WHEN** free space is above the hard floor and below the upload floor and a 2 KB evidence original is saved
- **THEN** the save succeeds

#### Scenario: Media between the two floors

- **WHEN** free space is in the same range and a 2 MiB media upload arrives
- **THEN** it is refused with `MEDIA_SPACE_BUSY` that reports the upload floor

#### Scenario: A small save below the hard floor

- **WHEN** free space is below the hard floor and a 2 KB evidence original is saved
- **THEN** it is refused with `MEDIA_SPACE_BUSY` that reports the hard floor

#### Scenario: Several small originals in one commit

- **WHEN** free space is between the floors and one commit writes four originals that are each under 1 MiB and together above it
- **THEN** the commit succeeds, because the largest original chooses the floor, not the sum

#### Scenario: One large original in the commit

- **WHEN** free space is between the floors and a commit writes a small original and one above 1 MiB
- **THEN** the commit is refused with `MEDIA_SPACE_BUSY` that reports the upload floor, and writes neither

#### Scenario: A move of a large page

- **WHEN** free space is between the floors and a page above 1 MiB is moved
- **THEN** the move is refused with `MEDIA_SPACE_BUSY` and the page stays where it was

#### Scenario: Later graph work for a large original

- **WHEN** free space falls between the floors while the links to a moved original above 1 MiB resume
- **THEN** that work waits with the reason `no_room` until the upload floor is met

#### Scenario: A stream of unknown length

- **WHEN** an upload of unknown length arrives with free space between the floors
- **THEN** its first MiB meets the hard floor, and the write that passes 1 MiB meets the upload floor

#### Scenario: A setting that is not a whole number

- **WHEN** the policy sets `small_save_bytes` or `small_save_floor_bytes` to text, a negative number or a fraction
- **THEN** saves use the default for that key and the log names the key once
