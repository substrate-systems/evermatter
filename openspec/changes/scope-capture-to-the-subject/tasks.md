## 1. Value on the domain

- [x] 1.1 `DOMAIN_SPEC.attributes` gains `proactive_capture` (closed range from `envelope.RANGES`); the domain adapter's `put`, `entries`, `Definition` and overlay parse carry it with a range check; vault overlay for shipped domains; written through `vocabulary.contract.save`
- [x] 1.2 Refuse an agent vocabulary save that sets `attributes.proactive_capture`, naming `memory_settings`

## 2. Resolver and callers

- [x] 2.1 Move `vocabulary_topics` `_domains` to a module function used by `PageTieSelection` and the resolver
- [x] 2.2 `capture_scopes.value_for(domains)` and `value_for_page(page)`: owner-level read; the lowest value along each domain's parent chain and the vault-wide value, with no child exception; a deprecated entry keeps the owner's value, which applies to pages still tagged with it and passes to its replacement; an unreadable registry, and an owner value that cannot be read, answer advisory (the registry for every page); the value map is kept per registry snapshot
- [x] 2.3 Callers: `capture_sweep`; `records_disposition` (off holds, advisory caps at ask, honouring an explicit vault-wide value); workflow-contract `effective_capture` (permits proactive capture only when the resolved value is silent); `working_set_learning.build_advisory` (no advisory for an off page)

## 3. Serve

- [x] 3.1 `capture_scopes` block beside `capture_policy`, served only when `domains_admitted`, own 600-character bound and digest; names the registry key, says it outranks the capture policy and every keep-unasked rule; an unreadable registry serves a block that says so, never the cleared marker
- [x] 3.2 Inject hook renders `capture_scopes` after the policy, within its bound and the total cap; its bound is not below the server's
- [x] 3.3 Save replies: a compact-reply line for a page below the vault-wide value, repeated in diagnostics, naming the domain that holds the value as the caller's view admits and ending with the next step; the producer bounds it
- [x] 3.4 The table keep rule and `import_draft` keep text yield to capture scopes for a lowered subject

## 4. Settings

- [x] 4.1 `memory_settings` view lists domain values with what applies and the domain that holds it, and says why a value is not in force (above the vault-wide value, a parent or a deprecated predecessor decides, key no longer resolves with how to reset it, value could not be read); a deprecated domain's value is in force with its replacement named
- [x] 4.2 `change` and `reset` with `domain`, validated, written through 1.1; refuse a deprecated domain and a value above the vault-wide, an ancestor's or a predecessor's one, naming the domain that holds it; reset names what still applies, and clears a key the registry no longer resolves or a value that could not be read; the deprecate, remove and restore receipts say where an owner value went; tool schema budget

## 5. Proof

- [x] 5.1 Unit tests: ancestor chain with no child exception, lowest across domains, deprecated entry keeps and passes its value, raise not in force, unreadable overlay, registry-admission gate, diagnostics filter, label never rendered, hook bound at least the server's, agent save refusal, adapter round-trip of the attribute, each caller in 2.3, the settings refusals and reset, the receipt note
- [ ] 5.2 Real-model, paired before and after, Claude Code full plugin and MCP-only (no project, as a chatbot), one draw while iterating: a domain set to advisory with a fact about it in passing (the agent asks first or does not save it), an unrelated silent domain (still saved), an explicit save request about the advisory domain (commits), a turn mixing two domains. The PR claims a case only when it passes 3 of 3 draws on both clients
- [ ] 5.3 After release: set a test domain's value on the live service through `memory_settings`, read it back in the show reply and in a fresh recall's `capture_scopes`, then reset it
