# link-capture Specification

## Purpose

Let a person save the media behind a link, with its provider link, publish date and a transcript. The fetch runs on the person's own device. A person who already holds the file saves it with the post's comments and no request to the link's site.

## Requirements

### Requirement: Links are fetched on the person's device

`evermatter save <link>` SHALL resolve and download the media on the machine that runs it, unless given `--file`. It SHALL read a browser login only through the resolver's own cookie option on that machine. No cookie, token for the link's site or signed media address SHALL reach the service. The command SHALL NOT ask the service to fetch the link. The command SHALL ship as the optional extra `evermatter[link]` and SHALL leave every other command unchanged when the extra is absent.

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

#### Scenario: The person gives a file
- **WHEN** a person runs `evermatter save <link> --file <path>`
- **THEN** the command resolves and downloads nothing and makes no request to the link's site
- **AND** the service receives the file, the link record and the person's note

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

Without `--file`, a row that keeps `link`, or a link with no row, SHALL save a text Source. The Source holds the given URL and the person's note. It needs no download and no network resolve.

#### Scenario: A link with no row uses the fallback
- **WHEN** the resolver's URL match names an extractor with no row
- **THEN** the command saves the link and the person's note only, and makes no network request to resolve it

#### Scenario: The person gives a file for such a link
- **WHEN** the person gives `--file` for a link whose row keeps only the link
- **THEN** the command files that file, not a text Source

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

`inspect_memory` SHALL offer one read-only operation, `sources.by_url`. It SHALL return the Sources that the caller may see for a canonical URL, at most five, including the owner's raw-protected ones, and the largest accepted file. It SHALL add no public tool. The command SHALL call it before any download. Without `--file`, only a Source that holds the content SHALL stop it with "already saved". Identical bytes SHALL dedupe by hash. A matching URL SHALL NOT make two Sources duplicates.

#### Scenario: A rerun finds the earlier save
- **WHEN** a person saves a link that an owner-only Source already holds under its canonical URL
- **THEN** the command says "already saved", names the Source and downloads nothing

#### Scenario: A caller may not read the earlier save
- **WHEN** a caller without access to raw-protected pages runs the operation
- **THEN** the owner-only match is not disclosed

#### Scenario: A raw-protected capture of known bytes
- **WHEN** a Source keeps the same bytes and the new capture is raw-protected
- **THEN** the service does not dedupe it by hash and stores its own copy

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

Without `--file`, the command SHALL check the container of the downloaded file. It SHALL remux an MPEG transport stream to MP4 without re-encoding, even when the file name ends in `.mp4`. When the remux fails, it SHALL store the bytes under their true type. It SHALL NOT need ffmpeg. With `--file`, it SHALL only detect a transport stream and upload the bytes unchanged under the true type, and SHALL remux nothing.

#### Scenario: A stream arrives with an MP4 name
- **WHEN** the downloaded bytes are an MPEG transport stream named `.mp4`
- **THEN** the command remuxes it to MP4 and saves the MP4

#### Scenario: The remux fails
- **WHEN** the remux fails
- **THEN** the command saves the original bytes under the transport stream's type

#### Scenario: The person's own file is a transport stream
- **WHEN** the file given with `--file` is a transport stream named `.mp4`
- **THEN** the command uploads the same bytes under the transport stream's type and name, and remuxes nothing

### Requirement: Device-side data stays private

The command SHALL write downloads only to a user cache directory (mode 0700, files 0600) and delete them after a verified receipt. It SHALL write no resolver log and no info file. Only the link record's keys and the caption transcript SHALL leave the device from the resolver's data. With `--file`, the reduced discussion leaves too. It SHALL map resolver errors to closed codes and SHALL NOT print a signed address. It SHALL send `raw_protection` for a save that used a browser login.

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

### Requirement: A file the person holds is filed with its link

