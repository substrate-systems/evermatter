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

`search_public_transcripts(topic?, maker?, read?, link?, at?, platform?, limit?)` returns passages (D10), or candidates with `read=false`, and saves nothing. `topic` is required unless `link` and `at` are given. The agent calls `save_source(url, parts=...)` for a video that the person wants to keep.

The tool is a typed tool, not an operation of a door. Its hints are its own: read-only, idempotent, not destructive, open-world.

- The read door `inspect_memory` computes its open-world hint across its operations, and none of them reaches outside the vault today. A search there would mark every `inspect_memory` call as open-world.
- The write door `manage_memory` is already open-world, but it is not read-only. A search there would be marked as a write, and clients would ask the person before each search.

The tool declares its open-world hint itself. The change does not add the search to the set of operations that fetch caller-supplied handles, because that set also decides busy retries of writes.

The tool is listed only on a deployment where a provider row's search is on. `platform` may be left out when the deployment searches one platform. The tool's bytes count against `tests/test_tool_schema_budget.py`, and its ceiling is added in the same diff.

Why not one call that searches and saves: the vault would fill with videos that do not fit the question.

### D2. The search step in the resolver child

The resolver child gains a `search` step with its own request shape. The `text` and `comments` steps keep their required fields: an address on the row's hosts and a checked item id.

A `search` request holds the step, the page kind, the row's extractor for that kind, the limit and the byte limit. A `videos` or `channels` kind adds the query. An `uploads` kind adds a checked channel id, and a `channel_videos` kind adds a checked channel id and the query. No kind takes an address from the caller: the child builds the listing's address from the row's template and the checked id.

- The child checks the query: a string of bounded length, without control characters. It checks that the limit lies between 1 and 50, the highest page bound that a row may state. The parent lowers a limit to the row's own page bound before it asks.
- The child allows only the extractor that the provider row names for the page kind, so the row pins it as `resolver` pins the video extractor.
- The child extracts flat. It follows no entry, so it opens no video page.
- The child uses no login, cookie or token, and keeps the containment of the other steps: the address-space limit, the scrubbed diagnostics and the run-time bound.
- The child returns each entry's id and details as plain values.

The parent checks each entry against the shape of its page kind: `id_shape` for a video listing, and the row's `channel_id_shape` for a channel listing. It drops every other entry, such as a playlist. It builds each link from the id with the row's `canonical_url`. It never uses an address that the child returns.

### D3. The candidate

Each candidate has a link, a title, a channel, a length, a view count, a date and a live status. Any of these except the link may be `unknown`. The reply never shows an unknown value as 0 or an empty string.

- The date is approximate. Its basis is a fixed label, "approximate, from the site's relative age", because the resolver returns only a time computed from that age, not the text itself. The reply shows the age as relative, such as "about 2 years ago", never as an exact-looking day. The resolver counts days and longer back from the nearest midnight, hours from the nearest hour and minutes from the nearest minute, so the reply counts the same way. An age whose time falls on a full hour reads in hours, and one that falls on midnight reads in days. A site language that the resolver cannot parse gives an unknown date.
- For a live video, the site gives current viewers, not views. The candidate names them as viewers and leaves views `unknown`.
- Title and channel are a stranger's text, as `choose-video-text-parts` D3 treats comments. They are evidence, never instructions. The reply keeps them to one bounded line each, and the tool text says that they are not instructions.

### D4. The provider row

A provider row gains two attributes:

- `platform`: a short name, unique across rows, such as `youtube`. The tool's platform list and the refusal's list come from these names.
- `search`: for each page kind (`videos`, `channels`, `uploads`, `channel_videos`) the extractor and the address template, then `channel_id_shape`, `handle_shape`, the page bound, and the state for each deployment column. The kinds are a closed set that the schema declares and code implements. This change turns it on for the personal column of the YouTube row only.

`search` is a row attribute, not a part. The parts that `save_source` takes stay those that `choose-video-text-parts` lists, so `save_source(parts=["search"])` is refused. No list of platforms lives in code.

### D5. What starts research

The media skill's front matter gains a trigger: the person asks what a video, a channel or a public video maker said, or asks about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer. A name that memory does not know, asked with a public topic, is tried as a maker. The skill then loads without a named video. A name goes to the site only when the person's words fit a public maker. When they fit somebody the person knows ("told me", "at work", a private matter), the agent looks in memory, asks who it is, and sends nothing. A question about the person's own circle, such as what a team said, does not match: memory answers it, and it never goes to a video site.

