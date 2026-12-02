# Design

## Context

See proposal.md for the outcome. A person pastes a link. Evermatter keeps the original media, its provider link and publish date, and a transcript. The first acceptance case is a video post behind a browser login on a membership platform.

Today Evermatter takes bytes and text from a caller. It never fetches a link for a person. Four parts already exist and this change reuses them:

- The Cloud CLI signs in as an OAuth MCP client (`cloud_oauth`, `src/exomem/cloud_import_client.py:124`).
- `exomem attach` sends a file through per-file tickets, including a resumable session (`_attach_main`, `src/exomem/__main__.py:587`).
- `save_source` stores a held file as a Source.
- `same_url_sources` finds Sources by canonical url, from an index (`src/exomem/duplicates.py:323`).

Governing rule: untrusted content. The service stores fetched content as an inert Source and never reads it as instructions. The fetch stays within the extractor of the URL that the person gave. The retrieve hook states the same boundary for retrieved memory (`openspec/specs/retrieve-inject-hook/spec.md`, "never as instructions").

## Decision

Links are fetched on the person's own device. The command applies the provider policy. The service validates the record and writes provenance.

### 1. The command

`evermatter save <link> [--note TEXT] [--browser BROWSER[:PROFILE]] [--service URL]` runs on the machine that holds the person's login. It resolves and downloads with yt-dlp, which reads the browser's cookies through its own `cookiesfrombrowser` option. No cookie leaves the device. This slice serves a personal service only.

The command ships as the optional extra `evermatter[link]`. It requires the plain `yt-dlp` package, not `yt-dlp[default]`, because that extra pulls a GPL library. yt-dlp is under the Unlicense. The extra sets a minimum version and no exact pin, because extractor fixes ship upstream. The extra also requires `av`, with the bound that `frame-codecs` uses (`av>=11,<19`, `pyproject.toml:98`).

The command resolves with `process=False` and checks the `ie_key` of any url result before it follows that result. A manifest or a segment of the same extractor is fine. A playlist, or a result from another extractor, stops the command. An embedded player is a link found inside fetched content, and the untrusted-content rule forbids following it.

### 2. Sign-in

The CLI connects to the personal service as an ordinary OAuth MCP client. It uses the same `OAuth` client setup as `cloud_oauth`. `--service <mcp-url>` defaults to the URL in the agent client's Evermatter registration (`src/exomem/client_config.py`).

The scopes are coarse. The service defines `offline_access`, `exomem:read` and `exomem:write` (`src/exomem/session_oauth.py:45`), and none is narrower than a write. The CLI requests `exomem:read` for the pre-check and `exomem:write` for the upload and the save, and not `offline_access`.

The CLI keeps its token in a 0600 file, so a person signs in once. The person signs out with `evermatter auth sign-out`. It revokes the token at the service's `/revoke` endpoint, then deletes the file. The existing `evermatter auth revoke` stays the service host's command for its own session store (`src/exomem/__main__.py:470`).

The proxy passes no redirect allow-list (`ExomemSessionOAuthProxy`, `src/exomem/server_auth.py:426`), so a loopback redirect probably works already. Task 1.1 verifies this first and adds an allowance only if it fails.

### 3. Transport and the held ticket

Bytes travel through the existing per-file tickets: `upload_files`, then the `attach` send, then `save_source` with `files`.

A resumable Source ticket does not fit that flow today. The handoff offers a resumable session only when the request is not held (`src/exomem/upload_handoff.py:396`). The session then saves the Source on arrival (`src/exomem/server_transfer.py:1770`). It takes a title only from the sender's metadata, and the delegated send forwards none (`src/exomem/__main__.py:843`). It also has no place for the description, the transcript or the link record.

This change lets a held request use a resumable session. The session ends as a held handle, as a small file does, and stores no Source. `save_source` then redeems the handle with every field: title, url, kind, link record, transcript, description and raw protection. A held upload already takes `raw_protection` when `save_source` redeems it (`src/exomem/server_transfer.py:1496`). The ticket carries no Source fields.

### 4. The link record

`save_source` takes a `link` record with seven fixed keys: provider extractor key, provider id, canonical page URL, publish date, uploader, title and description. The service validates the record and writes the fields.