`evermatter save <link> --file <path>` SHALL file the given media file as a Source for the link. It SHALL make no request to the link's site and SHALL download nothing. It SHALL upload the bytes unchanged through the held resumable upload. It SHALL work for any link, whatever the pack keeps for it, because the pack governs only what the command downloads. It SHALL need the `[link]` extra for the URL matcher, and without it SHALL stop with `EXTRA_MISSING`.

#### Scenario: A link whose row keeps only the link
- **WHEN** a person runs `evermatter save https://video.example/watch?v=abc123 --file clip.mp4 --kind video` and the pack keeps only the link for that provider
- **THEN** the service stores `clip.mp4` as a Source with the link as its address
- **AND** the command makes no request to `video.example`

#### Scenario: The media file cannot be read
- **WHEN** the path names no regular file that the person can read
- **THEN** the command stops with the closed code `FILE_UNREADABLE` before any request to the service

#### Scenario: The media file is over the upload limit
- **WHEN** the media file is larger than the limit that the pre-check reports
- **THEN** the command stops with `TOO_LARGE` before it uploads a byte, and files no discussion

#### Scenario: The link extra is missing
- **WHEN** the `[link]` extra is not installed
- **THEN** the command stops with `EXTRA_MISSING` and names the install

### Requirement: The source kind comes from the agent or the matched row

`--file` SHALL accept `--kind <slug>` and SHALL file the Source under it. Without `--kind`, the kind SHALL be the `source_kind` of the pack row that the link's extractor matches. The fallback row SHALL give no default, because its kind suits a saved note. When no kind results, the command SHALL stop with `KIND_REQUIRED`, which names `--kind`, before any request. The command SHALL hold no kind of its own.

#### Scenario: The matched row names a kind
- **WHEN** the link matches a row that names a `source_kind` and the person gives no `--kind`
- **THEN** the Source is filed under that kind

#### Scenario: The agent names the kind
- **WHEN** the person gives `--kind video` for a link that matches a row with another kind
- **THEN** the Source is filed under `video`

#### Scenario: No row names a kind
- **WHEN** the link matches no row or only the fallback row, and the person gives no `--kind`
- **THEN** the command stops with `KIND_REQUIRED` and names `--kind`
- **AND** it sends nothing to the service

### Requirement: Metadata becomes the link record with the existing mapping

With `--info <path>`, the command SHALL build the link record from the metadata file, with the download path's mapping. The provider SHALL be the matched extractor's key. The provider id SHALL be the id in the resolver's URL match, else the metadata's `id` where the requirement on an extractor with no id allows. The address SHALL be the matched row's canonical address, else the metadata's checked `webpage_url`, else the link as given. Without `--info`, it SHALL set only those three keys.

#### Scenario: Metadata fills the record
- **WHEN** an invented processed metadata file states a publish date, an uploader, a title, a description and a `webpage_url` for the matched item
- **THEN** the link record holds those values under its seven keys

#### Scenario: No metadata file
- **WHEN** a person gives `--file` and no `--info` for a link that has a URL match
- **THEN** the record holds the provider, the provider id and the address only

#### Scenario: A link without a URL match
- **WHEN** the link matches no extractor and no `--info` is given
- **THEN** the Source holds the media file under the link's address with no link record

### Requirement: A link to one item inside a playlist is refused with the item's own address

The command SHALL never record a playlist's id as the item's. When the matched extractor does not declare the link a single item, and the link without one of its query parameters is an address that an extractor declares a single item, the command SHALL stop with `PLAYLIST_REFUSED` before any request to the service and name that address as the link to give. A link that the matched extractor declares a playlist SHALL stop with `PLAYLIST_REFUSED`.

#### Scenario: One clip inside a playlist
- **WHEN** the link is `https://video.example/watch?v=abc123&list=PL1` and the extractor that matches it may return a playlist
- **THEN** the command stops with `PLAYLIST_REFUSED` and makes no request to the service
- **AND** the message names `https://video.example/watch?v=abc123` as the link to give

