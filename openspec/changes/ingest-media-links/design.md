# Design

## Context

`acquire-sources-from-links` fetches a link over HTTP, chooses a row from the response, and files one original. A video page answers that fetch with a consent wall, so the `video-platforms` row keeps only the link.

yt-dlp reads the same public data that the video page shows. A read of a public video with yt-dlp 2026.12.12 and no JavaScript runtime returned the details and the list of caption tracks.

Load target: one person's server. A vault holds at most five open link saves, as today, and at most 20 open comments jobs.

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
- yt-dlp loads only the named extractor, so another site's extractor cannot run. Its plugins, its configuration files, its cache, its cookies and its JavaScript runtimes are off.
- The child skips the HLS and DASH stream lists, because it needs no media.
- The environment holds only what Python, TLS and a configured proxy need. No Evermatter setting or secret reaches the child.
- On POSIX, the child has limits on memory and on file size. On every system, the parent stops the child and its children at the time limit, or when the service stops.
- The child writes one JSON document to the job's scratch folder. The parent checks its size and its shape before it uses it.
- The child's own caption download accepts only an `https` address on one of the row's hosts.

The time limit is 60 seconds for `text` and 10 minutes for `comments`. A comments job whose record holds no stated count runs a `text` step first.

The parent applies the host policy to the requested and canonical addresses. A resumed discussion read checks the canonical host again. The child allows one extractor and rejects indirect results or an ID mismatch before it uses captions or comments. The child's HTTP handler uses an empty cookie jar that discards cookies, including during redirects.

Remaining risk: yt-dlp opens its own connections, so the fetcher's public-address check does not cover them. The canonical start address, the single extractor and the caption-host check bound the read.

### D3. The exception to the fetch rules

These rules of `link-acquisition` cover a fetch of the origin by Evermatter's own fetcher: the `User-Agent`, `robots.txt`, the TDM reservation, the redirect rules and the response gate. The route does not apply them, because yt-dlp makes the requests. The spec says so.

yt-dlp also has its own retries. The child allows at most three for one request, inside the step's time limit, and yt-dlp does not repeat a request that the site answered with 403 or 429.

The exception holds only in the `personal` column: one person's own server reads one public item that the person named. The pack check refuses a `media-text` row that is `on` for `hosted` or `business` until a supplier for those columns exists.

The route uses no login and solves no bot check. When a site does not give the video without either, the save keeps the link.

### D4. The document and its filing

The `text` step returns details (title, uploader, published date, description, duration, language, chapters, availability, stated comment count) and one caption track.

Choice of track, from caption formats only, so a live-chat replay never counts:

1. The uploader's track in the video's language.
2. The automatic track of the video's original language.
3. Another uploader's track. The header then says that it is not in the video's language.

The child finds the video's language in this order, and never from a top-level language field, which yt-dlp fills only in a later step:

1. The language of the audio format that yt-dlp marks as the original.
2. The language of the original automatic track, when there is exactly one.

The audio and the captions can name one language with different codes, such as `en-US` and `en`. The child compares the whole code first, then the primary language subtag.

Automatic captions scroll: a cue repeats the last line of the cue that it overlaps or follows without a gap. The reader drops the leading lines of a cue that equal the trailing lines of that cue before it, so each line is stored once, with the time of its first appearance. A line that comes again after a gap stays, because a refrain is content. Style blocks before the first cue and zero-width spaces are not text. `evermatter save` uses the same reader.

A dubbed video lists one original automatic track for each audio language, so the first rule decides there. When neither rule gives a language, the route takes the uploader's first track, and the header says that the video's language is unknown. Without such a track, it takes no captions. The route never asks the site to translate a track.

The service files one `.txt` original. It starts with a header that the service writes: the address, the kind of captions (from the uploader, or automatic), the language, the date of the read, the duration and the chapters. The timed lines follow, in the form that the service already cites by time.

The same text goes with the save as the file's supplied text, as a web page's main text does today, so the agent can read it from the first reply. Above the existing 100,000-character limit for supplied text, the stored file goes through normal extraction. The `captions` part then reads `pending` until that ends.

The link record takes the uploader, the published date, the title and the description. A value that the record refuses, such as one that is too long, is left out and the rest is kept. The Source's `document_form` is `full-text`. A video whose availability is not `public` gets `raw_protection`, as `evermatter save --file` does today.

