## Context

`ingest-media-links` saves a video link's details, captions and comments on a personal server. Its resolver child reads one video in a short-lived, contained process. `choose-video-text-parts` lets an agent ask for a caption track, more comments or replies. Neither finds a video.

An agent with web search can find links today, and the media skill tells it to. This change serves the clients that have no web search, gives the details that help an agent choose, and makes research start when the question names no video.

The resolver (yt-dlp) can search YouTube with no login or key. Its search entries are flat: they carry the video id, title, channel, length, views or current viewers, and a live status. They carry no date. With the extractor's approximate-date option, the resolver turns the site's relative age ("2 years ago") into a date. A Short often has no channel, views or length in its entry.

## Goals / Non-Goals

**Goals:**
- An agent on a personal server can answer a question from videos without the person pasting links.
- A question about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer starts research, also in a client that defers tool texts.
- The answer cites each video and keeps commenters' reports apart from the video's claims.

**Non-Goals:**
- Search on Cloud. See "Deferred: search on Cloud".
- Saving search results as pages. A search is a step toward a choice, not memory.
- Ranking videos by the service. The agent chooses, with the question in hand.
- Flagging sponsored videos. Neither the resolver's search entries nor its video details carry a paid-promotion field.

## Decisions

### D1. Search is its own typed tool

`find_videos(topic, platform?, limit?)` returns candidates and saves nothing. The agent then calls `save_source(url, parts=...)` for each video it chooses.

The tool is a typed tool, not an operation of a door. Its hints are its own: read-only, idempotent, not destructive, open-world.

- The read door `inspect_memory` computes its open-world hint across its operations, and none of them reaches outside the vault today. A search there would mark every `inspect_memory` call as open-world.
- The write door `manage_memory` is already open-world, but it is not read-only. A search there would be marked as a write, and clients would ask the person before each search.

The tool declares its open-world hint itself. The change does not add the search to the set of operations that fetch caller-supplied handles, because that set also decides busy retries of writes.

The tool is listed only on a deployment where a provider row's search is on. `platform` may be left out when the deployment searches one platform. The tool's bytes count against `tests/test_tool_schema_budget.py`, and its ceiling is added in the same diff.

Why not one call that searches and saves: the vault would fill with videos that do not fit the question.

### D2. The search step in the resolver child

The resolver child gains a `search` step with its own request shape. The `text` and `comments` steps keep their required fields: an address on the row's hosts and a checked item id.

A `search` request holds the step, the search extractor, the query, the limit and the byte limit. It has no address and no item id.

- The child checks the query: a string of bounded length, without control characters. It checks that the limit lies between 1 and the row's page bound.
- The child allows only the search extractor that the provider row names, so the row pins it as `resolver` pins the video extractor.
- The child extracts flat. It follows no entry, so it opens no video page.
- The child uses no login, cookie or token, and keeps the containment of the other steps: the address-space limit, the scrubbed diagnostics and the run-time bound.
- The child returns each entry's id and details as plain values.

The parent checks each entry. It drops an entry whose id does not match the row's `id_shape`, such as a channel or a playlist. It builds each link from the id with the row's `canonical_url`. It never uses an address that the child returns.

### D3. The candidate

Each candidate has a link, a title, a channel, a length, a view count, a date and a live status. Any of these except the link may be `unknown`. The reply never shows an unknown value as 0 or an empty string.

- The date is approximate. Its basis is a fixed label, "approximate, from the site's relative age", because the resolver returns only a time computed from that age, not the text itself. The reply shows the age as relative, such as "about 2 years ago", never as an exact-looking day. A site language that the resolver cannot parse gives an unknown date.
- For a live or upcoming video, the site gives current viewers, not views. The candidate names them as viewers and leaves views `unknown`.
- Title and channel are a stranger's text, as `choose-video-text-parts` D3 treats comments. They are evidence, never instructions. The reply keeps them to one bounded line each, and the tool text says that they are not instructions.

### D4. The provider row

A provider row gains two attributes:

- `platform`: a short name, unique across rows, such as `youtube`. The tool's platform list and the refusal's list come from these names.
- `search`: the search extractor, the page bound, and the state for each deployment column. This change turns it on for the personal column of the YouTube row only.

`search` is a row attribute, not a part. The parts that `save_source` takes stay those that `choose-video-text-parts` lists, so `save_source(parts=["search"])` is refused. No list of platforms lives in code.

### D5. What starts research

The media skill's front matter gains a trigger: the person asks about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer. The skill then loads without a named video. A question about the person's own circle, such as what a team said, does not match: memory answers it, and it never goes to a video site.

