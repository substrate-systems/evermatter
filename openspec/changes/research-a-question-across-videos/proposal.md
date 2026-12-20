## Why

A person asks a question that other people answer on video: "what do owners say about this headphone after a year?" The answers that matter often sit in the comments, where owners report faults, agree or disagree.

The closest option exists today. An agent with web search finds video links itself and saves each with `save_source(url, parts=["captions"])`. The shipped media skill already tells it to find a link with its own search. Three gaps remain:

- A client without web search cannot find a video at all, so the person must search, choose and paste.
- A web search gives no structured details for choosing: length, views and an approximate date.
- Nothing starts research when the question names no video. The media skill loads only for a recording, photo, scan or video, and a client that defers tool texts shows the agent only the opening instructions and the tool names.

## What Changes

- A new typed tool, `find_videos`, searches a video platform for a question on a personal server. It returns candidates with title, channel, length, views, an approximate date and the link. Any detail may be `unknown`. It saves nothing.
- The search runs in the contained resolver child as its own `search` step, with a checked query and limit, and no login. The parent rebuilds each link from the video's id.
- A provider row gains a `search` attribute and a short `platform` name. The tool's platform list and its refusal come from those rows.
- The media skill's front matter triggers on questions about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer. The server's opening instructions gain one clause for the same case, where `find_videos` is listed and saving is allowed.
- The media skill describes the research order: search, captions, a small number of comments when the question needs them, passages read with `search_memory`, then an answer that cites each video and keeps commenters' reports apart from the video's claims.
- The search reply says that the step cost nothing. The answer says how many videos and comments the agent read.

## Deferred: search on Cloud

Search on Cloud is a follow-up change. It starts only after `transcribe-youtube-links-on-cloud` is switched on for a cell. It is split off for four reasons:

- A search has no item. The Cloud grant binds one video and its parts, so a search needs its own grant shape that binds the query, a page bound and an expiry.
- The grant comes from a gateway in another service, so the follow-up needs a release of that service.
- Each supplier adapter answers a search in its own form, so the follow-up needs one search document across adapters.
- A supplier pages its results with a cursor. The follow-up decides who keeps the cursor, because the caller never receives or supplies one.

The design lists the requirements that the follow-up must meet.

## What stays the same

- Nothing is saved without a `save_source` call.
- `save_source(parts=["search"])` stays refused: a search is not a part of a video.
- The `text` and `comments` steps of the resolver child keep their required fields.
- The read door `inspect_memory` and the write door `manage_memory` keep their tool hints.
- Cloud keeps YouTube to text only, and other platforms stay provider rows.

## Capabilities

### New Capabilities

- `video-research`: finding videos for a question on a personal server, what starts research, and the research order an agent follows.

## Impact

- Code: the resolver child (a `search` step), the link provider pack (`search` and `platform` on a row), one new typed tool, the server's opening instructions, and the shipped media skill with its generated files.
- Order: after `ingest-media-links` and `choose-video-text-parts`.
- Tool surface: one more typed tool on a personal server. Its bytes count against the tool schema budget.
- Risk: the resolver's search is unofficial, so it breaks when the site changes, as the captions reader does today.
