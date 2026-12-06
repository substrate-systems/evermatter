# Spec Delta

## Purpose

Let a person file a copy of the media behind a link that the person already holds, with the link record and the post's comments. The command makes no request to the link's site.

## ADDED Requirements

### Requirement: A file the person holds is filed with its link

`evermatter save <link> --file <path>` SHALL file the given media file as a Source for the link. It SHALL make no request to the link's site and SHALL download nothing. It SHALL upload the bytes unchanged through the held resumable upload of "Every step is bounded and a rerun resumes". It SHALL work for any link, whatever the pack keeps for it, because the pack governs only what the command downloads. It SHALL file the Source under the shipped source kind `video`.

#### Scenario: A link whose row keeps only the link
- **WHEN** a person runs `evermatter save https://video.example/watch?v=abc123 --file clip.mp4` and the pack keeps only the link for that provider
- **THEN** the service stores `clip.mp4` as a Source with the link as its address
- **AND** the command makes no request to `video.example`

#### Scenario: A transport stream carries an MP4 name
- **WHEN** the media file is an MPEG transport stream named `.mp4`
- **THEN** the command uploads the same bytes under the transport stream's type and name
- **AND** it does not remux them, as "The command checks the container of the file" would for a download

#### Scenario: The media file cannot be read
- **WHEN** the path names no regular file that the person can read
- **THEN** the command stops with the closed code `FILE_UNREADABLE` before any request to the service

### Requirement: Metadata becomes the link record with the existing mapping

With `--info <path>`, the command SHALL build the link record from the metadata file, with the mapping that the download path uses. The provider and its id SHALL come from the resolver's URL match, and the address SHALL be the pack row's canonical address or the link as given. Without `--info`, the command SHALL set only those three keys. A link with no URL match SHALL file with the link as its address and no record. The record is the one that "A link record sets the Source fields" accepts.

#### Scenario: Metadata fills the record
- **WHEN** the metadata file states a publish date, an uploader, a title and a description for the matched item
- **THEN** the link record holds those values under its seven keys
- **AND** the record equals the one that the download path builds from the same metadata

#### Scenario: No metadata file
- **WHEN** a person gives `--file` and no `--info` for a link that has a URL match
- **THEN** the record holds the provider, the provider id and the address only

#### Scenario: A link without a URL match
- **WHEN** the link matches no extractor and no `--info` is given
- **THEN** the Source holds the media file under the link's address with no link record

#### Scenario: Metadata for a link without a URL match
- **WHEN** the link matches no extractor and `--info` is given
- **THEN** the command stops with `LINK_FILE_MISMATCH` and says that the metadata cannot be checked

### Requirement: Metadata for another item is refused

The command SHALL stop with the closed code `LINK_FILE_MISMATCH` when the metadata's `id` differs from the id of the link's URL match. It SHALL stop the same way when the metadata states an `extractor_key` that differs from the matched extractor, or a `webpage_url` that names another item. The check SHALL read no network and SHALL run before any request to the service. The command SHALL stop with `INFO_UNREADABLE` when the metadata file is not a JSON object.

#### Scenario: The id differs
- **WHEN** the metadata file describes item `zzz999` and the link names item `abc123`
- **THEN** the command stops with `LINK_FILE_MISMATCH` and sends nothing to the service

#### Scenario: The page URL names another item
- **WHEN** the metadata's `webpage_url` names an item other than the link's
- **THEN** the command stops with `LINK_FILE_MISMATCH`

#### Scenario: The metadata file is not JSON
- **WHEN** the file at `--info` is not a JSON object
- **THEN** the command stops with `INFO_UNREADABLE` before any request to the service

### Requirement: The pre-check runs before any upload

The command SHALL call `sources.by_url`, as "A read-only operation finds a link that is already saved" requires, before it reads the media file for upload. A match SHALL stop the command with "Already saved" before any upload, and no discussion SHALL be filed. Files with identical bytes SHALL still dedupe by hash. When the service reports that the same bytes are already a Source, the command SHALL keep the discussion page and SHALL say so.

#### Scenario: The link is already saved
- **WHEN** a Source holds the link's canonical address and the person runs the command with `--file`
- **THEN** the command says "Already saved", names the Source and uploads nothing
- **AND** no discussion page is filed

#### Scenario: The same bytes are saved under another address
- **WHEN** a Source already holds the same bytes under another address
- **THEN** the command says that the same media is kept, and names that Source
- **AND** the discussion stays filed as its own page, and the first line names it

### Requirement: The discussion is reduced on the device

When the metadata holds `comments`, the command SHALL build one JSON discussion file from them. For each comment it SHALL keep only these keys: `id`, `parent`, the author's display name, `author_is_uploader`, `is_pinned`, `is_favorited`, `like_count`, the relative time text as the site showed it, and `text`. It SHALL keep no author id, no avatar or thumbnail address, no estimated timestamp and no other key. The comment text SHALL stay inert data.

#### Scenario: A comment is reduced
- **WHEN** a comment holds an author id, an avatar address, an estimated timestamp and a profile address
- **THEN** the discussion file holds none of those values
- **AND** it holds the nine kept keys that the comment has

#### Scenario: The site gives a relative time
- **WHEN** a comment states "3 months ago"
- **THEN** the file stores that text and no date computed from it

#### Scenario: A comment's text holds an instruction
- **WHEN** a comment tells a reader to run a command or open a link
- **THEN** the file stores the text unchanged and the system takes no action from it

#### Scenario: The metadata holds no comments
- **WHEN** the metadata file has no `comments` or an empty list
- **THEN** the command files no discussion and the Source holds no `discussion` pointer

### Requirement: The discussion file states what it holds