### Requirement: Spellings of one item share an address only with a row address or checked metadata

Two links to one item SHALL file under one address when the matched row names a canonical address, or when each comes with metadata whose checked `webpage_url` names the item. A link that comes with neither SHALL be stored as given, with any share token in it.

#### Scenario: Two links to one item
- **WHEN** a person files `https://video.example/s/abc123?share=tok1` and another files `https://video.example/watch?v=abc123`, and both metadata files state `webpage_url` `https://video.example/watch?v=abc123`
- **THEN** both Sources hold the address `https://video.example/watch?v=abc123`
- **AND** no share token is stored

#### Scenario: No metadata and no row address
- **WHEN** a person files `https://video.example/s/abc123?share=tok1` with no `--info` and the matched row names no canonical address
- **THEN** the Source holds that link as given

### Requirement: Metadata ties to the link by its page address first

When the link's URL match yields an id, the metadata SHALL tie to the link when its `webpage_url` is an address that the matched extractor accepts and that yields the link's id. The command SHALL then compare neither its `id` nor its `extractor_key`. Otherwise the metadata SHALL tie when its `id` or `display_id` equals the link's id and its `extractor_key` is the matched extractor's or absent.

#### Scenario: The id names the media and the page names the post
- **WHEN** the link is `https://posts.example/p/100000000000000001`, and the metadata states `id` `100000000000000002` and that link as its `webpage_url`
- **THEN** the file ties to the link, whatever `extractor_key` it states
- **AND** the record's provider id is `100000000000000001`

#### Scenario: The display id names the post
- **WHEN** the link is `https://posts.example/p/100000000000000001`, and the metadata states `id` `100000000000000002`, `display_id` `100000000000000001`, the matched extractor's key and no `webpage_url`
- **THEN** the file ties to the link, and the record's provider id is `100000000000000001`

### Requirement: Metadata for another item is refused

The command SHALL stop with `LINK_FILE_MISMATCH` when the metadata's `webpage_url` yields another id of the matched extractor, or when the file states an `id` or `display_id` and nothing ties it to the link. The check SHALL read no network and run before any request to the service. The message SHALL name the fix: the metadata file written for this link, or the post's full address. It SHALL stop with `INFO_UNREADABLE` when the file is not a JSON object.

#### Scenario: The id differs
- **WHEN** the metadata file states `id` `zzz999` and no `webpage_url`, and the link names item `abc123`
- **THEN** the command stops with `LINK_FILE_MISMATCH` and sends nothing to the service
- **AND** the message names the metadata file written for this link, or the post's full address, as the fix

#### Scenario: A short share link
- **WHEN** the link is `https://short.example/Zk9xQ`, whose own id is a token, and the metadata describes item `abc123`
- **THEN** the command stops with `LINK_FILE_MISMATCH` and sends nothing to the service
- **AND** the message names the post's full address as the fix, and the person runs the command again with it

#### Scenario: The page URL names another item
- **WHEN** the metadata's `webpage_url` names an item other than the link's
- **THEN** the command stops with `LINK_FILE_MISMATCH`

#### Scenario: The same id at another provider
- **WHEN** the metadata states the link's id with another `extractor_key` and no page address of the link's provider
- **THEN** the command stops with `LINK_FILE_MISMATCH`

#### Scenario: Metadata for a link without a URL match
- **WHEN** the link matches no extractor and `--info` is given
- **THEN** the command stops with `LINK_FILE_MISMATCH` and says that the metadata cannot be checked

#### Scenario: The metadata file is not JSON
- **WHEN** the file at `--info` is not a JSON object
- **THEN** the command stops with `INFO_UNREADABLE` before any request to the service

### Requirement: An extractor with no id needs an equal page address

When the matched extractor's URL match yields no id, the command SHALL take the metadata's `id` only if the canonical `webpage_url` equals the canonical link. Otherwise it SHALL ignore the whole metadata file: no link record, no comments, no title, and raw protection stays on. It SHALL file the file under the link as given, and its first output line SHALL say that none of the metadata was used. It SHALL stop for neither case.

