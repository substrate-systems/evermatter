## 1. Reword

- [x] 1.1 Reword `recall_context.turn`, its tool summary and `save_episode.said` in `commands.py` and `public_tools.py`; reword the server instructions, the activation carrier line, the skill scaffold (`SKILL.md`, `references/engagement.md`, `references/recall.md`, `references/page-types.md`, three workflow skills), the native activation hook text and the `exomem activate` CLI help.
- [x] 1.2 Reword the main skill's description and seven skill lines that spoke of the user's own words, and `memory_settings.why`, `save_evidence.text`, the `save_source`, `add_record` and `query_records` summaries, `edit_note.span`, `query_records.title`, `upload_files.size_bytes` and `conversation.focus`, and the engagement reference's origin paragraph.
- [x] 1.3 Check the server instructions and the published descriptions in `tests/test_working_set_conversation_surface.py`. Evidence: `test_the_instructions_ask_for_the_request_not_the_users_words`, `test_no_published_description_uses_the_copying_words_the_directory_cites`.
- [x] 1.4 Regenerate `tests/fixtures/mcp_tool_schemas.json`, `src/exomem/tool_surface_contract.json` and `docs/capabilities.md`, record the new digest as pending in `deploy/chatgpt/personal-plugin-contract.json`, refresh the skill contract stamps, and rebuild the Cloud packages and the local Claude Code plugin. Evidence: `scripts/cloud-plugin.py check` reports ok; `tests/test_tool_schema_budget.py` and `tests/test_bootstrap_activation_carrier.py` pass without a raised ceiling.

## 2. Recap reading and real-model proof

- [x] 2.1 Let the episode recap parser read a listed Said section. Evidence: `tests/test_episode_capture.py::test_a_recap_that_lists_what_the_person_stated_still_parses`.
- [x] 2.2 Run design D6's cases on both arms, with and without the plugin skills, and score the full call. Evidence: run on 2026-12-01; the record is kept outside the repository.
- [x] 2.3 Run design D6's `said` check on the shipped wording. Evidence: run on 2026-12-01; the record is kept outside the repository.
- [x] 2.4 Record the run in the eval-runs collection. Evidence: recorded on 2026-12-01; the record is kept outside the repository.

## 3. Delivery

- [x] 3.1 Independent review of the finished batch. Evidence: blind review on PR #3530 approved with no blocking finding.
- [x] 3.2 Merge, and let the ordinary release carry it. Evidence: PR #3530 merged as dc3911168; release v0.216.0 carries it.
- [x] 3.3 Tell the directory-plugin programme the release tag and the discovery fingerprint that the hosted server must serve before it resubmits. Evidence: sent on 2026-12-01 with v0.216.0 and the fingerprint in `src/exomem/tool_surface_contract.json`.
- [x] 3.4 In the first release after this one, switch the recap's Said section from blockquotes to a list. Evidence: `tests/test_episode_capture.py::test_a_recap_renders_its_sections_and_frontmatter`, `test_a_recap_stored_with_quoted_statements_still_parses`.
- [x] 3.5 Archive this change with `openspec archive` in the same delivery as 3.4. Evidence: this archive.
