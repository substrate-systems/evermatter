## Why

A person asks a question that other people answer on video: "what do owners say about this headphone after a year?" The answers that matter often sit in the comments, where owners report faults, agree or disagree.

The closest option exists today. An agent with web search finds video links itself and saves each with `save_source(url, parts=["captions"])`. The shipped media skill already tells it to find a link with its own search. Four gaps remain:

- A question about what one maker said ("what did this channel say about tent poles?") needs the words of many videos, because a title rarely names the claim. Saving every one of them only to find one sentence fills the vault with videos that nobody chose.
- A client without web search cannot find a video at all, so the person must search, choose and paste.
- A web search gives no structured details for choosing: length, views and an approximate date.
- Nothing starts research when the question names no video. The media skill loads only for a recording, photo, scan or video, and a client that defers tool texts shows the agent only the opening instructions and the tool names.

## What Changes

- A new typed tool, `search_public_transcripts`, searches a video platform for a question on a personal server. It returns passages, or with `read=false` candidates with title, channel, length, views, an approximate date and the link. Any detail may be `unknown`. It saves nothing.
- The search runs in the contained resolver child as its own `search` step, with a checked query and limit, and no login. The parent rebuilds each link from the video's id.
- A provider row gains a `search` attribute and a short `platform` name. The tool's platform list and its refusal come from those rows.
- `search_public_transcripts` takes a `maker`, given as a name, a nickname or a handle. The site's own channel search resolves it. The reply names the channel that was used, marks it as a guess unless a handle or a channel link was given, and offers the next ones.
- `search_public_transcripts` reads the captions of the candidates and returns the passages that hold the topic's words, each with its minute and a link to that minute. It saves nothing in the vault.
- An answer draws on both the transcripts that the person saved and public videos. The tool text, the opening instructions and the skill name `search_memory` beside this tool, and each reply asks for the look in memory. Which of the two an agent calls first is not promised. The tool never searches memory, and `search_memory` never searches a site, so a private question goes to no site unnoticed. The reply names the saved Source of each returned video that memory holds.
- The reply names each video that it read and each that it could not read. It never presents an unread video as silence.
- The resolver child marks a video that the site withholds. Today it reads as a video without captions. A link save of such a video keeps its outcome and its details.
- The media skill's front matter triggers on questions about what a video maker said, also by nickname, and about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer. The server's opening instructions gain one clause for the same questions without a link, where `search_public_transcripts` is listed. The clause asks for no save. A link that the person gives still goes to `save_source` first.
- The media skill describes the research order: search, passages read from the captions without saving, comments when the question needs other people's experience, then an answer that cites each video and minute and keeps commenters' reports apart from the video's claims.
- The search reply says that the step cost nothing. The answer says how many videos and comments the agent read.

## Deferred: search on Cloud

Search on Cloud is a follow-up change. It starts only after `transcribe-youtube-links-on-cloud` is switched on for a cell. It is split off for four reasons:

- A search has no item. The Cloud grant binds one video and its parts, so a search needs its own grant shape that binds the query, a page bound and an expiry.
- The grant comes from a gateway in another service, so the follow-up needs a release of that service.
- Each supplier adapter answers a search in its own form, so the follow-up needs one search document across adapters.
- A supplier pages its results with a cursor. The follow-up decides who keeps the cursor, because the caller never receives or supplies one.

The design lists the requirements that the follow-up must meet.

## Deferred: a paid reader for videos that the site does not give

A paid transcript supplier is its own change. It uses the supplier mechanism that `choose-video-text-parts` defines. It is a backup on a personal server and the standard route on Cloud. It needs the signal that this change adds, a price per call and a monthly limit per user. This change calls no paid service.

## What stays the same

- Nothing is saved without a `save_source` call.
- `save_source(parts=["search"])` stays refused: a search is not a part of a video.
- The `text` and `comments` steps of the resolver child keep their required fields.
- The read door `inspect_memory` and the write door `manage_memory` keep their tool hints.
- Cloud keeps YouTube to text only, and other platforms stay provider rows.

## Capabilities

### Modified Capabilities

- `link-acquisition`: the `media-text` route may read a bounded number of videos that a search named, the resolver child takes a `search` step, and a video that the site withholds is told apart from one without captions.
- `call-ledger`: the text arguments of `search_public_transcripts` are recorded by length only.

### New Capabilities

- `video-research`: finding videos for a question or a maker on a personal server, reading what they say, what starts research, and the research order an agent follows.

## Impact

- Code: the resolver child (a `search` step), the link provider pack (`search` and `platform` on a row), one new typed tool, the server's opening instructions, and the shipped media skill with its generated files.
- Order: `ingest-media-links` is archived first, because this change modifies two of its requirements; `choose-video-text-parts` comes before it too.
- Tool surface: one more typed tool on a personal server. Its bytes count against the tool schema budget.
- Risk: the resolver's search is unofficial, so it breaks when the site changes, as the captions reader does today.