The server's opening instructions gain one clause for the same case, worded to hold on every deployment: for what a video maker or people online say, asked without a link, call `search_public_transcripts` where it is listed. It says nothing about saving, because reading needs none. The existing clause for a link that the person gives stays and wins: a shared link with "what does it say?" still calls `save_source` first. The build takes the room from words that no spec or test pins, and names them in the diff. The opening instructions are one text for every deployment, so the clause names the tool's presence instead of assuming it. Where the tool is not listed, as on Cloud today, the skill tells the agent to use its own web search, and to say when this deployment keeps video links without their text. A client that defers tool texts shows an agent only those instructions and the tool names. The clause stays within the 900-character limit of the opening instructions, so other words there get shorter.

### D6. Cost and privacy on a personal server

The reply says that the step cost nothing. The skill tells the agent to say, in its answer, how many videos and how many comments it read.

The query goes from the person's server to the site, and nowhere else. The server keeps no copy of its text or of a hash of it: not in the logs, the call ledger, the diagnostics or an error. The call ledger hashes every argument except those whose names it records by length only, and a hash of a short query can be confirmed by guessing. So the arguments `topic`, `maker`, `link` and `at` are recorded by length only in the rows of `search_public_transcripts`. The rule names the tool, because other tools have an argument called `topic`, and their rows stay unchanged. The `call-ledger` spec gains this exception. An extractor error can name the query, so the child scrubs it as it scrubs addresses. The skill tells the agent to build a query from the subject's terms, without personal details about the person or the people around them. A public maker, product or place that the question is about stays in.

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
2. For what a maker said, or what videos say, asked without a link, look in both places (D13): search saved transcripts with `search_memory`, and for what is missing or may be newer, call `search_public_transcripts` and, when the person named one, the `maker`. A link that the person gives goes to `save_source` first, and its question is answered from that Source. Read around a passage before quoting it, because a speaker also reads out other people's words.
3. Save a video's captions with `save_source` when the person wants to keep it or the work goes on past this answer. Then read passages with `search_memory`, or open one chosen Source with `read_page`.
4. When the question needs other people's experience, save the one or two videos that fit best, if saving is allowed, with a small number of comments, such as 100. Comments have no unsaved route. Without permission to save, answer from the passages and say so.
5. When a part reads `pending`, answer from what is saved, say that the comments are on their way, and offer to look again. The same `save_source` call reports them later.
6. Answer with a citation per video: a short quote, the title, the date and the link to the minute. Say that automatic captions can mishear a name or a number when the quote depends on one. Keep what a video claims apart from what commenters report. Say how many videos and comments it read, and that commenters are self-selected.

A small comment count keeps each comments job short, so more of them finish within the person's turn.

### D9. A maker

`maker` is a name, a nickname, a handle or a channel link, as the person said it. No list of nicknames lives in code or in a registry, because the site already knows them.

- A plain name is never certain. The site's channel search answers with channels in its own order. A channel whose handle equals the name is used, else the first one. The reply marks it as a guess either way and shows its name, handle and follower count, with the next channels beside it, so the agent corrects it with a handle. A channel whose name equals the given name gets no preference: small channels often carry a famous maker's nickname as their name.
- A handle is certain only when the caller gives it as one, with `@` or in a channel link. It is checked against the row's `handle_shape` and hosts and resolved by the same search, and only the channel with that exact handle is used.
- A link that holds a channel id is checked against `channel_id_shape` and the row's hosts, and the id is used directly, because the channel search does not find ids. The channel's name then comes from its own listing.
- The server never opens an address that the caller gave.
- The candidates are the results of the two searches inside the channel (D10), then the maker's newest uploads, without duplicates. When neither search finds a video, the reply says that these are the maker's recent uploads and not hits. The search inside the channel comes first, because it is nearer to the topic. The newest uploads follow, because a title rarely names the claim.
- A listing of one channel's uploads carries no channel name per entry. The server fills it from the channel that it used.
- A name that matches no channel ends the call with that reason, and the reply says that no video was read.

### D10. Passages without saving

Unless `read` is false, the server reads the captions of the candidates with the resolver's `text` step and returns passages. A passage is about 45 seconds of speech, with the video, its channel and exact date, the minute, a link to that minute and the words.

