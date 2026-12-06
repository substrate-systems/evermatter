# Design

## Context

See proposal.md for the outcome. This change builds on `add-link-capture`, which is archived (63dc73d27e). Its code is on `main`: the command (`src/exomem/link_save.py`), the link record (`src/exomem/link_record.py`), the pack (`src/exomem/link_providers.py`), the pre-check and the held resumable upload.

Names used here:

- The **media file** is the file that `--file` names.
- The **metadata file** is the JSON that `--info` names. The person's own downloader wrote it. It is the processed shape, not the unprocessed dict that the download path reads (see decision 3). It holds comments only when the person asked the downloader for them.
- The **discussion file** is the reduced comments, as one JSON file. The **discussion page** is the Evidence page that stores it.

The governing rule is untrusted content, as in `add-link-capture`. The service stores a post's text and comments as inert data and never reads them as instructions.

## Decisions

### 1. The discussion is an Evidence file, and the Source points to it

The command files the discussion file as Evidence. It then calls `save_source` with a new option, `discussion`, that names the discussion page. The service writes a pointer field `discussion` on the Source page, in the same write as the Source.

Why not a second file in the same `save_source` call:

- Each file of a call becomes its own Source page (`src/exomem/client_artifacts.py:2086`, `:2089`).
- Every page takes the call's `source_fields` (`:2178`): the kind, the address, the link record and raw protection. The discussion would be a second Source with the same address and the same description. `sources.by_url` would list both pages.
- Nothing links the two pages.

Why Evidence: a JSON file in the Evidence tree gets a dataset card. A person or an agent can find the card and query the file (`openspec/specs/structured-source-preservation/spec.md`, "Dataset preservation creates a bound discovery card"). A JSON original in the Sources tree has no media type and stays opaque.

How a reader reaches the comments: through the dataset card and `dataset.query`. Recall does not search them. Value search indexes only a dataset of at most 64 KiB (the same spec, the small-dataset requirement), and a discussion of 500 comments is larger. The output and the skill text say so (decision 11).

Why a pointer field: it is machine-readable. The registry already has this shape. `transcripts` is a pointer that `carries: page-link` (`src/exomem/vocabulary/packs/core/page-fields.yaml:80`), so disclosure removes the link for a reader who may not see the target.

Why `save_source` writes the pointer, not a later write: a Source is append-only. A pointer field with no registry `writer` changes on such a page only through a curation `edit` step whose plan the person confirms (`src/exomem/set_frontmatter_field.py:146-156`, `:417-465`; `page-fields.yaml:3-6`). `evermatter save` cannot take that step. So the pointer is written with the Source, or not at all. `op_capture_source` already takes `link` and `transcriptions` as options (`src/exomem/commands.py:10116`), so `discussion` follows an existing pattern.

The discussion page names the post by its canonical page URL in its description. The Source does not exist yet when the Evidence is filed, so the URL is the stable key. It is the key that `sources.by_url` reads.

### 2. Order, a rerun, and a Source that already exists

The command runs these steps in order:

1. Check the media file and the metadata file on the device, and hash the media file.
2. Run the pre-check, `sources.by_url`, with the canonical address. For a capture that is not raw-protected, send the hash too.
3. Stop when a Source that keeps an original holds the address (decision 5), or when a Source already keeps the same bytes.
4. Upload the discussion file and file it as Evidence.
5. Upload the media file as a held handle.
6. Call `save_source` with the held handle, the link record and the discussion page.

Step 3 comes before both, and the command checks the media file against the service's size limit before step 4. A media file over the limit, or a copy that is already kept, then leaves no discussion page that no Source points to. The discussion goes before the media file because a session may hold no more bytes than its largest single hold (`held_uploads.hold`): the small comments file cannot be held beside a media file. An upload that fails after step 4 leaves the page, and a rerun of the same command reuses it.

When a Source already keeps the same bytes, `save_source` answers `already_stored` and writes nothing new (`src/exomem/client_artifacts.py:1419-1432`). The earlier Source cannot take a `discussion` pointer (decision 1). So the command files no discussion for it. Step 2 asks the question before step 4, so the answer is known before any Evidence is written.

