# link-capture Specification

## Purpose

Let a person save the media behind a link, with its provider link, publish date and a transcript. The fetch runs on the person's own device.

## Requirements

### Requirement: Links are fetched on the person's device

`evermatter save <link>` SHALL resolve and download the media on the machine that runs it. It SHALL read a browser login only through the resolver's own cookie option on that machine. No cookie, token for the link's site or signed media address SHALL reach the service. The service SHALL NOT fetch a link for a caller. The command SHALL ship as the optional extra `evermatter[link]` and SHALL leave every other command unchanged when the extra is absent.

#### Scenario: A paid video post is saved with the person's login
- **WHEN** a person runs `evermatter save <link> --browser <name>` for a video that needs their login
- **THEN** the device downloads the video using that browser's login
- **AND** the service receives the file, the link record and the person's note, and no cookie

#### Scenario: The extra is not installed
- **WHEN** a person runs `evermatter save` without the `link` extra
- **THEN** the command names the extra to install and changes nothing

#### Scenario: The browser's cookie store is locked
- **WHEN** the browser's cookie store is locked or encrypted
- **THEN** the command stops with the closed code `COOKIES_UNREADABLE` and downloads nothing

### Requirement: The fetch stays within the extractor of the URL the person gave

The command SHALL resolve with `process=False` and SHALL check the `ie_key` of any url result before it follows that result. It SHALL refuse a playlist and a result from another extractor. Manifests and segments of the same extractor are allowed. A refusal SHALL name a closed code and the change that fixes it.

#### Scenario: A post embeds another player
- **WHEN** the resolver returns a url result from an embedded player with another extractor
- **THEN** the command saves nothing and says that the link led to another provider

#### Scenario: A manifest lists segments
- **WHEN** the resolver returns a manifest and segments of the link's own extractor
- **THEN** the command follows them

#### Scenario: The link is a playlist
- **WHEN** the person gives a playlist link
- **THEN** the command refuses it before any download

### Requirement: The command signs in once and the person can sign out

The command SHALL connect to a personal service as an OAuth MCP client. `--service <mcp-url>` SHALL default to the URL in the agent client's Evermatter registration. The command SHALL request `exomem:read` and `exomem:write`, the narrowest scopes that allow the pre-check, the upload and the save. It SHALL keep its token in a file with mode 0600. `evermatter auth sign-out` SHALL revoke the token at the service and delete the file.

#### Scenario: A second save needs no sign-in
- **WHEN** a person runs the command twice against the same service
- **THEN** the second run reuses the saved token and opens no browser

#### Scenario: A person signs out
- **WHEN** the person runs `evermatter auth sign-out`
- **THEN** the token file is gone and the service refuses the old token

### Requirement: A link record sets the Source fields

`save_source` SHALL accept a `link` record with seven fixed keys: the provider's extractor key, provider id, canonical page URL, publish date, uploader, title and description. The service SHALL validate the record and refuse a key outside that set. It SHALL write `url` as the canonical page URL and write the provenance fields. `captured` SHALL stay the save date. `save_source` SHALL accept files together with the record.

#### Scenario: A video saves with its provider fields
- **WHEN** `save_source` receives a file and a valid link record
- **THEN** the Source keeps the original and carries the provider key, provider id, publish date and uploader
- **AND** its `url` is the canonical page URL and its `captured` is the save date

#### Scenario: A record has an unknown key
- **WHEN** `save_source` receives a link record with a key outside the seven
- **THEN** it refuses the save and names the key

### Requirement: The post description is inert body text

The service SHALL write the link record's description into the Source body as inert text, up to the service's text-content limit. It SHALL NOT read the text as an instruction and SHALL NOT follow a link in it. It SHALL refuse a longer description. `save_source` SHALL keep refusing `content` together with `files`.

#### Scenario: A description contains an instruction
- **WHEN** a post's description tells a reader to run a command or open a link
- **THEN** the Source stores the text unchanged and the system takes no action from it

#### Scenario: A description is over the limit
- **WHEN** a description exceeds the text-content limit
- **THEN** `save_source` refuses the record and names `description`
- **AND** the command leaves the description out and says so

### Requirement: The provider pack holds the policy and the command applies it

The shipped pack `link-providers` SHALL hold one row for each provider, with the closed attributes `extractor` and `keeps` (`original` or `link`). Exactly one row SHALL set `fallback: true`. The command SHALL read the pack and branch on these attributes, never on a row key. The service SHALL NOT take a policy decision from the pack.

#### Scenario: The pack has two fallback rows
- **WHEN** the registry loads a pack with two rows that set `fallback: true`
- **THEN** the registry refuses the pack

### Requirement: A link that keeps only the link saves a note

A row that keeps `link`, or a link with no row, SHALL save a text Source. The Source holds the given URL and the person's note. It needs no download and no network resolve.

#### Scenario: A link with no row uses the fallback
- **WHEN** the resolver's URL match names an extractor with no row
- **THEN** the command saves the link and the person's note only, and makes no network request to resolve it