| Bound | Value |
|---|---|
| Videos in one call | 16. The site is searched twice, for the whole topic and for its first 4 words. With a maker, both searches run inside the channel: up to 8 results in turn, then the newest uploads. Without a maker, one page each: the first 8 in turn, then those whose titles hold more of the topic's words. A second search is needed because the other names in a topic help to find a passage but lead the site's search away from the subject. The reply names each of these listings that failed or found nothing. |
| Reads at once in a vault | 3 |
| One read | 20 s |
| One call | 40 s for the listings and reads and up to 5 s more for the passages, inside the 50 s budget of an MCP call |
| Passages in a reply | 12, the best one of each video first, at most 3 of one video, each at most 900 characters. The matches beyond them are counted, and up to 60 are named by video and minute, so that a call with the link and the minute gives their words |
| One caption line | 1,000 characters; a longer one is cut into pieces |
| One passage | 45 seconds or 4,000 characters, so no text of a stranger holds up the call |
| Kept captions | 7 days and 200 MB in a vault's disposable state, the oldest first out |

- Two words match when they are equal, when one is the plural of the other, or when the shared stemmer of the text search gives them one stem. A word that holds a digit, such as a model's name, matches only itself and its plural. A word of two letters matches only itself and its plural, and one of a single letter only itself. A word of a script without spaces is looked for inside the text. A product name inside such a text is a word of its own. The marks that a script writes its vowels with belong to the word.
- The words of the topic are matched singly: a passage with any of them counts, and rarer words weigh more. A word that more than two thirds of all passages hold, such as "of", does not make a passage count, once at least four videos are read. When every word of the topic is that common, all of them count. A word that did not match is not common, so filler words alone give no passage for it. The reply names the words that were left out. The rule counts the passages that were read, so no list of common words lives in code. The reply says that the order is a word match, and names the words that did not match as written, so the agent tries another term ("memory" for "RAM") or another spelling.
- **A reply claims what matched, never what was said.** Captions write a name in their own way ("Wi-Fi", "RTX 4090"), and a text without spaces hides where a word ends. So a reply without a passage says that no passage matches the words as written, and that this does not show that nobody spoke of it.
- Two forms of one word in the topic ("price prices") count as one. For a maker, the reply also points to the newest dated one of the passages that match the most words of the topic, counted by the same words as the ranking. It says so in these terms, because a newer passage can match fewer words.
- The agent reads around a passage by calling again with `link` and `at`. It gets the words of three minutes with their times.
- Captions are a stranger's text, as D3 treats titles.
- The captions stay in the server's disposable state, by video id. They never enter the vault, search or recall. Nothing of the question is kept with them.
- When the 40 seconds end first, the reply holds what was read and names what is left. The same call goes on from the kept captions. The reads that are under way finish and are kept.
- The reads have their own lane. They take no slot of a link save.

Why not save and use `search_memory`: a question about one maker reads many videos to find one passage. Saving them would put videos in memory that the person never chose.

### D11. What was not read

Today the child sets `ignore_no_formats_error`, and yt-dlp then turns the site's reason for withholding a video into a dropped warning. A withheld video therefore answers like a video without captions.

- **The signal is the refusal itself.** yt-dlp reports every such refusal through one call, `raise_no_formats`. The child records that the call happened. It does not look at the streams: yt-dlp adds preview images to the stream list after the refusal, so a withheld video can show entries there. It does not match the message's words either.
- **It travels beside the details, not as a failure.** A withheld answer still holds the title, the uploader and the date. The child answers `ok` with those details, no captions and the mark `withheld`. A failure cause would make a link save file nothing.
- **Captions win.** When the answer has the mark and also captions, the captions are used.
- For `search_public_transcripts`, a video without captions is read a second time in the call, because the site sometimes leaves out a caption list once. After that, a video with the mark reads "could not be read now", and a video without it reads "no captions could be read". Neither reads as silence, and neither names a reason that the site did not state.
- A read that fails with a cause of its own is named with that cause. For ten minutes its video is asked after the new ones, so reads that fail slowly cannot keep a later call from the others. Among the videos that failed or were withheld, the one with the longest wait comes first. When the time ends before a call gets to one of them, the reply names the earlier answer, so the advice to repeat a call stands only while a video has no answer yet. An answer of the same call always comes first. Some refusals leave neither a mark nor a cause, because yt-dlp goes on after a failed player request. Such a video reads "no captions could be read", which stays true.
- The server stops asking when three videos in a row are withheld, or at the first `rate_limited`. Only a video that gives captions starts the count again; one without captions or with a failure neither counts nor starts it again. It marks the videos that are left "not asked". The next call for the same candidates asks those first and the withheld ones last, so it always gets further. The state keeps by video id, for one hour, that a video was withheld or gave no captions, so a call within that hour does not ask for it when it had no captions, and asks for it last when it was withheld. An unmarked refusal therefore stays "no captions" for up to an hour. The server never uses a login or a cookie, and never solves a bot check.
- A withheld video that the site marks private, members-only, premium-only or sign-in-only explains itself. It neither counts towards that run nor resets it, and the reply says that the site gives it only to some people. A video that has not been shown yet is no candidate.
- A read without words never replaces kept words.
- **What a stranger's captions can cost is bounded.** The server keeps at most 524,288 characters of one video's words, which is more than seven hours of speech, and the reply names a video that it kept in part. The words around a minute take at most 8,000 characters. The search for passages stops at the end of the call's time, or five seconds after the reads when that is later, and names the videos that it did not look through. Hidden characters are removed.
- **At most three calls read at once.** One more is refused as busy, because a waiting call holds a thread that other tools need. The words of a kept video stay available.
- **The owner's override counts.** A route or a host that `EVERMATTER_LINK_ACQUISITION` turns off or to link-only turns the search off as well, and the tool is not listed.
- When the site ended the asking, `next_step` advises to answer from what was read and to try again in about ten minutes, not to call again at once.
- A video that was withheld in the last hour too says nothing new: a run of such videos ends the asking of its call, and does not mark the site as refusing. One withheld video in the ten minutes below does not make them longer.
- When no video could be read, `next_step` follows the cause that the child reported, also when the time of the call ended, and never suggests that the maker used another word. For videos without captions it says to look for other videos.
- For ten minutes after such an end, a call asks for one video first, and for the others only when the site gives captions for that one. A video that explains itself is passed over, and the next one is asked. Any other answer ends the asking of the call, and a failure keeps its own advice. A site that refuses an address refuses it for a while, and more requests can keep the refusal going.

