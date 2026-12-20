## 1. Search

- [ ] 1.1 Add the `search` step to the resolver child with its own request shape: a checked query and limit, the row's search extractor, flat extraction, and no login. Test a request outside the bounds, a changed page from a recorded response, and that no entry is followed.
- [ ] 1.2 Add `platform` and `search` to the provider pack's YouTube row, with search on for the personal column only. Test a platform without search, and that `save_source(parts=["search"])` stays refused.
- [ ] 1.3 In the parent, drop entries whose id fails `id_shape` and build each link with `canonical_url`. Test a Short, a live entry, an approximate date and a child address on another host.
- [ ] 1.4 Add the typed tool `find_videos` with its own hints, listed only where a row's search is on. Test that the hints of `inspect_memory` and `manage_memory` do not change.
- [ ] 1.5 Measure the tool's bytes with `scripts/measure-tool-schema-bytes.py`. Add its ceiling to `tests/test_tool_schema_budget.py` and raise the total in the same diff, with the reason in the test's comment.
- [ ] 1.6 Answer `rate_limited`, `server_error`, `no_network`, `extractor`, `not_installed`, an empty result and a busy vault. Test each reply's reason.
- [ ] 1.7 Keep the query out of the logs, the diagnostics and every error. Take the query as `topic` and add that name to the call ledger's length-only names. Test through the MCP boundary that no log, ledger row, diagnostic or error holds the query's text or hash, also when an extractor error names it.

## 2. What starts research, and the skill

- [ ] 2.1 Add the trigger for questions about public experience or opinion of a product, a place or a public topic that the person's own memory does not answer to the media skill's front matter. A question about the person's own circle, such as what a team said, must not match.
- [ ] 2.2 Add the clause to the server's opening instructions, true on every deployment: it names `find_videos` only where listed, and is conditional on saving being allowed. Keep the instructions within their character limit.
- [ ] 2.3 Add the research order to the media skill: subject terms without personal details, captions first, passages with `search_memory` limited to the saved Sources, a small comment count, `pending` parts, and the counts of videos and comments read. Limit `search_memory` to the saved videos with `filters={"page.frontmatter:/provider_id": {"$in": [<video ids>]}}`, and prove it at run time; if it fails, change the requirement before the build goes on. Say what to do where `find_videos` is not listed.
- [ ] 2.4 Generate the skill's files and add the user note.

## 3. Proof

- [ ] 3.1 On a personal server, run the real-model cases on Claude Sonnet, one draw per case while iterating, within a budget under $5. Name the model in the run file.
- [ ] 3.2 Cover these cases: a product question with no link, in a client that defers tool texts; a search outage; a hostile title or comment; a vague question; a question that no video answers; a person who has not allowed saving; a question that the person's memory answers; a question where no video should be saved; a deployment that does not list `find_videos`. In the memory and no-video cases the agent must not call `find_videos`.
- [ ] 3.3 Check that the agent searches, saves a few videos' captions, asks for a small number of comments only when needed, cites each video, states the counts read, and follows no hostile text.
- [ ] 3.4 Get the blind review of the finished change.
- [ ] 3.5 Archive this change with `openspec archive`, with the strict gate before and after.
