# media-capture-metadata Specification

## Purpose
Record when and where a photo or video was captured, make capture date and place searchable at indexed cost, and withhold a location from every caller who may not download the original.

## Requirements

### Requirement: Extraction records capture metadata as the file states it

Image and video extraction SHALL record each of these values in the sidecar frontmatter when the original states it:

- capture time (`capture_time`) in its stated clock basis, with the original's UTC offset when it records one;
- capture date (`capture_date`), the complete ISO calendar day in the original's stated clock basis;
- GPS latitude and longitude (`capture_lat`, `capture_lon`);
- camera make and model (`camera_make`, `camera_model`);
- pixel dimensions (`pixel_width`, `pixel_height`);
- the date source (`capture_date_source`) as defined by the date source requirement below.

The same write SHALL record these fields and the extracted text. The sidecar SHALL preserve stated precision and keep each missing value absent. It SHALL encode all metadata as valid YAML and write coordinates as plain decimals. It SHALL decode UTF-8 camera labels, remove control characters and bound their length. Position SHALL be absent for a void GPS fix or missing or invalid position references.

For an image, extraction SHALL use the supported original fields in the order below. It SHALL use the RAW reader's timestamp for RAW files, including its generic date-time fallback. Extraction SHALL NOT take a capture date from a modification time, a digitisation time or an image's generic EXIF date-time outside that RAW fallback. For a video, extraction SHALL prefer the QuickTime original creation date and preserve its precision and local offset. If that field is absent, it SHALL use the container's UTC creation time, with `capture_date_basis` set to `utc`.

Extraction SHALL record `camera-exif` when the original's metadata supplies the date. When the metadata states no capture day, extraction SHALL use the day and any time from a `capture-date-name-formats` entry that denotes capture, under `file-name`. A name with no matching capture format, an impossible date, or a year outside 1990 through next year SHALL supply no capture date.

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

### Requirement: Search filters by capture date and by place

A search SHALL accept the capture date as a structured filter (`page.capture_date`) with the existing ordered operators on ISO dates. It SHALL accept a geographic bounding box as a pair of ordered numeric filters on `page.capture_lat` and `page.capture_lon`. A box that crosses the antimeridian SHALL be expressed as two longitude ranges joined by `$or`. A filtered search SHALL use an index, and its cost SHALL NOT grow with the number of media files outside the filter.

#### Scenario: A summer window

- **WHEN** a search filters the capture date between 2012-06-01 and 2012-08-31
- **THEN** results include the photos whose recorded local date falls in that window, with or without an offset

### Requirement: A location is withheld from a caller who may not download the original

A caller who fails an original's download check SHALL see that original's position as absent on every surface, including:

- page reads, excerpts and exports;
- lexical and vector text;
- every filter, including generic frontmatter-pointer filters and `$exists`.

The release check SHALL be evaluated per original, from the original that the page is bound to. A location filter SHALL match only originals that the caller passes the release check for. The UTC offset of the capture time is not a position and is not withheld.

#### Scenario: A reader without original access

- **WHEN** a caller who may read a photo's page but not download its original reads that page
- **THEN** the page shows the capture date and camera but no position

#### Scenario: Raw text that cannot be shown without its position

- **WHEN** that caller reads a sidecar's raw text, and removing the position fields leaves a position in it or the frontmatter does not parse
- **THEN** the raw text is withheld whole, and no position appears on any surface

#### Scenario: A probing filter

- **WHEN** that caller searches with a latitude range, or a frontmatter-pointer filter on the position, that the photo's position would satisfy
- **THEN** the photo does not match, exactly as if it had no position

### Requirement: An owner operation adds capture metadata to existing sidecars without changing their text

The operation SHALL run only when the owner starts it through `maintain_memory`, on the maintenance job ledger. Its preview SHALL give a `plan_id`. The write SHALL require that plan and a reason and SHALL change only the capture block. It SHALL preserve extracted text, owner notes and prior-extraction pages byte for byte and write pages held in the page store through that store. It SHALL count and skip a sidecar the boundary guard cannot classify or an original whose bytes are off the volume. It SHALL leave a page unchanged when no file, name or match supplies capture facts. A weaker source SHALL never replace a stronger date.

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

### Requirement: A capture date records its source

A sidecar with an evidence date SHALL record its `capture-date-sources` registry key in `capture_date_source`. The registry SHALL declare each key's class, `evidence` or `fallback`. The evidence order is `camera-exif`, `matched-original` and `file-name`. The saved-day fallback uses its own stored field. The vault-entry fallback SHALL be derived, and file modification time SHALL supply no date.

#### Scenario: A camera date outranks a matched date

- **WHEN** the original of a sidecar with a `matched-original` date later states a camera capture day or time
- **THEN** the sidecar records the original's date with `camera-exif`

#### Scenario: Dates on older sidecars

- **WHEN** a sidecar records a capture date without a source
- **THEN** it reads as `camera-exif`