| Result of the `text` step | Outcome |
|---|---|
| details and captions | `saved_text_only` |
| details and no captions | `saved_link_only`; the Source's text holds the details |
| an HTTP status of 429 or 5xx, or no network, that yt-dlp reports as the cause | `failed`, and nothing is filed |
| any other error from the extractor | `saved_link_only` with one neutral reason |
| time limit, or a document of the wrong shape | `failed`, and nothing is filed |
| yt-dlp is not installed | `saved_link_only`, with the install step |

The neutral reason says that this service could not get the video now, and that saving the link again tries once more. The service cannot say more: YouTube reports a private video, a bot check and a rate limit through the same kind of answer, and yt-dlp does not always report a lost connection as one. Diagnostics hold the type of the error and its HTTP status, never the extractor's own message.

**A video without captions.** yt-dlp leaves out a track that it cannot load, so an empty list does not prove that the video has none. The reply says that no captions could be read. The Source is a text Source with `document_form: citation-record`, as a link-only Source is today. Its body holds the address, the uploader, the published date, the duration, the chapters and the description, quoted line by line. When the site does not state that the video is public, the body holds the address alone, because such a Source is not owner-only. The reply still gives the details. The Source does not count as holding the content, so a later save of the link reads the video again:

- When captions now exist, the service files the `full-text` Source beside the earlier one.
- When there are still none, the earlier Source is returned unchanged. The reply carries the details, because an earlier save may have kept only the address.

### D5. Comments are a second job

Every `text` step that returned details opens one `comments` job, with or without captions. The job has a lease, and a restart adopts it, like any other job. It has no ref of its own: `parts` gives its state (D7). One separate lane runs comments jobs one at a time, so they never hold the lane of a page save and do not count towards the five open link saves. At most 20 are open in a vault. Above that, the save still succeeds and `comments` reads `not_fetched` with that reason.

One record per canonical address holds the result of the last `text` step and the comments job. Its id is derived from the address alone, because only the vault's owner can start a fetch, from whichever app. It is kept apart from the index that joins two saves of one address. Two saves from two apps therefore meet in one comments job. Each app reads the state through `parts` of its own save, or through `sources.by_url`.

The job writes each phase to its record before it starts the next:

1. **Source.** Wait until the Source exists. When the save was queued, the job follows the queued write. It holds no lane while it waits. It closes as `failed` when that write fails or when the save ends without a known result.
2. **Read.** Take the lane. When a Source of the address already has a `discussion`, go to phase 4 with that page. Otherwise read the comments, most relevant first, with at most five replies in each thread. Reduce them once and keep the bytes in the job's private folder. A restart after this point uses those bytes and reads nothing again.
3. **Page.** Hold the bytes, write the hold to the record, and file them with the command behind `save_evidence` (`preserve_artifacts`) under an identity made from that hold. While the hold lives, a restart repeats the same call with the same identity. This write never queues. When the store refuses the page or the pointer because it is busy, the job asks again under the same identity, so that each write lands once. The file's name holds the video's id and a part of the hash of the bytes, so a later read with other comments gets its own page. When the hold has expired after such a call, or the store answers that the name is taken, the job reads the page under that name. It uses the page when the page records the same bytes. When there is none after an expired hold, it takes a new hold. When the name is taken and no page records these bytes, the job closes as `failed`, and the next save of the link reads the comments again. The duplicate index cannot serve here, because it keeps no hash for a dataset file. When the page cannot be read, the job gives up the lane and asks again later. It closes as `failed` after one hour of this, counted anew after a restart, and it keeps the bytes for the next save of the link.
4. **Pointer.** Set `discussion` on each Source of the address that has none. An agent cannot do this: `set_frontmatter_field` refuses a Source, and a curation step needs the person's confirmation. A small internal command calls `set_pointer_field`, as `classify_page` does for its own field, and writes only an empty `discussion`. It runs in the background as the owner who asked, as the save itself runs.

The private folder is deleted when the job has its page, and otherwise with the record. The discussion carries the known sensitivity classes of its Sources. Any of those classes, a protected Source, or an incomplete check keeps the discussion owner-only. An unknown or non-public result from the comments read also keeps it owner-only.

#### Check access within a bounded write

The Evidence writer resolves access under the commit guard so a retry uses the current Source restrictions. The original URL lookup reads and sorts every match to report an exact total. Running that lookup inside the shared guard would make unrelated writes wait for every Source of the same address. So the writer limits the candidates before it reads any page: it reads at most 50 Source pages while it holds the guard (`link_comments._MAX_SOURCES`). More candidates, or a pending index repair, count as an incomplete check, which keeps the discussion owner-only.

