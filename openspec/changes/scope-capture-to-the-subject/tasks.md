## 1. Values on the subject

- [ ] 1.1 `DOMAIN_SPEC.attributes` gains `proactive_capture` (closed range from `envelope.RANGES`); written through `vocabulary.contract.save`; vault overlay for shipped domains
- [ ] 1.2 `_CAPTURE_KEYS` gains `proactive_capture`; `method` optional; `parse_capture` ignores unknown keys; written through `revise_collection` and `plan_revise`; release note on synced vaults and downgrade
- [ ] 1.3 Refuse an agent vocabulary save that sets `attributes.proactive_capture`

## 2. Resolver and callers

- [ ] 2.1 `capture_scopes.value_for(subject)`: page domains via `vocabulary_topics` `_domains`, deprecated keys resolved, nearest ancestor, rows by collection id, lowest wins, involvement off stops it; cached reads only
- [ ] 2.2 Callers: `automatic_collection.require_bounds` and `require_field_bounds`, `capture_sweep`, `table_calls.keep_rule`, `import_draft`, `semantic_writes.records_disposition`, workflow-contract `effective_capture`

## 3. Serve

- [ ] 3.1 Context catalogue capture-value column; settings write folds before replying; unavailable catalogue named in the block
- [ ] 3.2 `capture_scopes` block beside `capture_policy`, filtered per caller, own 600-character bound and digest
- [ ] 3.3 Inject hook renders `capture_scopes` after the policy, within its bound and inside `HOOK_CONTEXT_MAX_CHARS`
- [ ] 3.4 Save replies: diagnostics line for a target below the vault-wide value

## 4. Settings

- [ ] 4.1 `memory_settings` view lists subject values, marks unresolved keys and values above the vault-wide one
- [ ] 4.2 `change` and `reset` with `subject`, validated, written through 1.1 or 1.2; tool schema budget

## 5. Proof

- [ ] 5.1 Unit tests: ancestor inheritance, lowest across axes, deprecated key, collection rename by id, raise not in force, involvement off, egress filter, each caller in 2.2
- [ ] 5.2 Real-model, paired before and after, Claude Code full plugin and MCP-only stdio (no project, as a chatbot), one draw while iterating: a domain set to advisory with a health fact in passing (the agent asks first or does not save it), an unrelated silent subject (still saved), an explicit save request into an off collection (commits, no refusal), a turn mixing two subjects. The PR claims a case only when it passes on 3 of 3 draws on both clients
- [ ] 5.3 After release: set a test domain's value on the live service through `memory_settings`, read it back in the show reply and in a fresh recall's `capture_scopes`, then reset it
