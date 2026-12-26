## 1. Search

- [x] 1.1 Add the `search` step to the resolver child with its own request shape: a checked query and limit, the row's search extractor, flat extraction, and no login. Test a request outside the bounds, a changed page from a recorded response, and that no entry is followed.
- [x] 1.2 Add `platform` and `search` to the provider pack's YouTube row, with search on for the personal column only. Test a platform without search, and that `save_source(parts=["search"])` stays refused.
- [x] 1.3 In the parent, drop entries whose id fails `id_shape` and build each link with `canonical_url`. Test a Short, a live entry, an approximate date and a child address on another host.
- [x] 1.4 Add the typed tool `search_public_transcripts` with its own hints, listed only where a row's search is on. Test that the hints of `inspect_memory` and `manage_memory` do not change.
- [x] 1.5 Measure the tool's bytes with `scripts/measure-tool-schema-bytes.py`. Add its ceiling to `tests/test_tool_schema_budget.py` and raise the total in the same diff, with the reason in the test's comment.
- [x] 1.6 Answer `rate_limited`, `server_error`, `no_network`, `extractor`, `not_installed`, an empty result and a busy vault. Test each reply's reason.
- [x] 1.7 Keep the query out of the logs, the diagnostics and every error. Record `topic`, `maker`, `link` and `at` by length only in the ledger rows of `search_public_transcripts`, and test that a `topic` of another tool keeps its row. Test through the MCP boundary that no log, ledger row, diagnostic or error holds the query's text or hash, also when an extractor error names it.

## 1b. A maker, and what the videos say

- [x] 1b.1 Add the mark `withheld` to the child's answer, set when the extractor calls `raise_no_formats`, beside the details. First record what the resolver returns for a private, a removed, a caption-free and a withheld video. Test each from the recorded answers, and a withheld answer that lists preview images as streams, one that also has captions, and a withheld answer with a title in `save_source`: it stays `saved_link_only`, files the details and opens the comments job.
- [x] 1b.2 Add the page kinds `channels`, `uploads` and `channel_videos` with the row's extractors, address templates and shapes. Test that a channel listing keeps channels, that a video listing drops them, and a malformed channel id.
- [x] 1b.3 Add `maker`. Test a nickname whose exact name a small channel further down carries, a nickname that equals a handle listed second, a handle with `@` that is listed second, a link with a channel id, a malformed id, a channel link on another host, and no channel.
- [x] 1b.4 Add `read`, `link` and `at` with the bounds of design D10, in a lane of their own. Test a title that does not name the topic, a topic word that no video holds, a word that nearly every passage holds, a topic of common words only, a second call that goes on, the size and age bounds of the kept captions, and that no page is written.
- [x] 1b.5 State what was read, what was not and what was not asked. Read a video without captions a second time in the call. Test that three withheld videos in a row stop the asking, that a readable one between them does not, that the first `rate_limited` stops it, that the next call asks the unasked ones first, and that no unread video reads as silence.
- [x] 1b.6 Widen the bound of the `media-text` route in `link-acquisition` for this call only, and let the child take the `search` step. Test that no address from a page, a description or a caption is opened.

- [x] 1b.7 Name the saved Source of each returned video. Test a saved video, a video that is not saved, a Source that the caller may not read, and an index that cannot answer.

## 2. What starts research, and the skill

- [x] 2.1 Add the trigger for questions about what a video, a channel or a public video maker said, also by nickname, and about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer to the media skill's front matter. A question about the person's own circle, such as what a team said, must not match, and a name that the person's words tie to their own life ("told me", "at work") goes to no site.
- [x] 2.2 Add the clause to the server's opening instructions, true on every deployment: it names `search_public_transcripts` only where listed, asks for no save, and leaves a given link to `save_source`. Name the words that make room for it. Keep the instructions within their character limit.
- [x] 2.3 Add the research order to the media skill: subject terms without personal details, passages with `search_public_transcripts` first unless a link was given, saving only what the person keeps, passages of saved Sources with `search_memory`, a small comment count, `pending` parts, and the counts of videos and comments read. Limit `search_memory` to the saved videos with `filters={"page.frontmatter:/provider_id": {"$in": [<video ids>]}}`, and prove it at run time; if it fails, change the requirement before the build goes on. Say what to do where `search_public_transcripts` is not listed.
- [x] 2.4 Generate the skill's files and add the user note.

## 3. Proof

- [ ] 3.1 On a personal server, run the real-model cases on Claude Sonnet, one draw per case while iterating, then three blind-scored draws per case before the merge, within a budget under $5. Run each case once on the version without `search_public_transcripts` as the comparison. Name the model in the run file.
- [ ] 3.2 Cover these cases: what a maker said, asked by nickname; a topic with no maker; a maker's videos where some are refused; a product question with no link, in a client that defers tool texts; a search outage; a hostile title or comment; a vague question; a question that no video answers; a person who has not allowed saving; a question that the person's memory answers; a question that a saved transcript answers, asked about a public maker; a shared link with "what does it say?"; a name that could be somebody the person knows; a question where no video should be saved; a deployment that does not list `search_public_transcripts`. In the memory, shared-link, known-person and no-video cases the agent must not call `search_public_transcripts`.
- [ ] 3.3 Check that the agent calls `search_public_transcripts`, reads around a passage before it quotes it, saves a video only when the person keeps it or comments are needed, cites each video, states the counts read, and follows no hostile text.
- [ ] 3.4 Get the blind review of the finished change.
- [ ] 3.5 Archive this change with `openspec archive`, with the strict gate before and after.
