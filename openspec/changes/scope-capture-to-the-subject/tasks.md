## 1. Value on the domain

- [ ] 1.1 `DOMAIN_SPEC.attributes` gains `proactive_capture` (closed range from `envelope.RANGES`); vault overlay for shipped domains; written through `vocabulary.contract.save`
- [ ] 1.2 Refuse an agent vocabulary save that sets `attributes.proactive_capture`, naming `memory_settings`

## 2. Resolver and callers

- [ ] 2.1 Move `vocabulary_topics` `_domains` to a module function used by `PageTieSelection` and the resolver
- [ ] 2.2 `capture_scopes.value_for(page)`: owner-level read, deprecated keys resolved, nearest ancestor, lowest wins, involvement off stops it; cached registry reads only
- [ ] 2.3 Callers: `automatic_collection.require_bounds` and `require_field_bounds`, `capture_sweep`, `table_calls.keep_rule`, `import_draft`, `semantic_writes.records_disposition`, workflow-contract `effective_capture`

## 3. Serve

- [ ] 3.1 `capture_scopes` block beside `capture_policy`, filtered by admitted domains, own 600-character bound and digest
- [ ] 3.2 Inject hook renders `capture_scopes` after the policy, within its bound and inside `HOOK_CONTEXT_MAX_CHARS`
- [ ] 3.3 Save replies: diagnostics line for a page below the vault-wide value

## 4. Settings

- [ ] 4.1 `memory_settings` view lists domain values, marks unresolved keys and values above the vault-wide one
- [ ] 4.2 `change` and `reset` with `domain`, validated, written through 1.1; tool schema budget

## 5. Proof

- [ ] 5.1 Unit tests: ancestor inheritance, lowest across domains, deprecated key, raise not in force, involvement off, admitted-domain filter, agent save refusal, each caller in 2.3
- [ ] 5.2 Real-model, paired before and after, Claude Code full plugin and MCP-only stdio (no project, as a chatbot), one draw while iterating: a domain set to advisory with a fact about it in passing (the agent asks first or does not save it), an unrelated silent domain (still saved), an explicit save request about the advisory domain (commits), a turn mixing two domains. The PR claims a case only when it passes 3 of 3 draws on both clients
- [ ] 5.3 After release: set a test domain's value on the live service through `memory_settings`, read it back in the show reply and in a fresh recall's `capture_scopes`, then reset it