### Requirement: The publisher's caption track becomes the transcript

When the resolver reports the publisher's caption track (`subtitles`), the command SHALL convert it to timed lines. The format SHALL be the one that the media worker writes for speech output. It SHALL NOT use automatic captions. It SHALL supply the lines as a transcription of at most 100,000 characters and SHALL NOT truncate them. A Source with no supplied transcript SHALL keep `extracted_by: pending`.

#### Scenario: The publisher supplied captions
- **WHEN** the resolver reports a caption track within the limit
- **THEN** the Source holds the timed lines as its transcript with `extracted_by: client-transcription`

#### Scenario: Captions are over the limit
- **WHEN** the converted caption text exceeds 100,000 characters
- **THEN** the command supplies no transcript, the Source stays `pending`, and the media worker transcribes it

#### Scenario: Only automatic captions exist
- **WHEN** the resolver reports only automatic captions
- **THEN** the command supplies no transcript and the outcome says that transcription is still running

### Requirement: A file Source takes a supplied transcript

`save_source` SHALL accept supplied transcriptions for file Sources and validate them as Evidence does. It SHALL store an accepted transcription with `extracted_by: client-transcription`.

#### Scenario: A supplied transcript is stored
- **WHEN** `save_source` receives a file and a valid transcription for it
- **THEN** the Source holds the text with `extracted_by: client-transcription`

### Requirement: A read-only operation finds a link that is already saved

`inspect_memory` SHALL offer one read-only operation, `sources.by_url`. It SHALL return the Sources that the caller may see for a canonical URL, at most five, including raw-protected Sources for the owner. It SHALL also return the largest file that the service accepts. It SHALL add no public tool. The command SHALL call it before any download, and a match SHALL stop the command with "already saved". Identical bytes SHALL still dedupe by hash. A matching URL SHALL NOT make two Sources duplicates.

#### Scenario: A rerun finds the earlier save
- **WHEN** a person saves a link that an owner-only Source already holds under its canonical URL
- **THEN** the command says "already saved", names the Source and downloads nothing

#### Scenario: A caller may not read the earlier save
- **WHEN** a caller without access to raw-protected pages runs the operation
- **THEN** the owner-only match is not disclosed

### Requirement: Every step is bounded and a rerun resumes

The resolve step SHALL time out at 60 seconds. A download SHALL abort when its rate stays below 256 KiB/s after a grace period. A rerun SHALL resume a download from its partial file and an upload from its resumable session. It SHALL resume a refused save from its held handle for one hour.

#### Scenario: An upload is interrupted
- **WHEN** the connection drops during a resumable upload and the person runs the command again
- **THEN** the upload continues from the acknowledged offset and the Source saves once

#### Scenario: A download stalls
- **WHEN** a download stays below 256 KiB/s after the grace period
- **THEN** the command aborts it with a closed code and keeps the partial file for a rerun

### Requirement: The command keeps the download under the service's cap

The command SHALL pick a single-file format that needs no merge. It SHALL estimate the size from bitrate times duration, with a margin, and skip a format over the cap. It SHALL also count the bytes of the download and stop it when it passes the cap.

#### Scenario: A download passes the cap
- **WHEN** a download passes the service's cap although its estimate fitted
- **THEN** the command stops the download, deletes the partial file and saves nothing

### Requirement: The command checks the container of the file

The command SHALL check the container of the downloaded file. It SHALL remux an MPEG transport stream to MP4 without re-encoding, even when the file name ends in `.mp4`. When the remux fails, it SHALL store the bytes under their true type. It SHALL NOT need ffmpeg.

#### Scenario: A stream arrives with an MP4 name
- **WHEN** the downloaded bytes are an MPEG transport stream named `.mp4`
- **THEN** the command remuxes it to MP4 and saves the MP4

#### Scenario: The remux fails
- **WHEN** the remux fails
- **THEN** the command saves the original bytes under the transport stream's type

### Requirement: Device-side data stays private

The command SHALL write downloads only to a user cache directory (mode 0700, files 0600) and delete them after a verified receipt. It SHALL write no resolver log and no info file. Only the link record's keys and the caption transcript SHALL leave the device from the resolver's data. It SHALL map resolver errors to closed codes and SHALL NOT print a signed address. It SHALL send `raw_protection` for a save that used a browser login.

#### Scenario: A resolver error embeds a signed address
- **WHEN** the resolver fails with a message that contains a signed media address
- **THEN** the output, the logs and the service hold a closed code and no part of that address

#### Scenario: A login save is owner-only
- **WHEN** a save used a browser login
- **THEN** the Source and its original are raw-protected

#### Scenario: A save completes
- **WHEN** the service confirms the Source
- **THEN** the cached download is deleted

### Requirement: The first output line states the outcome

The first output line of the command SHALL state the outcome in words that a person or an agent can repeat. Diagnostics SHALL follow it and SHALL be marked as diagnostics.

#### Scenario: A save completes
- **WHEN** the command ends with a stored Source
- **THEN** its first output line says what was kept