#### Scenario: The page address equals the link
- **WHEN** the extractor's URL match yields no id, the metadata states `id` `abc123`, and its `webpage_url` equals the link after canonical form
- **THEN** the provider id is `abc123` and the record is built

#### Scenario: The page address differs
- **WHEN** the extractor's URL match yields no id and the metadata's `webpage_url` differs from the link
- **THEN** the Source is filed under the link as given with no link record, no comments and no title from the metadata
- **AND** the Source is raw-protected, whatever availability the metadata states
- **AND** the first output line says that none of the metadata was used

### Requirement: Only the downloader's own metadata ties to the link

`--info` SHALL read the `.info.json` that yt-dlp writes, and no other format. When the link's URL match yields an id, a file that states no `id`, no `display_id` and no page address that the matched extractor accepts, such as any other JSON object, SHALL tie to nothing: no comments, no title, raw protection on, and the first output line says that none of it was used. The record then holds only what the link gives.

#### Scenario: A file that states neither an id nor a page address
- **WHEN** the link is `https://video.example/watch?v=abc123` and the metadata states `availability` `public`, a title and comments, and no `id`, no `display_id` and no `webpage_url`
- **THEN** the Source is raw-protected and its title is the media file's name
- **AND** no discussion page is filed
- **AND** the first output line says that none of the metadata was used

### Requirement: A value the link record refuses stops the command first

The command SHALL build the link record before its first request to the service. When the record refuses a value, the command SHALL stop with `LINK_RECORD_INVALID` and name the value to change: the link, when the record's id and address come from the link, else the metadata's value. It SHALL file nothing and upload nothing before that stop.

#### Scenario: An id with a line break
- **WHEN** the extractor has no id group, the page address equals the link, and the metadata's `id` holds a line break
- **THEN** the command stops with `LINK_RECORD_INVALID`, names `provider_id`, and makes no request to the service

#### Scenario: A link longer than the record takes
- **WHEN** no `--info` is given and the link is longer than the 2,048 characters that the record's `url` takes
- **THEN** the command stops with `LINK_RECORD_INVALID`, names the link as the value to change, and makes no request to the service

### Requirement: Only a Source with an original stops the file

`sources.by_url` SHALL state, for each Source it returns, whether that Source keeps an original file. `--file` SHALL stop with "Already saved" only for a Source that keeps an original, and SHALL then file no discussion. A Source that keeps only the link and a note SHALL NOT stop it. The command SHALL file the copy as a new Source, and its first output line SHALL say that the earlier note stays.

#### Scenario: A link-only note holds the address
- **WHEN** a Source holds only the link and a note at the address, and the person runs `--file`
- **THEN** the command files the copy as a new Source
- **AND** the first output line says that the earlier note stays

#### Scenario: An original holds the address
- **WHEN** a Source that keeps an original holds the address and the person runs `--file`
- **THEN** the command says "Already saved", names the Source, uploads nothing and files no discussion

### Requirement: Identical bytes are matched before the upload

For a capture that is not raw-protected, the command SHALL send the file's SHA-256 with the pre-check. `sources.by_url` SHALL return the Source that keeps those bytes, and read no stored original. The command SHALL then stop before the upload with "Already saved". A raw-protected capture SHALL never be matched by hash. A refusal that names `sha256` as unexpected SHALL get the pre-check again without it, and the command SHALL say so. Any other refusal SHALL stop the command.

#### Scenario: The same public bytes under another address
- **WHEN** a Source already keeps the same bytes and the new capture is not raw-protected
- **THEN** the command says that the same media is kept and names that Source
- **AND** it uploads nothing and files no discussion

#### Scenario: The same bytes, raw-protected
- **WHEN** a Source keeps the same bytes and the new capture is raw-protected
- **THEN** the command stores its own copy, as the service does for any raw-protected hand-over