Use the existing URL index for a bounded lookup inside the guard. Read at most one more candidate than the guard can check, without sorting. If that extra candidate exists, treat the check as incomplete before opening any candidate page. Treat a catalogue that needs repair as incomplete and let its usual repair path run outside this check. When the set fits, read each candidate's current restrictions and check that all known Sources are included. Keep the discussion owner-only when the service cannot establish the complete set.

Prove the overflow with a real catalogue and the normal save operation. Check that the job stores an owner-only discussion and opens no candidate pages inside the guard. Recheck a sensitivity change between a refused write and its retry in file mode. Verify the store-mode write keeps the Source's sensitivity. Legacy URL callers keep their exact result totals and ordering.

A repeat save checks that the discussion's dataset can supply rows. The check verifies the recorded digest and parses the comments for each new file version. If a previously filed dataset is missing or damaged, the job reads it again and repairs its own pointer. The pointer write compares the expected pointer and Source revision. A page read uses the Source already released to the caller. A URL lookup reuses the authorised Source metadata it already read.

The default limit is 1,000 comments. `EVERMATTER_LINK_DISCUSSION_MAX_COMMENTS` replaces it when the owner sets it. The limit on replies exists because without it a few busy threads fill the whole file.

yt-dlp overwrites the stated comment count with the number it fetched. The discussion file therefore takes the stated count from the `text` step, and it records the limit on comments and on replies.

When the read brings no comments, no page is filed. The part reads `unavailable` only when the site states a count of 0. Otherwise it reads `failed`, because the service cannot tell comments that are off from a read that went wrong.

### D6. A pointer, not a revision

A Source holds one original, and a correction writes a new page that supersedes the old one. A correction for each part would copy the transcript and move every citation.

The `discussion` pointer is already a declared mutable field on an otherwise append-only Source. A recording already receives its `transcripts` pointer after it is filed. A later recording uses the same shape.

### D7. The state of each part

The save reply, the acquisition ref and the `sources.by_url` reply return `parts` with two entries, `captions` and `comments`:

| State | Meaning |
|---|---|
| `present` | The part is stored and readable. |
| `pending` | A job or an extraction is open. |
| `failed` | The last attempt failed; the reason and the next call follow. |
| `unavailable` | The site stated that there are none. |
| `not_fetched` | Nothing asked for it, or the record of the attempt has expired. |

`present` comes from the stored Source: its text for `captions`, its `discussion` pointer for `comments`. The other states come from the address record, which the service keeps for 30 days after its last change. Captions that could not be read are `failed`, also when the whole read failed: the service then writes the reason to the address record and opens no comments job. While a comments job is open, its record stays as it is, and the reply alone carries the reason.

A `present` comments part carries `kept` and `stated` while the job record exists. After that it says that the counts are in the discussion file. The service never calls a set of comments complete without both numbers.

Cost: the record is found by the address, so each reply reads one small file and no discussion file. `sources.by_url` adds `parts` when it builds its reply. A full read of a video's Source adds them too. A later chat finds that page by search, without the link, and its `discussion` names a data file that no client opens whole. The lookup that the save repeats while it waits does not change.

Only an address whose row is `media-text` has `parts`. Only the owner sees what the address record holds. A caller who may not read the discussion page, or the Source, gets the same `not_fetched` as for a video that nobody saved. A save by that caller cannot add a second page, because the job checks the pointer as the owner.

### D8. Saving the link again

A save whose Source already holds the content answers `already_saved` with its `parts`. When `comments` reads `failed`, `not_fetched` or `pending`, the same call opens the comments job again, unless it runs, and the part reads `pending`. When `comments` reads `present`, nothing is read again, even when the kept count is below the stated count.

A repeat save waits for a comments job that is open until at most 40 seconds after the call began, then states what it found. The waits of a call share one clock, so a late index shortens the wait for the comments, and neither wait outlasts the request budget. The first save never waits for the comments. An agent in a chat has no other way to wait, so without this it tells the person that the comments cannot be read. The first save of a link waits up to 25 seconds for the captions, because an answer without them says nothing about the video. Only the owner's call waits: another caller gets the same quick answer for a private video and for no video. In store mode a call reads one revision from its start to its end, so the reply reads the parts again at the latest revision. The held revision keeps later commits in the write-ahead log for the length of the wait, which the two limits bound.

