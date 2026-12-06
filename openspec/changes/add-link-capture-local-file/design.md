# Design

## Context

See proposal.md for the outcome. This change builds on `add-link-capture`. Its code is on `main`: the command (`src/exomem/link_save.py`), the link record (`src/exomem/link_record.py`), the pack (`src/exomem/link_providers.py`), the pre-check and the held resumable upload.

Names used here:

- The **media file** is the file that `--file` names.
- The **metadata file** is the JSON that `--info` names. The person's own yt-dlp wrote it, and it holds the same fields as the resolver's result.
- The **discussion file** is the reduced comments, as one JSON file. The **discussion page** is the Evidence page that stores it.

The governing rule is untrusted content, as in `add-link-capture`. The service stores a post's text and comments as inert data and never reads them as instructions.

## Decisions

### 1. The discussion is an Evidence file, and the Source points to it

The command files the discussion file as Evidence. It then calls `save_source` with a new option, `discussion`, that names the discussion page. The service writes a pointer field `discussion` on the Source page, in the same write as the Source.

Why not a second file in the same `save_source` call:

- Each file of a call becomes its own Source page (`src/exomem/client_artifacts.py:2086`, `:2089`).
- Every page takes the call's `source_fields` (`:2178`): the kind, the address, the link record and raw protection. The discussion would be a second "video" Source with the same address and the same description. `sources.by_url` would list both pages.
- Nothing links the two pages.

Why Evidence: a JSON file in the Evidence tree gets a dataset card, so a person or an agent can find and query it (`openspec/specs/structured-source-preservation/spec.md`, "Dataset preservation creates a bound discovery card"). A JSON original in the Sources tree has no media type and stays opaque.

Why a pointer field: it is machine-readable. The registry already has this shape. `transcripts` is a pointer that `carries: page-link` (`src/exomem/vocabulary/packs/core/page-fields.yaml:80`), so disclosure removes the link for a reader who may not see the target.

Why `save_source` writes the pointer, not a later field edit: one write cannot leave a Source without its pointer. `op_capture_source` already takes `link` and `transcriptions` as options (`src/exomem/commands.py:10116`), so `discussion` follows an existing pattern.

The discussion page names the post by its canonical page URL in its description. The Source does not exist yet when the Evidence is filed, so the URL is the stable key. It is the key that `sources.by_url` reads.

### 2. Order, and a rerun

The command runs these steps in order:

1. Check the media file and the metadata file on the device.
2. Run the pre-check, `sources.by_url`.
3. Hash and upload the media file as a held handle.
4. Upload the discussion file and file it as Evidence.
5. Call `save_source` with the held handle, the link record and the discussion page.

Step 3 comes before step 4. A media file over the limit then leaves no orphan discussion page.

The command keeps the discussion file and its page path in the link's cache folder, next to `record.json` and `handle.json`. A rerun after an interruption reuses them. The same bytes dedupe by hash, so the rerun files no second discussion page. The cache folder goes after a confirmed save, as `add-link-capture` requires.

When the service reports that the same media is already a Source (`already_stored`), the discussion page stays. The first output line says so.

### 3. The link record reuses the existing mapping

The metadata file is the resolver's result dict, written to disk. `--info` calls the function that the download path calls, `link_save._link_record`. There is no second mapping. The provider and the provider id come from the resolver's URL match (`find_extractor`, `get_temp_id`), as they do today, not from the metadata. The address is the pack row's canonical address, or the link as given.

Without `--info`, the same URL match gives the provider and the id, and no other key is set.

A link with no URL match has no provider and no id, and the record requires both (`link_record.py:17`). The command then files the media file with the link as its address and no record. The metadata file cannot be checked against nothing, so `--info` is refused for such a link.

### 4. The metadata must belong to the link

The command refuses with `LINK_FILE_MISMATCH` when any of these differs from the link's URL match:

- the metadata's `id`;
- its `extractor_key`, when it states one;
- the item that its `webpage_url` names, when it states one. The check uses the matched extractor's `suitable` and `get_temp_id`.

The check reads no network. It runs before the pre-check, so a wrong pair never reaches the service.

### 5. Availability decides raw protection

yt-dlp documents `availability` as one of `private`, `premium_only`, `subscriber_only`, `needs_auth`, `unlisted` or `public`. The command sends `raw_protection` for the Source and for the discussion page, unless the metadata states `public` or `unlisted`.

A missing key, a missing metadata file and a value outside the documented set all protect. Reason: the person's downloader may have used a login that the metadata does not report.

A wrong protect costs the owner an owner-only copy of a public item. A wrong release shows paid content to other callers. The first cost is smaller.

This branches on a closed set that yt-dlp's documentation fixes, and on no word list.

### 6. The discussion is reduced by an allow-list

The command keeps these keys of each comment, and nothing else:

