## MODIFIED Requirements

### Requirement: Extraction records capture metadata as the file states it

Image and video extraction SHALL record the original's capture facts with its extracted text. These include the date and time in their stated clock basis, position, camera make and model, and pixel dimensions. When the original states no date, a registered capture name can supply its date and time. The sidecar SHALL preserve stated precision and keep each missing value absent.

#### Scenario: A phone photo with an offset

- **WHEN** a JPEG records an original capture time of 2012-07-14 18:05:00 with offset +03:00 and a valid GPS position
- **THEN** the sidecar records that time with offset +03:00, the capture date 2012-07-14, and that position

#### Scenario: An image states capture facts in more than one field

- **WHEN** more than one supported field states a complete original day
- **THEN** the order is EXIF original date and offset, valid GPS time and date, XMP EXIF original date, XMP IPTC creation date, then IPTC creation date
- **AND** a valid GPS time and date supply a UTC timestamp ending in `Z` and a UTC basis when selected

#### Scenario: A raw photo

- **WHEN** the original is a camera RAW file
- **THEN** extraction uses the RAW reader's timestamp, which may come from the generic date-time field when the file has no original timestamp

#### Scenario: Metadata must fit safe frontmatter

- **WHEN** an image records a GPS fix, camera details or pixel dimensions
- **THEN** extraction writes the stated fields as valid YAML and renders coordinates as plain decimals
- **AND** it keeps the position absent for a void fix or missing or invalid position references
- **AND** it decodes UTF-8 camera labels, removes control characters and bounds their length

#### Scenario: A video with a local creation time

- **WHEN** a video states a QuickTime creation date with a local offset
- **THEN** extraction records that time with its local offset and calendar day

#### Scenario: A video with a local creation day

- **WHEN** a video states only a day in its QuickTime original creation field
- **THEN** extraction records that day and leaves capture time absent

#### Scenario: A video with only a UTC creation time

- **WHEN** a video's container records a UTC creation time and no QuickTime creation date
- **THEN** the sidecar records that time ending in `Z`, the UTC date as the capture date, and `capture_date_basis: utc`

#### Scenario: A scanned print

- **WHEN** a scan states only a modification, digitisation or generic EXIF date and its name states no date
- **THEN** the sidecar has no capture time, no capture date and no position
- **AND** a date filter matches it under the vault-entry fallback, labelled `source-date`

#### Scenario: A screenshot named with its time

- **WHEN** an image with no camera metadata is named `Screenshot from 2026-03-02 14-05-09.png`
- **THEN** the sidecar records the capture time 2026-03-02T14:05:09, the capture date 2026-03-02 and the source `file-name`

#### Scenario: A name with a UTC timestamp

- **WHEN** the original states no date and a registered name format states a capture time in UTC
- **THEN** the capture time ends in `Z` and the capture basis is `utc`

#### Scenario: An original date with day precision

- **WHEN** the original metadata states a complete calendar day and no clock time to the second
- **THEN** the capture date and source are present, and capture time is absent

#### Scenario: An unrecognised capture name

- **WHEN** the name matches no registered capture format or states an impossible date or a year outside 1990 through next year
- **THEN** extraction obtains no capture date from the name

### Requirement: A capture date records its source

A sidecar SHALL record the evidence key in `capture_date_source`. The registry classes are `evidence` and `fallback`. The evidence order is `camera-exif`, `matched-original` and `file-name`. The saved-day fallback uses its own stored field. The vault-entry fallback SHALL be derived, and file modification time SHALL supply no date.

#### Scenario: A camera date outranks a matched date

- **WHEN** the original of a sidecar with a `matched-original` date later states a camera capture day or time
- **THEN** the sidecar records the original's date with `camera-exif`

#### Scenario: Dates on older sidecars

- **WHEN** a sidecar records a capture date without a source
- **THEN** it reads as `camera-exif`

### Requirement: Recovery accepts only a unique match

The owner operation SHALL accept `recover`. An image with no original date can take the timestamp and clock basis from a camera-timed original. The nearest original must be within the match distance, agree in aspect ratio and agree at a finer scale. Every original with a different capture time must be at least the margin farther. The preview SHALL count a refusal under its reason.

#### Scenario: A re-encoded copy without EXIF

- **WHEN** the vault holds a camera-timed photo and a resized copy that states no date
- **THEN** the copy takes the original's capture time and basis under `matched-original` with its page id as `capture_date_matched_from`

#### Scenario: A copy states its own original day

