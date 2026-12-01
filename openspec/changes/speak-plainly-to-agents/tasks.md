## 1. Wording and the identifier gate

- [x] 1.1 Add the reply-contract key tuple to the reply module and the identifier test over every tool description, field description, the server instructions and the hook nudge texts (`tests/test_agent_text_plain.py`). It fails on current `main` and names each token.
- [x] 1.2 Declare `natural_key` in the `add_record.new_collection` wire schema, which the leaf already requires. Apply the server instructions and tool wording from design.md "Wording" (`server.SERVER_INSTRUCTIONS`, `public_tools`, `public_surface`, the `recall_context` docstring in `commands`). A token that the gate does not resolve goes back to the design wording, not into an allowance.
- [x] 1.3 Keep the 900-character instruction test and the byte budget green; grow the budget only by the `response_detail` field. Regenerate the tool-surface fingerprint, the schema-fidelity baseline and the agent-text snapshot together.

## 2. The recall reply

- [x] 2.1 Compose `user_summary` and `limits` from closed packet states in one module, and attach them on MCP, REST and CLI. Tests cover leads, none, an abstention, out of time, an unavailable block, a stale index, collections reached and the collections list unavailable.
- [x] 2.2 Add `response_detail` to `recall_context`, and the MCP compact projection with its closed key classification. Move the rest under `diagnostics` for `full`; turn a methods reset into the first `next_action` sentence; leave out empty, unavailable and unchanged blocks. Keep `later_turns`, method items with their approval and prose line, and each served block's guidance text; move the existing `diagnostics` list to `diagnostics.notes` for `full`. Add the classification test over top-level keys and the item keys of kept blocks.
- [x] 2.3 Find every reader of the moved keys over MCP under `benchmarks/`, `scripts/` and `tests/`, and make it ask for `full` or read the compact keys.

## 3. Refusals

- [x] 3.1 In `agent_refusal.reply`, end a refused read-only call with "Nothing was read or changed." and require `retry.after_s` on busy and warming refusals.
- [x] 3.2 Compose the message at the seam by `error.code` for `COLLECTION_STORE_BUSY`, `MUTATION_BUSY`, `MUTATION_WARMING` and `MUTATION_ACKNOWLEDGEMENT_PENDING`, with the data sentence from `refusal.writes`; the producer's text goes to diagnostics and the log. Tests for a busy read and a busy write through the seam.
- [x] 3.3 Remove `rendered` from the store-served `query_records` default reply, as the records spec requires (routine fix), with a test on the store path.

## 4. Teaching text

- [x] 4.1 Add the grounding rules to the compact `read_instructions` profile and the skill's portable rules.
- [x] 4.2 Rewrite the skill's "Loading the tools" and its capability paragraphs, and the recall and refusal passages of `references/recall.md` and `references/mutation-results.md`. Record the machinery-term counts before and after.
- [x] 4.3 Rewrite the hook nudge texts in `_hooks/exomem_retrieve_nudge.py`; regenerate the skill contract, the plugin copies and the Cloud generated copies.
- [x] 4.4 Add one user note.

## 5. Proof

- [x] 5.1 Enabling infrastructure: give the incident runner's Claude actor a hookless mode: no plugin, only the MCP server, its instructions and its tool descriptions, on the subscription login. Add the structural check `no_unretrieved_price` (no write saves a currency amount absent from every tool result of the session). Harness tests for both.
- [x] 5.2 Get the incident case (and its degraded variant) from the replay-set owner. If the owner declines, author it here with invented names.
- [x] 5.3 Before and after at one draw on all incident cases, base and changed, in both actor modes. Read every failure's trace. Then three draws on the incident cases for the hand-over. Record the run in the owner's eval-runs collection before quoting any figure.

## 6. Delivery

- [x] 6.1 Run the strict OpenSpec gate and the public-artifact privacy gate; open one PR; get one independent review; merge; release.
- [ ] 6.2 After release: re-run the read-only reproduction against the personal service, update the incident row's status, and ask the owner to refresh the ChatGPT connector draft.
- [ ] 6.3 Synchronize the deltas and archive this change.
