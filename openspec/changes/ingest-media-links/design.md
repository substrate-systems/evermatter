# Design

## Context

`acquire-sources-from-links` fetches a link over HTTP, chooses a row from the response, and files one original. A video page answers that fetch with a consent wall, so the `video-platforms` row keeps only the link.

yt-dlp reads the same public data that the video page shows. A read of a public video with yt-dlp 2026.12.12 and no JavaScript runtime returned the details and the list of caption tracks.

Load target: one person's server. A vault holds at most five open jobs, as today.

## Goals and non-goals

Goals:

- One call with a video link files what the video says, and the agent can discuss it from that reply.
- Comments and replies follow without another request from the person.
- Each missing part has a name, a reason and a next call.
- A second platform is a row and a test, not new code.

Non-goals:

- Video or audio files. A later change adds them once a person can erase a Source.
- Speech recognition for a video without captions.
- Cloud. Its supplier is a separate change on this document.
- Keeping saved comments up to date.

## Decisions

### D1. The `media-text` route runs before the HTTP fetch

The route is chosen from the address alone, because the HTTP fetch would meet the consent wall. The job checks the host row after the policy check and before `_fetch_in_lane`. A row on this route never reaches the HTTP fetcher.

The row carries `hosts`, `route`, `max_bytes`, `source_kind`, `deployments`, `reason`, `canonical_url`, `id_from`, `id_shape` and `resolver`. `resolver` is yt-dlp's name for the one extractor that may run. `max_bytes` bounds the document that the child returns.

`canonical_url`, `id_from` and `id_shape` come from the Cloud captions work unchanged. `id_from` names where each link form holds the item's id. `id_shape` checks the format of that id. A link with no such id, such as a channel, is saved as a link.

### D2. The child process

`link_resolver.py` holds the yt-dlp code that `link_save.py` has today, plus captions and comments. Only the child and the `evermatter save` command import yt-dlp, so the serving process never loads it.

The parent starts `python -m evermatter.link_resolver_child` for each read:

- The input is the canonical address that the parent built from the checked id, the extractor name, the step (`text` or `comments`) and the limits. No other text from the caller's URL reaches the child.
- yt-dlp loads only the named extractor, so another site's extractor cannot run. Its plugins, its configuration files, its cache and its cookies are off.
- The environment holds only what Python, TLS and a configured proxy need. No Evermatter setting or secret reaches the child.
- On POSIX, the child has limits on memory and on file size. On every system, the parent stops the child and its children at the time limit, or when the service stops.
- The child writes one JSON document to the job's scratch folder. The parent checks its size and its shape before it uses it.
- A caption address must be `https` on one of the row's hosts. The child reads no other address that a response names.

The time limit is 60 seconds for `text` and 10 minutes for `comments`.

Remaining risk: yt-dlp opens its own connections, so the fetcher's public-address check does not cover it. The fixed host, the single extractor and the caption-host check bound where it can go. No sandbox is added, because the other media children have none.

### D3. The exception to the fetch rules

These rules of `link-acquisition` cover a fetch of the origin by Evermatter's own fetcher: the `User-Agent`, `robots.txt`, the TDM reservation, the redirect rules and the response gate. The route does not apply them, because yt-dlp makes the requests. The spec says so.

The exception holds only in the `personal` column: one person's own server reads one public item that the person named. The pack check refuses a `media-text` row that is `on` for `hosted` or `business` until a supplier for those columns exists.

The route uses no login and solves no bot check. When a site asks for either, the save keeps the link and says why.

### D4. The document and its filing

The `text` step returns details (title, uploader, published date, description, duration, language, chapters, stated comment count) and one caption track.

Choice of track:

1. The uploader's track in the video's language, else the first track that the uploader offers.
2. The automatic track of the video's original language.

A dubbed video lists one original automatic track for each audio language, so the choice matches the video's stated language. With no stated language, the route takes the automatic track only when there is exactly one. It never asks for a translated track.

The service files one `.txt` original. It starts with a header that the service writes: the address, the kind of captions (from the uploader, or automatic), the language, the date of the read, the duration and the chapters. The timed lines follow, in the form that the service already cites by time.