| Key in the file | From the metadata |
| --- | --- |
| `id` | `id` |
| `parent` | `parent` |
| `author` | `author`, the display name |
| `author_is_uploader` | `author_is_uploader` |
| `is_pinned` | `is_pinned` |
| `is_favorited` | `is_favorited` |
| `like_count` | `like_count` |
| `time_text` | `_time_text`, the relative time as the page showed it |
| `text` | `text` |

An allow-list keeps a URL-bearing field out when upstream adds one. The author id, the avatar address and the estimated `timestamp` are never kept. The site gives only a relative time, so the file stores that text and no estimated date.

The file also records the post's provider, provider id and canonical page URL, how many comments the metadata held, and how many the file keeps. `captured` holds the metadata's `epoch` as a UTC time, because the relative text is relative to that moment. Without `epoch`, it holds the time the command reduced the file, and `captured_from` says `command` in place of `metadata`.

The comment `text` is stored as one JSON string. It may hold a link or an instruction. Nothing follows it or reads it as an instruction.

The command checks the key names against the pinned yt-dlp version when it builds the allow-list.

### 7. Where the limit lives

The service holds the largest number of comments kept, as the setting `EXOMEM_LINK_DISCUSSION_MAX_COMMENTS`. One function reads it, falls back to the default on a malformed value, and logs a warning. `upload_sessions.max_bytes_from_env` is the pattern (`src/exomem/upload_sessions.py:165`). The default is 500.

`sources.by_url` reports the value next to `max_upload_bytes` (`src/exomem/sources_by_url.py`). The command already calls it before anything else, so it needs no second call.

The command keeps the first comments in the order that the metadata lists them. It stops at the comment limit, or when the discussion file would pass the upload limit, whichever comes first. A reply follows its parent in that order, so a kept reply keeps its parent. The command orders by no field.

A reply from a service that does not report the limit means the service does not know discussions. The command then files the media file without a discussion and says so.

Reason for a service setting: the owner of the service decides how much stored text is acceptable, and the command already reads the upload limit from the same reply.

### 8. No request reaches the link's site

Only `find_extractor` touches yt-dlp on this path. It matches classes against the link's text and reads no network. The command never builds a `YoutubeDL` object, so it cannot resolve or download.

The test removes the door and the window. It replaces `yt_dlp.YoutubeDL` with a stub that fails the test, and it denies every outbound socket in the test process. The first catches a refactor that routes `--file` through the downloader. The second catches a new code path that opens a connection another way.

### 9. The container check only detects

`_is_transport_stream` runs on the media file. When it matches, the command names the upload with the true type (`video/mp2t`, `.ts`) and does not remux. Any other file keeps its own suffix and the type that the suffix gives. The bytes of every file go up unchanged.

### 10. Source kind and the discussion's place

The Source is filed under the shipped kind `video`. The fallback row of the pack names `article`, which suits a text note and not a media file, and this change does not change a row. The kind is a closed shipped key that the command sends as a value, and it branches on nothing.

The discussion page goes to Evidence with scope `links` and category `discussions`. The scope and the category are folder names. They give every discussion one family that a search can name. No code branches on them.

The person or the owner can contest both choices.

### 11. Output

The first line states what was filed, from the file the person gave, with the comments kept and the comments left out. The diagnostics follow it, marked as diagnostics, and hold the Source path, the discussion page path, the raw-protection state and any note.

## Reuse check

The closest options are the multi-call MCP sequence that exists today and `add-link-capture`'s own download path. This change reuses the second for the record, the pre-check and the upload, and the first as its wire form. The gap is a command that takes a file instead of a download, a reducer for comments and one pointer. The added upkeep is the allow-list of comment keys, which follows yt-dlp's field names.

A service-side tool for this case is out of scope. An agent without a shell cannot supply the media file anyway.

## Bounds and load

The load target is the one that `add-link-capture` states: 10,000 tenants, one cell each, and personal services in this slice.

- The discussion holds at most the configured number of comments and at most the upload limit.
- Each saved link with comments adds one Evidence write and one pointer field. No route polls, and no query runs for each item.
- Reading the metadata file is one local read. The command holds the comments in memory once.
- Every request to the service keeps the timeout that `add-link-capture` sets.

## Risks and trade-offs

- **Search over comments follows the dataset rules.** The dataset card gives bounded search content. This change adds none.
- **Comments name third parties.** The file keeps display names and text. A login-bound item stays raw-protected, and the pointer is hidden from a reader who may not see the page.
- **A rerun after cache loss.** A new capture time gives new bytes, so the rerun can file a second discussion page. The cache folder lives until the save is confirmed.
- **Version skew.** A personal service may be older than the command. The reply without a limit covers it.
- **A wrong kind.** `video` also covers an audio-only file. The owner can contest it.
- **yt-dlp renames a key.** The check at build time and the real-file check after release catch it. The service is unaffected.
- **Raw protection by default.** Metadata that states no availability protects the item.

## Questions

1. Should the default of 500 comments change after the first real runs?
2. Should a later change search the comments with their own retrieval, apart from the dataset card?