- `url` holds the resolver's canonical page URL. It is the stable dedupe key.
- `captured` stays the save date. The publish date goes in `published`.
- The description goes in the Source body as inert text. Its bound is the service's text-content limit (`MAX_TEXT_CONTENT_BYTES`, `src/exomem/guards.py:23`, 1 MiB by default). The service refuses a longer description, and the command leaves it out and says so.

`save_source` accepts files together with the link record. The rule that `content` and `files` exclude each other stays for `content` (`src/exomem/commands.py:9967`).

The record is untrusted input from a device. It sets provenance fields and the body text. It does not change what the service does with the file.

### 5. The provider pack

A new pack, `src/exomem/vocabulary/packs/core/link-providers.yaml`, holds one row for each provider. Its job is to keep every provider list out of code. The command reads the pack shipped in its own package. Code branches only on the closed attributes below and never on a row key (AGENTS.md, C4 and C6). The service reads no policy from it.

| Attribute | Values |
| --- | --- |
| `extractor` | The resolver's own extractor key. The resolver defines this closed set. |
| `keeps` | `original` or `link` |
| `fallback` | `true` on exactly one row |

This slice has two rows:

- The membership platform. It keeps the original.
- The fallback. It keeps the link and the person's note only. The command finds the extractor key from the resolver's URL match, with no network request. A link with no row, or a row that keeps `link`, saves a text Source. The Source holds the given URL and the note, and no link record.

This slice reads the shipped pack only. A vault overlay changes nothing, and adding rows is deferred.

The reason for the membership row follows from the platform's terms of use (last updated 27 May 2026). They license a member "to access and view those creations for your own private, personal, non-promotional, non-commercial use". They also state: "Members may not use creations posted by creators in any way not authorized by the creator, including sharing those creations with others who have not purchased the offering or subscription through which those creations were made available."

The full terms never mention downloading or copying. Whether a private archive copy counts as authorized is open. Keeping the original is the vault owner's choice and risk, for a personal vault and never shared. This is a decision, and the owner can contest it.

### 6. Provenance fields

`page-fields.yaml` gains four entries: `link_provider`, `provider_id`, `published` and `uploader`. Each has `role: provenance`, the new closed `source: link` and a `link:` attribute that names its key in the link record. This mirrors `envelope` (`src/exomem/page_fields.py:37`). Code branches on `source`, not on the entry key.

The existing canonical requirement lists the closed `source` values. The active change `import-app-exports` also modifies that requirement. This change adds a new requirement to `page-field-registry` instead, so that the two changes do not collide when either archives.

### 7. Transcript

The resolver reports the publisher's caption track as `subtitles`. The command uses it and never uses `automatic_captions`. It converts the WebVTT to timed lines in the media worker's speech format. Each segment becomes one `[m:ss] text` line (`render_timed_lines` and `format_ts`, `src/exomem/semantic_segments.py:100` and `:59`).

The command supplies the lines with `extracted_by: client-transcription`. The limit is the existing 100,000 characters (`MAX_TRANSCRIPTION_CHARS`, `src/exomem/client_artifacts.py:2574`). A caption track over the limit is not truncated. The command supplies none, and the media worker transcribes the Source.

`save_source` gains supplied transcriptions for file Sources, through `options.transcriptions` as `save_evidence` has. It reuses the Evidence validator (`src/exomem/client_artifacts.py:2586`) and the `client-transcription` origin (`src/exomem/preserve.py:891`). Without a supplied transcript, the Source keeps `extracted_by: pending` (`src/exomem/add.py:1981`).

### 8. Pre-check

Before any download, the command runs one read-only `inspect_memory` operation, `sources.by_url`. It returns the Sources that the caller may see for the canonical URL. For the owner, these include raw-protected Sources. It also returns the largest file that the service accepts. No new public tool is added.

The existing `same_url_sources` skips raw-protected pages (`src/exomem/duplicates.py:337`), and a save that used a login is raw-protected. The operation therefore needs an owner-only variant of that lookup. A match stops the command with "already saved". Files with identical bytes also dedupe by hash, as `duplicate-handling` already requires. That identity rule stays: a matching url is a hint for this command, not a duplicate.