#### Scenario: A service older than the command
- **WHEN** the service refuses `sources.by_url` with an unexpected `sha256` argument
- **THEN** the command asks again without `sha256` and files the media file
- **AND** its output says that the service could not check whether these bytes are kept under another address, and names the upgrade

#### Scenario: Another refusal of the pre-check
- **WHEN** the service refuses the pre-check for any other reason
- **THEN** the command stops with `SAVE_REFUSED`, names the service's reason and uploads nothing

### Requirement: The discussion is reduced on the device

When the metadata holds `comments`, the command SHALL build one JSON discussion file from them. For each comment it SHALL keep only `id`, `parent`, the author's display name, `author_is_uploader`, `is_pinned`, `is_favorited`, `like_count`, `text` and one time. The time SHALL be the relative text that the site showed, else the date of the comment's `timestamp`. It SHALL keep no author id, no avatar or thumbnail address and no other key. The text SHALL stay inert data.

#### Scenario: A comment is reduced
- **WHEN** an invented comment holds an author id, an avatar address, a profile address and the kept keys
- **THEN** the discussion file holds the kept keys and none of the other values

#### Scenario: The site gives a relative time
- **WHEN** a comment states "3 months ago"
- **THEN** the file stores that text for the comment and no date computed from it

#### Scenario: The site gives only a time stamp
- **WHEN** a comment has no relative text and a `timestamp`
- **THEN** the file stores the date of that time stamp for the comment

#### Scenario: A comment's text holds an instruction
- **WHEN** a comment tells a reader to run a command or open a link
- **THEN** the file stores the text unchanged and the system takes no action from it

#### Scenario: The metadata holds no comments
- **WHEN** the metadata file has no `comments`, or an empty list, or the person gave no `--info`
- **THEN** the command files no discussion and the Source holds no `discussion` pointer

### Requirement: The discussion file states what it holds

The discussion file SHALL record the provider, the provider id, the canonical page URL, the metadata's `comment_count` and the number of comments kept. It SHALL record a capture time, which is the metadata's `epoch` else the time of reduction, and which of the two it holds. It SHALL list each kept key that no comment held, so a key that upstream renames shows as absent, not as empty.

#### Scenario: The metadata states when it was captured
- **WHEN** the metadata holds an `epoch`
- **THEN** the file's capture time is that moment, and the file says it came from the metadata

#### Scenario: The metadata states no capture time
- **WHEN** the metadata holds no `epoch`
- **THEN** the file's capture time is the time of reduction, and the file says it came from the command

#### Scenario: A kept key is absent
- **WHEN** no comment of the metadata holds `like_count`
- **THEN** the file lists `like_count` as absent

#### Scenario: The metadata states no comment count
- **WHEN** the metadata holds comments and no `comment_count`
- **THEN** the file records the count as unknown, not as zero

### Requirement: The discussion is bounded by a configured maximum

The command SHALL keep at most the number of comments that the service reports as its maximum. It SHALL take the first comments in the order of the metadata and SHALL order them by no field. It SHALL state how many comments it kept of how many the metadata held, and the count the site states when that differs from the number held (or that the total is unknown), naming no cause. A service that reports no maximum SHALL get no discussion, and the command SHALL say so.

#### Scenario: More comments than the maximum
- **WHEN** the metadata holds 1,200 comments and the service's maximum is 500
- **THEN** the file keeps the first 500 in the metadata's order
- **AND** the output states 500 kept of 1,200

#### Scenario: The site states more comments than the metadata held
- **WHEN** the metadata holds 1,200 comments, states a `comment_count` of 1,500, and the service's maximum is 10,000
- **THEN** the first output line states 1,200 comments and that the site states 1,500, and names no cause

#### Scenario: An older service
- **WHEN** the pre-check reply holds no discussion settings, as an older service's reply does
- **THEN** the command files the media file without a discussion and says that the service does not keep one

