# Design

## Context

`acquire-sources-from-links` lets `save_source(title, url)` fetch a link. On Cloud, the gateway signs an `acquire` grant bound to the SHA-256 of the exact URL string, and the artifact broker fetches under it. Its `video-platforms` row keeps only the link for YouTube, Instagram, Facebook, X and TikTok, because Evermatter's servers do not download platform video or audio.

YouTube makes captions for most videos. A video has no automatic captions when its language is not supported, its audio is poor, speakers overlap, it opens with long silence, it is very long, or it is still processing. A transcript vendor returns existing captions over HTTPS. The vendor, not Evermatter, reaches YouTube.

Load target: the Cloud target of 10,000 tenants. YouTube saves are interactive and occasional, so one broker replica serves them.

## Goals and non-goals

Goals:

- One `save_source(title, url)` call with any public YouTube video link files the video's timed captions and where the text came from.
- Every share link to one video maps to one Source from this route.
- Spend stays bounded per day and can be turned off without a release.

Non-goals:

- Speech recognition of videos without captions. The vendors' fallback downloads the audio, which is the copy this design avoids.
- Channel and published date. They need a second paid vendor call per video.
- YouTube media files, and other platforms.
- The personal server. Its YouTube column stays `link-only`.

## Decisions

### D1. A `captions-vendor` route and its own YouTube row

`captions-vendor` joins the closed route set. Code implements it; the pack selects it. `youtube.com` and `youtu.be` leave the stage-1 `video-platforms` row for a new row:

| Attribute | Value |
|---|---|
| `hosts` | `youtube.com`, `youtu.be` |
| `route` | `captions-vendor` |
| `max_bytes` | 4194304 (4 MiB) |
| `source_kind` | `video` |
| `deployments` | `personal: link-only`, `hosted: "on"`, `business: link-only` |
| `canonical_url` | `https://www.youtube.com/watch?v={id}` |
| `id_from` | see D2 |
| `id_shape` | `^[A-Za-z0-9_-]{11}$` |
| `reason` | the stage-1 reason for video links |

`max_bytes` bounds the vendor-neutral document the broker returns and the cell pulls, so a malformed vendor reply cannot grow without limit; a three-hour transcript is well under 1 MiB. The cell sends it and the broker enforces it, as stage 1's size-cap rule requires.

`canonical_url` is a new attribute with its own check, because the extractor rows' `canonical` forbids a query string. The row is `on` for `hosted`, but the broker's enabled list (D4) decides whether any vendor call happens. The cell's own deployment setting can still turn the row `off` or `link-only` without a release, as in stage 1.

### D2. The canonical address

`id_from` is a list. Each entry names a host or a path prefix, and where the id is: `query` with a parameter name, or `segment` with an index. The set `{query, segment}` is closed and the code implements it.

| Link form | Entry |
|---|---|
| `youtube.com/watch?v=ID` | path `/watch`, `query: v` |
| `youtu.be/ID` | host `youtu.be`, `segment: 0` |
| `youtube.com/shorts/ID` | path prefix `/shorts/`, `segment: 1` |
| `youtube.com/live/ID` | path prefix `/live/`, `segment: 1` |
| `youtube.com/embed/ID` | path prefix `/embed/`, `segment: 1` |

The service parses the URL with `urllib.parse`, takes the first entry that matches, and checks the id against `id_shape`. `id_shape` checks a field's format, so a pattern is sound here (C6). A link with no id that fits, such as a channel or playlist, is saved `link-only` with the row's reason.

One function in `link_providers.py` derives the canonical address. The cell calls it for the duplicate check, the link record and the transcript header. The cell presents the URL as given to the broker, because the grant's digest binds that string. The broker calls the same function and sends the canonical address to the vendor.

The duplicate lookup and the join on an open job both key on the canonical address, and the lookup also checks the URL as given, so two share links saved at the same moment start one vendor request. The URL-as-given lookup means a YouTube Source that another path saved with the same raw URL is still found. A Source saved earlier under a different raw form of the same video is not found. That limit is accepted: `duplicates.canonical_url` keeps path and query as written for every other host.

### D3. Exceptions to the stage-1 fetch rules

Stage 1's fetch rules are written for a fetch of the origin. On this route Evermatter never requests youtube.com, so these rules do not apply to it, and the spec delta says so:

- the `User-Agent`, `robots.txt` and bot-check rules;
- TDMRep;
- the broker's fetch of `robots.txt` and `tdmrep.json`;
- the return of origin status and headers;
- the narrow retry rule, which D5 replaces for vendor calls.

This is a real exception, not a technicality: the vendor reaches YouTube on Evermatter's order, by means its documentation does not state, and YouTube's terms do not permit automated access without permission. The approved plan accepts that risk for the canary (Risks).

### D4. The broker's enabled list is the one switch

The broker serves the route only for cell IDs in a ConfigMap. The ConfigMap is mounted as a file, and the broker re-reads it when its modification time changes. Kubelet refreshes a mounted ConfigMap within about a minute. Adding or removing a cell therefore restarts no pod: the broker keeps one replica with the Recreate strategy, and a restart would drop other cells' fetches and reset the cap.

For a cell not on the list, the broker calls no vendor. The cell saves the link only with the row's reason, exactly as before this change. An empty list is the shipped default.

Undo: remove the cell from the ConfigMap, or remove the key.

### D5. The broker calls the vendor

The cell presents its `acquire` grant with the URL as given, as in stage 1, and names the route. The broker:

1. checks the grant as in stage 1;
2. checks that the URL's host row in the same pack has the route `captions-vendor`;
3. checks the enabled list (D4) and the cap (D6);
4. derives the canonical address (D2);
5. asks the adapter for existing captions only;
6. returns one vendor-neutral document: segments (`text`, `offset`, `duration`), language, available languages and a `retrieved_via` label.

The adapter is chosen by a chart value from a closed set that the code implements. A vendor change is a new adapter and a chart value; cells need no release. The adapters are Supadata and SearchApi. Supadata's default mode falls back to speech recognition, so its adapter names `mode=native` on every call, and a test asserts it. The reliability check found that `mode=native` still returns Supadata's own speech recognition, marked `source: "ai"`, for some videos without captions; the adapter maps any source other than `native` to no captions, so that text never reaches a cell, but the vendor has still transcribed and charged for it. SearchApi's `youtube_transcripts` engine returns only YouTube's own tracks, in seconds, which its adapter converts to milliseconds; it answers a video without a track, a removed video and a live stream alike, so all three file the link only with "this video has no captions".

Vendor calls run in their own broker pool, 4 slots by default, apart from stage 1's pools; a captions call counts toward the broker's per-`sub` slot bound the same as a link fetch, because it holds a broker slot and a worker for as long as it runs. In the cell, a captions job counts toward the vault's two in-flight broker calls whatever their kind, as stage 1 caps them, so a slow vendor job can hold one of the two for up to the 900-second window; the job holds no lane while the broker works, and the small captions document takes the vault's small lane at the head, for the in-cluster copy alone. Each vendor call has a timeout. The adapter retries a 5xx or a 429 at most twice, with backoff, inside the grant's 900-second window. When the vendor answers with a job, the adapter polls it with backoff inside the same window. A job not done by then ends `failed`, "the transcript took too long; call again".

The vendor key reaches the broker as a chart secret. It never appears in a reply, a log line, a metric label or a diagnostic.

### D6. Spend

The broker counts vendor requests per UTC day in memory, each at `requestCredits`, retries included. `requestCredits` is the most one request can cost under the chosen vendor's pricing, so the count never falls below the vendor's own. The default cap is 100 credits a day. The vendor plan is sized to the cap: 100 a day needs about 3,000 credits a month, which is Supadata's Pro plan, not Basic (300 a month). A restart resets the count. The vendor's monthly quota, with automatic top-up switched off at the vendor, is the hard stop.

Over the cap, the save ends `failed` with "YouTube transcripts reached today's limit" and `retry_after_ms` to the next 00:00 UTC. When the vendor answers that the quota is spent, the save ends `failed` with "YouTube transcripts are paused until the monthly allowance renews", and the broker raises an alert to the operator. Neither files anything, so a later retry files one Source.

A durable allowance for each cell is designed before a second cell is enabled.

### D7. Outcomes and the next step

`saved_text_only` joins the closed outcome set: the Source holds the work's text, not its media. It reports `text: ready`, because the original is the text itself.

| Vendor answer | Outcome |
|---|---|
| captions | `saved_text_only` |
| no captions | `saved_link_only` |
| private or removed | `saved_link_only` |
| restricted | `saved_link_only` |
| rate limited or server error after retries | `failed`, with a retry hint |
| over the cap, or quota spent | `failed` (D6) |

The adapter maps the vendor's status codes to these answers; the table is the contract.

Each reply's next step comes from the media engines the cell has enabled. Where the `speech` engine runs, the step for a saved transcript is "upload the video file to add its audio transcript", and for a video without captions, "upload the file to transcribe it". Where it does not, the step is "upload the file to keep it", with no promise of transcription. No reply promises speakers or frames.

### D8. Filing

The cell files one Source:

- the original: a `.txt` document. It starts with a provenance header, then the timed lines made by `semantic_segments.render_timed_lines`. The header holds the canonical address, "YouTube captions, which may be YouTube's automatic captions", `retrieved_via`, the retrieval date, the language and the duration taken from the last segment's end. The service writes the header; no client field reaches it, so a caller cannot forge it;
- the `document_form` `full-text`;
- the link record with the canonical address and the caller's title. No new link-record keys.

Plain text is extracted and indexed whole, whatever its length. It is not a subtitles type, so transcript matching never offers it to a later upload as that upload's transcription before the upload is transcribed. Transcript matching may still link this Source to a later upload of the same video by comparing published text. That link is written onto the recording's `transcripts` field without a confirmation step, and the person can remove it.

A later upload of the video file is a separate save through the file path.

### D9. Limits and budgets

The call keeps stage 1's 10-second wait. A captioned video usually completes inside it; a longer one returns `still_working`. Each save costs one vendor request, one indexed duplicate lookup on two addresses and one job insert. A repeat save of the same video costs no vendor request.

## Risks

- **Platform terms and robots.txt.** The vendor reaches YouTube on Evermatter's order, by means it does not state. YouTube's terms do not permit automated access without permission, and the vendor's terms put platform-terms responsibility on the customer (§5) with a one-way indemnity (§11). The approved plan accepts this risk for the canary.
- **Unlisted videos.** A link to an unlisted video reaches the vendor and its sub-processors, which may cache public results.
- **A leaked key** bypasses the broker, so the broker's cap does not bound it. It can spend the account's monthly quota and can call the vendor's speech fallback, which downloads audio. Only the monthly quota without top-up bounds it. The key lives only in the broker's secret.
- **Automatic captions can be wrong.** The header names the source, and the reply does not call the text a verified transcript.
- **Vendor transcription.** Supadata transcribes some videos without captions even under `mode=native`; the adapter discards that text, and only a vendor that never transcribes removes the cost and the audio fetch.