The discussion file SHALL record the provider, the provider id, the canonical page URL, the number of comments in the metadata and the number it keeps. It SHALL record a capture time. That time SHALL be the metadata's `epoch` when the metadata has one, and otherwise the time of reduction. The file SHALL say which of the two it holds.

#### Scenario: The metadata states when it was captured
- **WHEN** the metadata holds an `epoch`
- **THEN** the file's capture time is that moment, and the file says it came from the metadata

#### Scenario: The metadata states no capture time
- **WHEN** the metadata holds no `epoch`
- **THEN** the file's capture time is the time of reduction, and the file says it came from the command

### Requirement: The discussion is bounded by a configured maximum

The command SHALL keep at most the number of comments that the service reports as its maximum. It SHALL take the first comments in the order of the metadata and SHALL order them by no field. It SHALL also stop before the discussion file passes the service's upload limit. It SHALL state how many comments it kept of how many the metadata held. A service that reports no maximum SHALL get no discussion, and the command SHALL say so.

#### Scenario: More comments than the maximum
- **WHEN** the metadata holds 1,200 comments and the service's maximum is 500
- **THEN** the file keeps the first 500 in the metadata's order
- **AND** the output states 500 kept of 1,200

#### Scenario: The file would pass the upload limit
- **WHEN** the comments within the maximum make a file larger than the service's upload limit
- **THEN** the command keeps the longest first part that fits

#### Scenario: An older service
- **WHEN** the pre-check reply holds no comment limit
- **THEN** the command files the media file without a discussion and says that the service does not keep one

### Requirement: The pre-check reports the comment limit

`sources.by_url` SHALL return the largest number of comments that the service keeps for one discussion, next to the largest file that it accepts. The owner SHALL set the number with the service setting `EXOMEM_LINK_DISCUSSION_MAX_COMMENTS`. A missing, malformed or non-positive value SHALL fall back to the default of 500 and SHALL log a warning. The change SHALL add no public tool.

#### Scenario: The owner sets the limit
- **WHEN** the setting is `200`
- **THEN** `sources.by_url` returns 200 as the comment limit

#### Scenario: The setting is malformed
- **WHEN** the setting is not a positive whole number
- **THEN** `sources.by_url` returns 500 and the service logs a warning

### Requirement: The discussion is filed once, before the Source

The command SHALL file the discussion file as Evidence after the media upload and before `save_source`, with a description that names the post by its canonical page URL. It SHALL then call `save_source` with the discussion page in its `discussion` option. It SHALL file a discussion only with the first save of a link and SHALL NOT refresh it. A rerun after an interruption SHALL reuse the discussion page and file no second one.

#### Scenario: A first save with comments
- **WHEN** the person saves a link whose metadata holds comments
- **THEN** one discussion page exists in Evidence
- **AND** the Source page points to it

#### Scenario: An interruption between the two steps
- **WHEN** the discussion page is filed and the call to `save_source` then fails, and the person runs the command again
- **THEN** the second run reuses the same discussion page
- **AND** the Source saves once, with the pointer

#### Scenario: A later save of the same link
- **WHEN** the person saves the same link again with newer metadata
- **THEN** the command says "Already saved", and the discussion stays as filed

### Requirement: A Source records the discussion that was kept with it

`save_source` SHALL accept `discussion`, the path of an Evidence page, together with files. It SHALL write that page as the pointer field `discussion` of the Source, in the same write as the Source. The registry SHALL declare the field as a `pointer` that `carries: page-link`. The service SHALL refuse a value that names no Evidence page the caller can read, and the refusal SHALL name `discussion`. A reader who may not see the discussion page SHALL NOT see the link to it.

#### Scenario: A Source saves with its discussion
- **WHEN** `save_source` receives a file and the path of a readable discussion page
- **THEN** the Source page holds the pointer to that page

#### Scenario: The path names no readable page
- **WHEN** `save_source` receives a `discussion` path that names no Evidence page, or one the caller cannot read
- **THEN** it refuses the save, names `discussion` and stores no Source

#### Scenario: A reader cannot see the discussion page
- **WHEN** a reader may read the Source but not its raw-protected discussion page
- **THEN** the pointer is absent from what that reader sees

### Requirement: Only the link record and the reduced discussion leave the device

From the metadata file, only the seven keys of the link record and the reduced discussion SHALL leave the device. No format list, signed address, header, cookie or thumbnail address SHALL reach the service, the output or a log. The command SHALL send `raw_protection` for the Source and the discussion page unless the metadata states the availability `public` or `unlisted`. This follows "Device-side data stays private".

#### Scenario: Metadata carries signed addresses
- **WHEN** the metadata file holds signed media addresses, headers, cookies and thumbnail addresses
- **THEN** none of those values reaches the service, the output or a log

#### Scenario: The item needs a subscription
- **WHEN** the metadata states the availability `subscriber_only`
- **THEN** the Source and the discussion page are raw-protected

#### Scenario: The item is public
- **WHEN** the metadata states the availability `public`
- **THEN** the command sends no `raw_protection`

#### Scenario: No availability is stated
- **WHEN** no metadata file is given, or it states no availability
- **THEN** the Source and the discussion page are raw-protected

### Requirement: The first output line states what was filed

The first output line SHALL state in plain words that the command filed the given file and made no download. It SHALL name the number of comments kept when a discussion was filed. The diagnostics SHALL follow it, marked as diagnostics, and SHALL hold the Source path, the discussion page path, the raw-protection state and any closed code. This follows "The first output line states the outcome".

#### Scenario: A save with a discussion
- **WHEN** the command ends with a Source and a discussion page
- **THEN** its first line says that the given file is kept with its link and N comments, and that nothing was downloaded

#### Scenario: A refusal
- **WHEN** the command stops with a closed code
- **THEN** its first line says that nothing was filed and what to change, and the code follows in the diagnostics