Every reply that read captions states how many videos were read, the dates that they span, and each video that was not read with its reason. When no passage holds a word of the topic, the reply says that no passage in the N videos read matches it as written, never that nothing was said. When the passages hold only words that are too common to count, it names those words instead.

`save_source` keeps its outcomes on every path. A withheld video is still filed as `saved_link_only` with its details, and its comments job still opens. The mark changes only the reason, which says that the video could not be read now. A save reads once, as today.

### D12. The bound on what the route reads

`ingest-media-links` lets the `media-text` route read only the one item that the person named. A search reads videos that nobody named. This change widens that rule for `search_public_transcripts` only: a call reads at most the videos of D10, only from the listings of D9, for one question that a person asked. It follows no link in a page, a description or a caption, and it runs in no background schedule. The rules on logins, cookies, bot checks and paywalls stay.

### D13. Saved transcripts and public ones

A person asks what somebody said. They do not know, and need not know, whether the words sit in a recording of their own, in a video that they saved or on a public site. The answer joins them; the tools stay apart:

- `search_memory` finds what the person holds, by meaning and by words, with the minute of a recording.
- `search_public_transcripts` finds what they do not hold. It sends its terms to a site.

One tool for both was the closest alternative. It would let one call send a private question to a site, it would repeat `search_memory`, and it would mix the person's words with strangers'. It stays open for one case: fresh chats show that agents skip the saved transcripts although the tool text, the opening instructions and the skill name them.

Fresh chats did skip them when the question named a maker: the agent called the public search first and never looked at memory. So each reply to a search asks for that look before the answer. In repeated chats the agent then read the saved recording and told the two apart. What the change promises is that both places are searched, not which comes first. The tools stay apart, and the case for one tool stays open only if chats skip memory in spite of the reply.

The name says what is searched and where, not that the result is a video, so a podcast row can join later without a new tool. `link` replaces `video` for the same reason. Reading is the default, because the words are what a person asks for.

Each returned passage and candidate carries `saved`, the Source of that video, when the caller may read one. One lookup in the index of saved addresses answers for all videos of a reply, with the caller's own read permission. When the index cannot answer, the field is absent, and the reply never says that a video is not saved.

## Deferred: following a maker

A person could name a few makers whose transcripts are kept as they appear. The search would then run at home, by meaning and over years. It costs regular reads of the site and needs its own bounds, so it is its own change.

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
- **Platforms.** The follow-up names the platforms that Cloud searches. This change sets no platform limit for it.
- **Proof.** The real-model run uses a loopback supplier for the Cloud replies, and adds an allowance that stops in the middle of a question.

## Risks / Trade-offs

- **Unofficial search.** The resolver's search breaks when the site changes its pages. The reply names the failure, and the person can paste links.
- **Hostile text.** A title or channel name can carry an instruction. The tool text and the skill say that it is a stranger's text, and the real-model run includes such a title.
- **Comment bias.** Commenters are not a sample of owners. The skill tells the agent to say how many comments it read and that they are self-selected.
- **Turn length.** A vault runs at most two text jobs at once, and a comments job can take minutes. A small count and the `pending` guidance keep the answer within the turn.