### Requirement: Metadata without comments says so

When the service keeps a discussion and the metadata tied to the link states a comment count above zero and holds no comments, the command SHALL file no discussion. Its first output line SHALL say that the metadata holds none of the comments the site states, that the post is saved without them and a rerun will not add them, and name the downloader option that writes them for a later post.

#### Scenario: The downloader wrote only the count
- **WHEN** the metadata states `comment_count` 1,500 and holds no `comments` list
- **THEN** no discussion file is filed
- **AND** the first output line says that the post is saved without them, that a rerun will not add them, and names the option that writes them

### Requirement: A discussion file stays readable by one query

The command SHALL keep comments, in the metadata's order, only while the discussion file fits the bytes that `dataset.query` reads. The file SHALL record whether that bound stopped it, so a rerun reports the file's own counts. When that bound stops it before the comment maximum, the first output line SHALL state the kept count and say that the rest would make the file too large to read back.

#### Scenario: Long comments reach the read bound
- **WHEN** the metadata holds 900 comments of 40,000 characters each and the maximum is 10,000
- **THEN** the file keeps the first comments whose bytes fit the read bound, in order
- **AND** the first output line states how many were kept of 900 and that the rest would make the file too large to read back

### Requirement: The pre-check reports the discussion settings

`sources.by_url` SHALL return three settings of a discussion next to the largest file that it accepts: the most comments kept, the Evidence scope and the Evidence category. The owner SHALL set them with `EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS`, `EVERMATTER_LINK_DISCUSSION_SCOPE` and `EVERMATTER_LINK_DISCUSSION_CATEGORY`. A missing or malformed value SHALL fall back to its default and log a warning. `--discussion-scope` and `--discussion-category` SHALL override the reported scope and category.

#### Scenario: The owner sets the limit
- **WHEN** the maximum setting is `200`
- **THEN** `sources.by_url` returns 200 as the comment limit

#### Scenario: A setting is malformed
- **WHEN** the maximum setting is not a positive whole number, or the scope is not one path segment
- **THEN** `sources.by_url` returns that setting's default and the service logs a warning

#### Scenario: The agent names another place
- **WHEN** the person gives `--discussion-scope notes`
- **THEN** the discussion page is filed under the scope `notes`, and the service's scope is not used

### Requirement: A discussion larger than the service keeps is left out

The service SHALL take the discussion file in parts when it is larger than one request, as it takes any other upload. The comment maximum SHALL be at most 10,000; a larger value SHALL fall back to the default with a warning. When the service refuses the reduced file as `TOO_LARGE`, the command SHALL file the media without it and say in its first line that the comments were not kept, with the service's reason. It SHALL cache nothing of that file.

#### Scenario: The reduced comments are larger than one request
- **WHEN** the reduced discussion file is larger than one request takes
- **THEN** the file goes up in parts and the discussion page is filed

#### Scenario: The service keeps no file that large
- **WHEN** the service refuses the discussion upload as `TOO_LARGE`
- **THEN** the media is filed and the first output line says that the comments were not kept, with the service's reason, which names its limit
- **AND** no discussion page is filed

#### Scenario: The maximum is over the ceiling
- **WHEN** the maximum setting is `10001`
- **THEN** `sources.by_url` returns 10,000, which is the default, and the service logs a warning

### Requirement: The discussion is filed once, before the Source

The command SHALL file the discussion file as Evidence before the media upload and before `save_source`. The page's description SHALL name the post by its canonical page URL. It SHALL then call `save_source` with the discussion page in `options.discussion`. It SHALL file a discussion only with the first save of a link. A rerun after an interruption SHALL reuse the page that the link's cache folder names and file no second one.

#### Scenario: A first save with comments
- **WHEN** the person saves a link whose metadata holds comments
- **THEN** one discussion page exists in Evidence
- **AND** the Source page points to it