- **WHEN** a copy states an XMP day and resembles an original with a different timestamp
- **THEN** the copy keeps the XMP day

#### Scenario: Two shots of one scene

- **WHEN** a copy is as close to two originals that state different capture times as to either one
- **THEN** it is unmatched because another original is nearly as close

#### Scenario: Two copies of one original

- **WHEN** two originals state one capture time and a copy matches both
- **THEN** the match is accepted

#### Scenario: A look-alike of a different picture

- **WHEN** a copy is a photo of a different page that passes the hash bound
- **THEN** it is unmatched because the closest original differs at a finer scale

### Requirement: An owner operation adds capture metadata to existing sidecars without changing their text

The owner SHALL be able to run capture metadata recovery through `maintain_memory`. Its preview SHALL give a `plan_id`; the write SHALL require that plan and a reason. The write SHALL change only the capture block. With no file, name or match facts it SHALL leave the page alone. A weaker source SHALL never replace a stronger date.

#### Scenario: A sidecar with owner notes

- **WHEN** a sidecar has extracted text, owner notes and prior-extraction pages
- **THEN** the write keeps their bytes and updates the capture block
- **AND** a page held in the page store receives the write through that store

#### Scenario: An original that is not on the volume

- **WHEN** the original bytes are off the volume
- **THEN** the job leaves the sidecar alone, counts `bytes not on the volume` and does not fetch the original

#### Scenario: An ambiguous legacy sidecar

- **WHEN** the job cannot distinguish the extracted text from owner notes
- **THEN** it leaves the sidecar alone and counts the skip

### Requirement: A recovered date survives re-extraction

A `matched-original` date SHALL record `capture_date_matched_from`, a page id or a path relative to the owner's folder of originals. It SHALL survive re-extraction and plain backfill unless the original states evidence of higher precedence.

#### Scenario: A recovered date survives a re-read

- **WHEN** re-extraction reads a matched copy with no original date
- **THEN** the copy keeps the recovered date, source and origin

### Requirement: The recovery preview reports what it will date

The preview SHALL report `dated_by_source` (dates by source after the plan applies), `undated`, each unmatched reason with its count and a bounded page list (`unmatched`, `unmatched_listed`), and a bounded list of planned matches with time and origin (`matched_listed`). Each planned page's receipt row SHALL carry its source, day or timestamp, any match origin and any saved day. The `plan_id` SHALL bind `recover` and `originals_root`, so a plan names exactly one recovery.

#### Scenario: A preview before the write

- **WHEN** the owner previews a recovery on a vault with one matchable copy and one unrelated image
- **THEN** `dated_by_source` counts the matched date and `unmatched` counts the unrelated image under its reason
- **AND** `matched_listed` names the copy with the matched time and the original it came from
- **AND** no sidecar changes until the write names the `plan_id`

#### Scenario: A preview includes saved days

- **WHEN** the owner previews a recovery
- **THEN** the counts describe the evidence and saved days after the plan applies
- **AND** `undated` counts photos and videos with neither an evidence day nor a saved day
- **AND** the planned matches list their time and origin

### Requirement: A photo or video with no evidence date answers a date search under a fallback day

When a media sidecar has no evidence date, a search SHALL use its stored `capture_saved_date` under `saved-date`. If neither field is present, search SHALL derive the day from `captured` under `source-date`. The selected day and source SHALL answer the existing indexed filters. Scene frames and part pages get neither fallback. Search hits SHALL expose `capture_date_source`.

#### Scenario: A filed scan in a date window

- **WHEN** a search filters the capture date to a window that holds the day a scan was filed, and the scan states no date
- **THEN** the scan is a result and its source reads `source-date`

#### Scenario: Evidence only

- **WHEN** the same search also requires `page.capture_date_source` to be `camera-exif`
- **THEN** the scan is not a result

#### Scenario: Saving and filing happen on different days

- **WHEN** an undated picture has a registered saved day earlier than the day it enters the vault
- **THEN** an indexed filter on the saved day and `saved-date` finds the picture

## ADDED Requirements

### Requirement: A registered save day is separate from the capture date

Ingest, re-extraction and owner recovery SHALL record the day in a registered save or send name as `capture_saved_date`. The save day SHALL leave the capture date and capture time unset when the original has no evidence date. Recovery SHALL include the saved day and its source in the plan-bound preview.

#### Scenario: An original time and a send stamp

- **WHEN** the original states a capture time and its name states a send day
- **THEN** the sidecar retains both, and date search uses the capture day with its evidence source