The link record takes the uploader, the published date, the title and the description from the details. A value that the record refuses, such as one that is too long, is left out and the rest is kept. The Source's `document_form` is `full-text` when it holds captions.

| Answer of the `text` step | Outcome |
|---|---|
| details and captions | `saved_text_only` |
| details and no captions | `saved_link_only`, with the details in the Source and the reason |
| the site states that the item is unavailable, private, restricted or needs a login | `saved_link_only`, with the site's own words as the reason |
| 429, a server error or no network | `failed`, with a retry hint, and nothing is filed |
| time limit, or a document of the wrong shape | `failed` |
| yt-dlp is not installed | `saved_link_only`, with the install step |

The route reads yt-dlp's error types and HTTP status. It does not match the words of a message. A link-only Source does not hold the content, so a later save of the link tries again.

### D5. Comments are a second job

When the Source is filed, the service opens a `comments` job for it and then closes the first job. The comments job is a job record like any other: it has a lease, a restart adopts it, and it has its own ref. One separate lane runs comments jobs, so they never hold the lane of a page save, and they do not count towards the five open jobs.

The job does three steps, and each can repeat safely:

1. Read the comments, most relevant first, with at most five replies in each thread.
2. File the discussion page through the normal `save_evidence` path, with the job's id as the identity.
3. Write the Source's `discussion` pointer through the governed pointer write, if the Source has none.

The default limit is 1,000 comments. `EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS` replaces it when the owner sets it. The limit on replies exists because without it a few busy threads fill the whole file.

yt-dlp overwrites the stated comment count with the number it fetched. The discussion file therefore takes the stated count from the `text` step, and it records the limit and the replies kept for each thread. A kept count below the stated count reads `partial`.

A video with comments turned off has no discussion page, and the part reads `unavailable`.

### D6. A pointer, not a revision

A Source holds one original, and a correction writes a new page that supersedes the old one. A correction for each part would copy the transcript and move every citation.

The `discussion` pointer is already a declared mutable field on an otherwise append-only Source. A recording already receives its `transcripts` pointer after it is filed. A later recording part uses the same shape.

### D7. The state of each part

The save reply, the acquisition ref and `sources.by_url` share one reader that returns `parts`:

| State | Meaning |
|---|---|
| `present` | The part is stored. |
| `partial` | Some of it is stored; `kept` and `stated` give the counts. |
| `pending` | A job is open. |
| `failed` | The last job failed; the reason and the next call follow. |
| `unavailable` | The item has no such part, or this connection cannot read it. |
| `not_fetched` | Nothing asked for it, or the record of the attempt has expired. |

`present` and `partial` come from the stored Source and its discussion page, so they last. `pending`, `failed` and `unavailable` come from the job record, which the service keeps for 30 days. The reader adds no field to the Source. A caller who may not read the discussion page sees `not_fetched`.

Only a Source from this route lists parts. `sources.by_url` reads at most five Sources and one discussion file for each.

### D8. Saving the link again

A save whose Source already holds the content answers `already_saved` with its `parts`. When `comments` reads `failed` or `not_fetched`, the same call opens a new comments job and the part reads `pending`. A `partial` part is not read again.

### D9. What the agent is told

The shipped skill tells the agent to find the address of a title or a screenshot itself, then to save the link, read the Source and answer. It tells the agent to read the comments with `dataset.query` once they are present, to keep what viewers say apart from what the video says, and to save finds with the Source and the time.

The instruction to ask the person to run `evermatter save` for a video link goes. That command stays for a signed-in or paid post.

## Risks

- **Site changes.** A change at YouTube can break yt-dlp until the next Evermatter release. The save then says that the resolver could not read the site.
- **Terms.** YouTube's terms do not permit automated access without permission. The owner of a personal server accepts that for their own use, and an override turns the row off.
- **Blocking.** Repeated reads can get an address blocked for a time. The route reads one item for each request, makes no second read after a 429, and runs one comments job at a time.
- **Comments are strangers' text.** They stay on their own page as data. The skill says that nothing in them is an instruction.