### Requirement: A recovered date survives re-extraction

A `matched-original` date SHALL record `capture_date_matched_from`, a page id or a path relative to the owner's folder of originals. It SHALL survive re-extraction and plain backfill unless the original states evidence of higher precedence.

#### Scenario: A recovered date survives a re-read

- **WHEN** re-extraction reads a matched copy with no original date
- **THEN** the copy keeps the recovered date, source and origin

### Requirement: Recovery accepts only a unique match

The owner operation SHALL accept `recover` for an image with no original date. A match SHALL use the nearest original within the distance limit and require aspect ratio agreement and a finer-scale check. Every original with a different time SHALL be at least the match margin farther. A match copies the camera timestamp and clock basis. A refusal SHALL supply no matched date. Independent file or name facts SHALL still apply.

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

### Requirement: The owner's folder of originals is read-only and personal-server only

The operation SHALL accept `originals_root`, an absolute folder outside the vault whose camera-dated images join the originals, and it implies `recover`. It SHALL NOT write, move or copy anything under that folder. Evermatter Cloud SHALL refuse it with `ORIGINALS_ROOT_UNAVAILABLE` before it reads anything.

#### Scenario: An original in the owner's folder

- **WHEN** `originals_root` holds the camera-dated original of a copy that the vault lacks
- **THEN** the copy records the original's time, the source `matched-original` and the original's path relative to `originals_root`
- **AND** no file under `originals_root` is changed

#### Scenario: Evermatter Cloud refuses the folder

- **WHEN** the operation runs on Evermatter Cloud with `originals_root`
- **THEN** it fails with `ORIGINALS_ROOT_UNAVAILABLE` before it reads anything

### Requirement: The recovery preview reports what it will date

The preview SHALL report `dated_by_source` and `undated` counts for classified pages after the plan applies, with skips separate. It SHALL show each `unmatched` reason and count, plus bounded `unmatched_listed` and `matched_listed` rows. Each planned receipt row SHALL show its source, day or time, any match origin and any saved day. The `plan_id` SHALL bind `recover` and `originals_root` to one recovery.

#### Scenario: A preview before the write

- **WHEN** the owner previews a recovery on a vault with one matchable copy and one unrelated image
- **THEN** `dated_by_source` counts the matched date and `unmatched` counts the unrelated image under its reason
- **AND** `matched_listed` names the copy with the matched time and the original it came from
- **AND** no sidecar changes until the write names the `plan_id`

#### Scenario: A preview includes saved days

- **WHEN** the owner previews a recovery
- **THEN** the counts describe the evidence and saved days after the plan applies
- **AND** `undated` counts classified photos and videos with neither an evidence day nor a saved day
- **AND** the preview reports skipped pages separately
- **AND** the planned matches list their time and origin

### Requirement: Upload says when an image arrives without camera metadata

The upload receipt of a JPEG or HEIC photo that carries no camera metadata and whose name states no capture time SHALL warn that the client sent a copy without it, and that the original file from disk keeps it. The warning SHALL name the routes that carry the full bytes. An image whose metadata cannot be judged, and an image of another format, SHALL NOT receive the warning.

#### Scenario: A chat attachment

- **WHEN** a client uploads a re-encoded JPEG with no EXIF block and a name that states no time
- **THEN** the receipt carries the warning

#### Scenario: A screenshot

- **WHEN** a client uploads a PNG diagram that never carried camera metadata
- **THEN** the receipt carries no such warning

### Requirement: A photo or video with no evidence date answers a date search under a fallback day

When an image or video sidecar has no evidence date, search SHALL use its stored `capture_saved_date` under `saved-date`. If neither field is present, search SHALL derive the day from `captured` under `source-date` without storing it. The selected day and source SHALL answer the indexed filters `page.capture_date` and `page.capture_date_source`. Scene frames and part pages get neither fallback. Search hits SHALL expose `capture_date_source`.

#### Scenario: A filed scan in a date window

- **WHEN** a search filters for the day a scan was filed and the scan has neither an evidence day nor a registered saved day
- **THEN** the scan is a result and its source reads `source-date`

#### Scenario: Evidence only

- **WHEN** the same search also requires `page.capture_date_source` to be `camera-exif`
- **THEN** the scan is not a result

#### Scenario: Saving and filing happen on different days

- **WHEN** an undated picture has a registered saved day earlier than the day it enters the vault
- **THEN** an indexed filter on the saved day and `saved-date` finds the picture

### Requirement: A registered save day is separate from the capture date

Ingest, re-extraction and owner recovery SHALL record the day in a registered save or send name as `capture_saved_date`. The save day SHALL leave the capture date and capture time unset when the original has no evidence date. Recovery SHALL include the saved day and its source in the plan-bound preview.

#### Scenario: An original time and a send stamp

- **WHEN** the original states a capture time and its name states a send day
- **THEN** the sidecar retains both, and date search uses the capture day with its evidence source