The service matches bytes only for a capture that is not raw-protected (`client_artifacts.py:1391-1400`). A raw-protected capture always stores its own copy, so it files its own discussion.

The command keeps the discussion file and its page path in the link's cache folder, next to `record.json` and `handle.json`. A rerun after an interruption reuses them and files no second page. The cache folder goes after a confirmed save, as `add-link-capture` requires.

One residual case stays. Another save of the same public bytes can land between step 2 and step 6. `save_source` then answers `already_stored` after step 5. The command says so in its first line and names the discussion page. The page is still found by its description, which names the post.

### 3. The link record reuses the existing mapping

`--info` calls the function that the download path calls, `link_save._link_record`. There is no second mapping. The download path feeds it the resolver's unprocessed result. The person's file is the processed shape: it adds keys such as `webpage_url`, `epoch`, `availability` and `comment_count`. The mapping reads only keys that both shapes carry, and the test feeds an invented processed file.

- **Provider:** the matched extractor's key.
- **Provider id:** the id in the resolver's URL match (`get_temp_id`). When the extractor has no id group, `get_temp_id` returns None. The id is then the metadata's `id`, but only if the canonical `webpage_url` equals the canonical link. No id check can tie the file to the link there, so the page address does. When they differ, the command ignores the whole metadata file (decision 4), files under the link as given with no record, stops for neither case, and says so in the first line. The download path takes the metadata's `id` at `link_save.py:609` without this test, because it resolved the link itself.
- **Address:** the matched pack row's canonical address when it names one. Otherwise the metadata's `webpage_url` when that address ties the file to the link (decision 4, or, without an id group, the equality of this decision) and `duplicates.canonical_url` accepts it. Otherwise the link as given.

One address for every spelling of one item holds in exactly two cases: the matched row names a canonical address, or each spelling comes with metadata whose checked `webpage_url` names the item. A short link with a share token and a watch link, each with such metadata, then file under one address, and the share token is never stored. A link filed with no metadata and no row address is stored as given, token included. The download path has the same gap for a row without `canonical`; this change does not touch that path.

Without `--info`, the same URL match gives the provider and, when the extractor has an id group, the id. The record needs both. With no id, the command files the media file under the link as its address and no record.

A link that shows one item inside a playlist carries the playlist's id in its URL match, and that id must never be recorded as the item's. The resolver's own semantics decide, with no list of parameter names. When the matched extractor does not declare the link a single item (`is_single_video`), the command tries the link without each of its query parameters in turn. When an extractor declares one of those addresses a single item, the command refuses with `PLAYLIST_REFUSED` and names that address as the link to give. It does not file under that address by itself, so the person sees which item is filed. An extractor that declares the link a playlist is refused with the same code. An extractor whose return type is unknown keeps its id: many post platforms return several media for one post, and the id is then the post's.

A link with no URL match has no provider and no id. The command files the media file with the link as its address and no record. The metadata file cannot be checked against nothing, so `--info` is refused for such a link.

### 4. The metadata must belong to the link

`--info` reads the `.info.json` that yt-dlp writes, and defines no other format. When the extractor has an id group, the command ties the file to the link in this order. Without an id group, decision 3 applies.

1. The page first. When the metadata's `webpage_url` is an address that the matched extractor accepts (`suitable`) and that yields the link's id, the file ties. The command then compares neither `id` nor `extractor_key`. Many providers state the media's own id in `id` and keep the post's id in `display_id` and the page address. A post that embeds another site's player states that player's id and extractor key, while its `webpage_url` stays the post's.
2. When that page yields another id, the file names another item, and the command refuses with `LINK_FILE_MISMATCH`.
3. Otherwise the ids. When the metadata's `id` or `display_id` equals the link's id, and its `extractor_key` is the matched extractor's or absent, the file ties. Another provider's item may carry the same id, so another stated `extractor_key` does not tie.
4. When the file states an `id` or a `display_id` and nothing ties, the command refuses with `LINK_FILE_MISMATCH`.