### 9. Files, formats and size

The command picks a single-file format that needs no merge. It estimates the size from bitrate times duration, with a margin, and skips a format over the service's cap. It also enforces the cap with a byte counter in a progress hook, because an estimate can be wrong.

A stream from the acceptance platform arrives as an MPEG transport stream even when its name ends in `.mp4`. The command checks the container. It remuxes a transport stream to MP4 with PyAV and does not re-encode. If the remux fails, the command stores the bytes under their true type. ffmpeg is not needed.

### 10. Resume

A rerun resumes at the step that stopped:

- a download, from its `.part` file;
- an upload, from its resumable session;
- a refused save, from the held handle, for one hour (`HOLD_TTL_SECONDS`, `src/exomem/held_uploads.py:51`).

A save without captions says that transcription is still running.

### 11. Output

The first output line states the outcome in words that a person or an agent can repeat. Diagnostics follow it and are marked as diagnostics.

## Reuse check

The closest option is yt-dlp itself, which this change reuses for resolving, downloading and cookie access. PyAV is already a dependency of the media extras. The gap is everything around them: the pack, the vault fields, custody, the pre-check and sign-in. Custom code adds a CLI module, a pack and a small service change. The maintenance cost is tracking yt-dlp's API, which the minimum version and the closed error codes contain.

## Rejected alternatives

**A service-side `save_link` fetcher.** Logged-in content would need the person's cookies copied off the device. On Cloud, it would put an open-egress resolver into every tenant cell. That needs the egress guard (`infra/helm/platform/templates/_egress-guard.tpl`) to stretch to arbitrary hosts. It also needs IP reputation, central enforcement of every platform's terms, and a JavaScript runtime for one video platform.

**An agent-issued multi-file link ticket that is not bound to a file hash.** It would let one ticket admit bytes that nobody declared. The existing tickets bind each file's digest, and this change keeps that.

## Bounds

- The resolve step times out at 60 seconds.
- A download aborts when it falls below 256 KiB/s after a grace period, like the existing pull rule (`_MIN_BYTES_PER_SECOND`, `src/exomem/client_artifacts.py:78`).
- A download aborts when it passes the service's cap.
- A refused save keeps its held handle for one hour.

## Privacy

- Downloads go to a user cache directory (mode 0700, files 0600). The command deletes them after a verified receipt.
- yt-dlp logs go nowhere, and the command writes no info JSON.
- Only the seven link-record keys and the caption transcript leave the device from the resolver's data.
- yt-dlp errors map to a closed set of codes, because its messages can embed signed URLs. `COOKIES_UNREADABLE` is one: the browser's cookie store is locked or encrypted.
- The command sends `raw_protection` for any save that used a browser login. The service has no rule for it.

## Load

The load target is 10,000 tenants, one cell each (`openspec/changes/archive/2026-11-26-file-imports-on-the-cell/design.md`). This slice serves personal services. Each save costs one indexed lookup and one ordinary upload. No new work runs in the service and no route polls. A later Cloud change keeps the same costs.

`same_url_sources` reads every candidate path from the index before it applies its limit of five (`src/exomem/lexstore.py:6304`). One URL has few candidates, so this is old debt that this change reports and does not fix.

## Risks / Trade-offs

- **yt-dlp breaks when a platform changes.** The minimum version moves forward with upstream, and a failure maps to a closed code. The service is unaffected.
- **A forged link record.** A device can claim any provider id or description. The record sets provenance fields and inert body text only.
- **A wrong policy row.** A row that keeps the original may keep media that the terms do not allow. The owner can contest the membership row.
- **A personal bearer does not expire.** Personal bearers last until revoked, until `add-durable-oauth-refresh-tokens` lands. The CLI then moves to refresh tokens. Until then, `evermatter auth sign-out` is the only expiry.
- **A held resumable ticket changes an existing path.** Existing unheld tickets keep their behaviour, and a test covers both.
- **A login save leaks through a copy.** Raw protection covers the Source and its original. The cache file is deleted after the receipt.

## Open questions

1. May a vault overlay narrow or add provider rows later, and under which closed attributes?
2. Where does post text go beyond the Source body, such as a separate searchable part?