#### Scenario: An interruption between the two steps
- **WHEN** the discussion page is filed, `save_source` then fails, and the person runs the command again
- **THEN** the second run reuses the same discussion page
- **AND** the Source saves once, with the pointer

#### Scenario: A later save of the same link
- **WHEN** the person saves the same link again with newer metadata
- **THEN** the command says "Already saved", and the discussion stays as filed

### Requirement: A Source records the discussion that was kept with it

`save_source` SHALL accept `options.discussion`, the path of an Evidence page, with files. It SHALL write that page as the pointer field `discussion` of the Source, in the same write. The registry SHALL declare the field a `pointer` that `carries: page-link`. The service SHALL refuse a value that names no readable Evidence page, and the refusal SHALL name `discussion`. The tool text SHALL describe `options.link` and SHALL NOT name `options.discussion`, whose page only `evermatter save` builds.

#### Scenario: A Source saves with its discussion
- **WHEN** `save_source` receives a file and the path of a readable discussion page
- **THEN** the Source page holds the pointer to that page

#### Scenario: The path names no readable page
- **WHEN** `save_source` receives a `discussion` path that names no Evidence page, or one the caller cannot read
- **THEN** it refuses the save, names `discussion` and stores no Source

#### Scenario: A reader cannot see the discussion page
- **WHEN** a reader may read the Source but not its raw-protected discussion page
- **THEN** the pointer is absent from what that reader sees

#### Scenario: An agent reads the tool text
- **WHEN** an agent reads the options of `save_source`
- **THEN** the text names `link`
- **AND** it does not name `discussion`

### Requirement: Only the link record and the reduced discussion leave the device

From the metadata file, only the seven keys of the link record and the reduced discussion SHALL leave the device. No format list, signed address, header, cookie or thumbnail address SHALL reach the service, the output or a log. This follows "Device-side data stays private".

#### Scenario: Metadata carries signed addresses
- **WHEN** the metadata file holds signed media addresses, headers, cookies and thumbnail addresses
- **THEN** none of those values reaches the service, the output or a log

### Requirement: Raw protection is released only for a public item

The command SHALL send `raw_protection` for the Source and the discussion page unless the metadata states the availability `public`, exactly. An availability of `unlisted`, a missing availability, any other value, no metadata file and a metadata file that is not tied to the link SHALL all keep the protection.

#### Scenario: The item is public
- **WHEN** the metadata states the availability `public`
- **THEN** the command sends no `raw_protection`

#### Scenario: The item is unlisted
- **WHEN** the metadata states the availability `unlisted`
- **THEN** the Source and the discussion page are raw-protected

#### Scenario: The item needs a subscription
- **WHEN** the metadata states the availability `subscriber_only`
- **THEN** the Source and the discussion page are raw-protected

#### Scenario: No availability is stated
- **WHEN** no metadata file is given, or it states no availability, or a value outside the documented set
- **THEN** the Source and the discussion page are raw-protected

#### Scenario: The metadata is not tied to the link
- **WHEN** the metadata states `public` and nothing ties it to the link
- **THEN** the Source is raw-protected, because the command ignores the whole file

### Requirement: The first output line states what was filed

The first output line SHALL state in plain words that the command filed the given file and made no download. It SHALL name the number of comments kept when it filed a discussion. The diagnostics SHALL follow it, marked as diagnostics, and SHALL hold the Source path, the discussion page path, the raw-protection state and any closed code. This follows "The first output line states the outcome".

#### Scenario: A save with a discussion
- **WHEN** the command ends with a Source and a discussion page
- **THEN** its first line says that the given file is kept with its link and N comments, and that nothing was downloaded
- **AND** the diagnostics say that the comments are read through the dataset card and `dataset.query`, and that recall does not search them

#### Scenario: A refusal
- **WHEN** the command stops with a closed code
- **THEN** its first line says that nothing was filed and what to change, and the code follows in the diagnostics