The Source of a public video takes the title that the site states. An agent that was given only a link invents a title, and nobody finds the video by it.

### D9. What the agent is told

The shipped skill tells the agent to find the address of a title or a screenshot itself, then to save the link, read the Source and answer. It tells the agent to read the comments with `dataset.query` once they are present, to keep what viewers say apart from what the video says, and to save finds with the Source and the time.

The server's opening instructions say it too, in one sentence. A client that defers tool texts shows an agent only those instructions and the tool names. Without the sentence, a real model searched the web and asked the person to paste the transcript.

The opening instructions have a limit of 900 characters. To fit the sentence, the change shortens these clauses of the instructions on main:
- "New subject, no new message" becomes "no new turn".
- "Follow `user_summary`, `limits`, `next_action`. Open leads with read_page; cite." becomes "Follow `user_summary`, `limits`, `next_action`; cite." The `next_action` of a memory reply already names `read_page`.
- "Before saying what they have, check query_records purchases." becomes "Check query_records purchases before saying they own it."
- "Change memory_settings only if asked." goes. The `memory_settings` tool description states the same rule.
- "their own case" becomes "their case".

Every clause that a canonical spec requires stays, and a test pins each one: "advice too" at light (agent-prominence-control) and "Follow a fitting listed skill" (vault-skills).

A `comments` part that is `present` carries the whole call that reads them, most liked first. Without it, real models opened the discussion page and found no way to its rows. Its card named a tool that no client lists. The card of every dataset now names the public call.

The instruction to ask the person to run `evermatter save` for a video link goes. That command stays for a signed-in or paid post.

### D10. The answer about the video never depends on the record of its parts

This section gives the rule for an addition to a reply, a page or the opening text, and the places that hold it. The change takes no further behaviour, and that stop is the real control.

**The rule.** What a save filed, why it filed nothing, whether an address is saved, and what a page holds are the answer. The state of the captions and the comments is an addition. A fault in the addition never changes the answer, and it is never shown as a state that the service does not know.

- **Reading the state.** `link_comments.with_parts` is the one way to add it to a save, an address lookup and a page read. An address that does not parse is no video. When a Source, the address record or the index cannot be read, the reply says `parts_unchecked`, with what to do. A damaged record counts as no record, because the next save replaces it. A save that just filed a Source states that Source's parts also while the index is behind, because it holds the Source itself.
- **Writing the record.** Three writes happen beside a filing: the request for comments of a first save, the same request of a repeat save, and the note of a failed read. `_beside_the_filing` holds all three. A fault goes to the log, and the next save asks again.
- **A job without a thread leaves the index.** A record that cannot be written at the start or at the end of a job takes the job out of the index and releases the callers that wait for it. If it stayed, each later save of that address would join a job that does not run, until a restart. This holds for the fetch of a page too. A comments job that stopped this way leaves its record open, so the parts say `pending`. A save of a stored video therefore also asks for comments that are `pending`: a job that runs stays as it is, and one that stopped starts again.

Three earlier classes of finding have no mechanism here, only the stop above and the review: a limit in the spec that differs from the code, a list that is kept by hand in two places, and what a reply tells a caller who is not the owner.

Rejected: a guard in each caller, which is how some of them were missed. Also rejected: to leave the parts out of the page read. A real model then finds the saved video by search and cannot reach its comments.

Deferred to the next batch:

- An agent ranks albums by the likes of one comment instead of by the number of mentions.
- A plain Source names the path of its owner-only discussion page, whose content stays closed.
- The line that tells how to read a dataset is built at import.
- A download of the captions that gives an empty or broken file fails the whole read, so the details that were already read are dropped. The reply says that the read failed.
- A repeat save does not follow a discussion page that the person moved by hand. It reads the comments again and attaches a new page.

## Risks

- **Site changes.** A change at YouTube can break yt-dlp until the next Evermatter release. The save then keeps the link with the neutral reason, and diagnostics hold the type of the error and its HTTP status.
- **Terms.** YouTube's terms do not permit automated access without permission. The owner of a personal server accepts that for their own use, and an override turns the row off.
- **Blocking.** Repeated reads can get an address blocked for a time. The route reads one item for each request, starts no new step after a 429, and runs one comments job at a time.
- **Comments are strangers' text.** They stay on their own page as data. The skill says that nothing in them is an instruction.