The server's opening instructions gain one clause for the same case, worded to hold on every deployment: where `find_videos` is listed, find videos with it, then save them with `save_source`, if saving is allowed. The opening instructions are one text for every deployment, so the clause names the tool's presence instead of assuming it. Where the tool is not listed, as on Cloud today, the skill tells the agent to use its own web search, and to say when this deployment keeps video links without their text. A client that defers tool texts shows an agent only those instructions and the tool names. The clause stays within the 900-character limit of the opening instructions, so other words there get shorter.

### D6. Cost and privacy on a personal server

The search reply says that the step cost nothing. The skill tells the agent to say, in its answer, how many videos and how many comments it read.

The query goes from the person's server to the site, and nowhere else. The server keeps no copy of its text or of a hash of it: not in the logs, the call ledger, the diagnostics or an error. The call ledger hashes every argument except those whose names it records by length only, and a hash of a short query can be confirmed by guessing. So `find_videos` takes its query under its own argument name, `topic`, which joins the ledger's length-only names. `search_memory` keeps its own ledger rows unchanged. An extractor error can name the query, so the child scrubs it as it scrubs addresses. The skill tells the agent to build a query from the subject's terms, without personal details such as names, places or health facts.

### D7. Failures

A failed search answers at once with a reason that names what to do. It never claims a cause that the child did not report.

| What happened | The reply |
|---|---|
| The site limits searches now (`rate_limited`) | Try again later, or paste a link. |
| The site answers with a server error (`server_error`) | Try again later, or paste a link. |
| The server cannot reach the site (`no_network`) | The server is offline for the site; a pasted link fails too. |
| The site changed its pages (`extractor`) | The search is broken until the resolver updates; a pasted link may still work. |
| The resolver is not installed (`not_installed`) | The owner installs the `link` extra. |
| No video matched | Nothing was found; try broader terms. |
| The vault's searches are at their bound | The server is busy; try again in a moment. |

A vault runs at most two searches at once. A search above that bound is refused as busy at once. It never queues, because its answer is only useful in the turn. A search does not take the lane of a link save.

### D8. The research order

The shipped media skill tells the agent:

1. Search with subject terms. Choose a few videos that fit, using length, views and date.
2. Save each video's captions.
3. Read passages with `search_memory`, limited to the saved Sources, not whole transcripts.
4. When the question needs other people's experience, ask for a small number of comments, such as 100, per video.
5. When a part reads `pending`, answer from what is saved, say that the comments are on their way, and offer to look again. The same `save_source` call reports them later.
6. Answer with a citation per video. Keep what a video claims apart from what commenters report. Say how many videos and comments it read, and that commenters are self-selected.

A small comment count keeps each comments job short, so more of them finish within the person's turn.

## Deferred: search on Cloud

A later change adds search on Cloud after `transcribe-youtube-links-on-cloud` is switched on for a cell. It must meet these requirements:

- **Grant.** A search grant binds the query, a page bound and an expiry, because a search has no item. The gateway in the other service issues it, so that service needs a release.
- **One search document.** Every supplier adapter answers a search in one document form.
- **Cursor custody.** The caller never receives or supplies a supplier's cursor.
- **Prices.** The broker returns the price terms, or the computed estimate, with each grant and answer. The provider pack keeps no copy of a price.
- **Cost per question.** The skill states the running total of the question's credits. An estimate is given per video and per part, at the comment count that research asks for.
- **Credit states.** Each step's credits read as charged, reserved ("at most"), pending or unknown. The month's balance reads as "at most N left" while a charge is open.
- **Query privacy.** The query is never kept in the credit ledger, the shared cache, the logs or the diagnostics. The privacy notice names the supplier that receives it.
- **Failures.** The follow-up answers a cell where the feature is off, a busy queue, a fleet stop, the balance floor, an unknown balance and an empty result. It says whether an empty result was charged, and that a pasted link costs credits too.
- **Platforms.** Other people's TikTok posts stay link-only on Cloud, so the follow-up offers no TikTok search there.
- **Proof.** The real-model run uses a loopback supplier for the Cloud replies, and adds an allowance that stops in the middle of a question.

## Risks / Trade-offs

- **Unofficial search.** The resolver's search breaks when the site changes its pages. The reply names the failure, and the person can paste links.
- **Hostile text.** A title or channel name can carry an instruction. The tool text and the skill say that it is a stranger's text, and the real-model run includes such a title.
- **Comment bias.** Commenters are not a sample of owners. The skill tells the agent to say how many comments it read and that they are self-selected.
- **Turn length.** A vault runs at most two text jobs at once, and a comments job can take minutes. A small count and the `pending` guidance keep the answer within the turn.