A short share link has an id that may be a token naming no item, so the check refuses it. The fix is two steps: run the command again with the post's full address as the link, and keep the same metadata file. The metadata's `original_url` cannot tie a share link instead: yt-dlp's default `clean_infojson` removes that key from the file it writes, so real files rarely carry it.

A file that states no `id`, no `display_id` and no page that the extractor accepts, such as any other JSON object, ties to nothing. The `extractor_key` alone does not tie it, because every file for that provider carries it.

When nothing ties the file, the command ignores the whole file: no comments, no title, and raw protection stays on (decision 6). The record holds only what the link gives: the provider and id from the URL match, with no id and so no record when the extractor has no id group. A metadata file that states `public` for another item must not release protection for this one.

The refusal names what to change: the metadata file written for this link, or the post's full address as the link.

The check reads no network. It runs before the pre-check, so a wrong pair never reaches the service.

### 5. The pre-check tells whether an earlier Source holds an original

`add-link-capture` stops the command on any match. That fits a download, because a note and a download are alternatives. It does not fit a file: a Source that keeps only the link and a note does not hold the person's copy.

`sources.by_url` adds one boolean to each Source it returns: whether the page keeps an original file. The value is `payload.artifact_path is not None`, which `duplicates.py:301` already uses to tell the two forms apart. `--file` stops only for a match that keeps an original. For a link-only match it files the copy as a new Source, and the first output line says that the earlier note stays. The second Source holds the same address, and `add-link-capture` already says that a matching address makes no duplicate.

The pre-check also takes the hash of the media file. It returns the Source that keeps those bytes (`duplicates.find_duplicate`, lane Sources, `keeps_original=True`). It never answers for a raw-protected capture. One reply holds both answers, so the command makes one call.

The answer comes from the indexed hash and a fresh read of each candidate page, so a stale index entry reads as absent. It checks that the original is present and that its binding records the same hash, and it does not re-hash the original. The reply is advisory: `save_source` matches the bytes again when it files. A re-hash would read up to the upload limit on every call of a read route.

### 6. Raw protection is released only for `public`

yt-dlp documents `availability` as one of `private`, `premium_only`, `subscriber_only`, `needs_auth`, `unlisted` or `public`. The command sends no `raw_protection` only when the metadata states exactly `public`. `unlisted`, a missing key, a missing metadata file, a metadata file that is not tied to the link and any other value all protect.

Reason: an unlisted item is reachable only by someone who holds its link. The person's downloader may also have used a login that the metadata does not report. A wrong protect costs the owner an owner-only copy of a public item. A wrong release shows paid or unlisted content to other callers. The first cost is smaller.

This branches on one closed value of a set that yt-dlp's documentation fixes, and on no word list.

### 7. The discussion is reduced by an allow-list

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
| `text` | `text` |
| `time_text` | `_time_text`, the relative time as the page showed it |
| `date` | the date of `timestamp`, only when the comment has no `_time_text` |

An allow-list keeps a URL-bearing field out when upstream adds one. The author id and the avatar address are never kept.

Times differ by provider. A YouTube comment gives a relative text such as "3 months ago", and its `timestamp` is an estimate made from that text. The file keeps the text and no date. A provider that states the comment's own time, such as a post platform that gives its creation time, has no relative text. For such a comment the file keeps the date of `timestamp`.

The file records the post's provider, provider id and canonical page URL. It records the metadata's `comment_count`, how many comments the metadata held, and how many the file keeps. `comment_count` is the number that the site states. It may exceed the comments that the person's downloader fetched, so it sits next to the number kept. When the metadata has no `comment_count`, the file records it as unknown, not zero. `captured` holds the metadata's `epoch` as a UTC time, because the relative text is relative to that moment. Without `epoch`, it holds the time the command reduced the file, and `captured_from` says `command` in place of `metadata`.

The file also lists every allow-listed key that no comment held (`absent_keys`). The person's downloader is a separate install that Evermatter does not pin: the floor in `pyproject.toml` (`yt-dlp>=`, line 112) is Evermatter's own `[link]` pin of its URL matcher, not the version that wrote the person's file. A key that upstream renames then shows as absent in the file, instead of as a silent loss. This replaces any check of key names against one pinned version.

The comment `text` is stored as one JSON string. It may hold a link or an instruction. Nothing follows it or reads it as an instruction.

### 8. Where the limit lives, and the discussion's place

The service holds three settings: the largest number of comments kept, and the Evidence scope and category of a discussion. The owner sets them with `EXOMEM_LINK_DISCUSSION_MAX_COMMENTS`, `EXOMEM_LINK_DISCUSSION_SCOPE` and `EXOMEM_LINK_DISCUSSION_CATEGORY`. The defaults are 500, `links` and `discussions`. One function reads all three, falls back to the default for a missing or malformed value, and logs a warning. A scope or category is valid when `preserve.destination_segment_refusal` accepts it. `upload_sessions.max_bytes_from_env` is the pattern (`src/exomem/upload_sessions.py:165`).

`sources.by_url` reports the three next to `max_upload_bytes` (`src/exomem/sources_by_url.py`). The command already calls it before anything else, so it needs no second call. The command options `--discussion-scope` and `--discussion-category` override the reported scope and category for one save.

Scope and category are folder names for people who search by them. They are settings and options, not constants of the code. No code branches on either.

The command keeps the first comments in the order that the metadata lists them, up to the comment limit. A reply follows its parent in that order, so a kept reply keeps its parent. The command orders by no field. The discussion file goes up in one upload, because the service gives an Evidence upload no resumable ticket, so the one-upload limit (100 MiB by default) bounds it, not the 2 GiB session limit. The comment limit has a ceiling of 10,000, and a service value above it falls back to the default. A comment's text has no length bound, so the limit on comments does not bound the bytes. The one-upload limit is the lower of the command's own bound and the owner's `EXOMEM_UPLOAD_MAX_BYTES`. The command checks its own bound before the upload, and the service refuses a file over the owner's with `TOO_LARGE`. In both cases the command files the media without the discussion, says in its first line that the comments were not kept and why, and caches nothing of the file, so a rerun after either limit changes reduces again. A rerun of the same file cannot add the comments to a Source that is already saved.

A reply from a service that does not report the settings means the service does not know discussions. The command then files the media file without a discussion and says so.

A service that predates the `sha256` argument refuses the whole `sources.by_url` call. The dispatcher answers with a reply body, `INVALID_OPERATION_ARGUMENTS`, not with a protocol error. The body carries no structured list of the arguments, only its text, so the command reads the text's "unexpected for" clause and asks again only when that clause names `sha256`. A current service names `sha256` among the allowed arguments of every refusal, so a match anywhere in the text would misread one. The command then asks again without `sha256`, which loses the byte check against files kept under another address, and says so. The retry's reply has no discussion settings, so that file goes up with no discussion, as above. Any other error body stops the command with `SAVE_REFUSED`: a reply that holds no answer must not read as "not saved yet", because the next step could file a second Source for a saved link. The download path's pre-check goes through the same function, without the hash, so an error body stops a download the same way.

Reason for service settings: the owner of the service decides how much stored text is acceptable and where it lives. The command already reads the upload limit from the same reply.

### 9. No request reaches the link's site

Only `find_extractor` touches yt-dlp on this path. It matches classes against the link's text and reads no network. The command never builds a `YoutubeDL` object, so it cannot resolve or download. This is why `--file` needs the `[link]` extra: the URL matcher comes with yt-dlp.

The test removes the door and the window. It replaces `yt_dlp.YoutubeDL` with a stub that fails the test, and it denies every outbound socket in the test process. The first catches a refactor that routes `--file` through the downloader. The second catches a new code path that opens a connection another way.

### 10. The container check only detects, and the kind is the agent's

`_is_transport_stream` runs on the media file. When it matches, the command names the upload with the true type (`video/mp2t`, `.ts`) and does not remux. Any other file keeps its own suffix and the type that the suffix gives. The bytes of every file go up unchanged. Five canonical requirements say otherwise for a download. This change modifies them to scope to the download path (see "Interaction with the canonical link-capture spec" in proposal.md).

The Source kind is a slug. The agent sets it with `--kind`, from the guidance in the skill text; `save_source` already takes `source_kind` as an open slug. When the agent gives none, the kind is the `source_kind` of the pack row that the link's extractor matches. The fallback row gives no default: its kind suits a saved note, and a media file is not a note. When no kind results, the command stops with `KIND_REQUIRED`, which names `--kind`. The command holds no kind, so no vocabulary lives in code.

### 11. Output

The first line states what was filed, from the file the person gave, with the comments kept and the comments left out. When an earlier note for the link stays, it says so. The diagnostics follow it, marked as diagnostics, and hold the Source path, the discussion page path, the raw-protection state and any note. They also say that the comments are read through the dataset card and `dataset.query`, and that recall does not search them.

### 12. The MCP route and the tool text

An agent can reach the same result over MCP: `upload_files`, an attach, `save_source` with `options.link`, and `options.discussion` once this change lands. The tool text of `save_source` lists the options (`src/exomem/public_tools.py:834`) and names neither `link` nor `discussion`. Task 1.3 adds `link`, so the route for a link record is no longer hidden. The text does not name `discussion`: its value is a page that only `evermatter save` builds, and naming it would invite an agent to build that file by hand. The service still validates the option. The command remains the one obvious operation for an agent with a shell.

## Reuse check

The closest options are the multi-call MCP sequence that exists today and `add-link-capture`'s own download path. This change reuses the second for the record, the pre-check and the upload, and the first as its wire form. The gap is a command that takes a file instead of a download, a reducer for comments and one pointer. The added upkeep is the allow-list of comment keys, which follows yt-dlp's field names.

A service-side tool for this case is out of scope. A client with no shell has the upload page that `src/exomem/_scaffold/_Schema/references/tools.md:77-81` describes. That page files bytes and no link record or discussion, and this change leaves it as it is.

## Bounds and load

The load target is the one that `add-link-capture` states: 10,000 tenants, one cell each, and personal services in this slice.

- The discussion holds at most the configured number of comments.
- Each saved link with comments adds one Evidence write and one pointer field. No route polls, and no query runs for each item.
- The pre-check gains one boolean per returned Source, at most five, and one indexed lookup by hash with a read of each candidate page. It reads no stored original (decision 5). The route stays one call.
- Reading the metadata file is one local read. The command holds the comments in memory once. Hashing the media file is one extra local pass, which the upload would make anyway.
- Every request to the service keeps the timeout that `add-link-capture` sets.

## Risks and trade-offs

- **Comments are not recalled.** They sit behind a dataset card and `dataset.query`. A person who asks a general question does not see them. This is stated in the output and the skill text.
- **Comments name third parties.** The file keeps display names and text. A login-bound or unlisted item stays raw-protected, and the pointer is hidden from a reader who may not see the page.
- **A rerun after cache loss.** The discussion file of one run holds the same bytes when the metadata gives an `epoch`; the service may then match the page by hash. Without an `epoch` a new capture time gives new bytes, and a second page can follow. The cache folder lives until the save is confirmed.
- **The concurrent same-bytes save** of decision 2 leaves one discussion page without a pointer. It is rare for one person's service, and the first line names the page.
- **Version skew.** A personal service may be older than the command. It refuses `sha256`; the command asks again without it and loses the byte check, and the reply without the settings loses the discussion. The output says both and names the upgrade. A person who wants either upgrades Evermatter where the service runs.
- **A wrong kind.** The agent sets the kind, and the owner can correct it later.
- **yt-dlp renames a key.** `absent_keys` shows it in the file, and the post-release check on a real file catches it. The service is unaffected.
- **Raw protection by default.** Metadata that states no `public` availability protects the item.
- **Two Sources at one address.** A link-only note and a filed copy both hold the address. `sources.by_url` lists both, and the one that keeps an original tells the next `--file` to stop.

## Questions

1. Should the default of 500 comments change after the first real runs?
2. Should a later change search the comments with their own retrieval, apart from the dataset card?
