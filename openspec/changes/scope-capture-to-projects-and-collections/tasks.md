## 1. Store, writer and admission

- [ ] 1.1 Add a `capture-scopes` registry spec beside `topic_carriers.py`. Ship an empty pack at `vocabulary/packs/core/capture-scopes.yaml`. Declare `kind` (closed set holding `collection`), `match` and `proactive_capture` (range from `envelope.RANGES`). Make `kind` and `match` immutable, refuse a duplicate kind and match, and set a cap.
- [ ] 1.2 Write the adapter to read each entry on its own (design D3). Make only a YAML parse failure, a non-mapping `entries` section or a raising read mark the file unreadable. Keep a bad value as unreadable for its collection, and an entry without a readable kind or match as naming no collection.
- [ ] 1.3 Give the registry a `commit_guard` that refuses every commit outside `memory_settings`' writer scope and names `memory_settings`. Make the scope a context variable that only `memory_settings` sets. Make `contract.propose`, `contract.save` and `contract.restore` check the scope before they plan. Make a save receipt's revert line name the `memory_settings` call.
- [ ] 1.4 Give `RegistrySpec` an owner-only read flag. Make `contract._admission_refusal` admit a read of such a registry only for an unrestricted owner, whatever the path's release level.
- [ ] 1.5 Add the raw reset to `memory_settings` for an entry that names no collection, as `_drop_unresolved_value` does. Run it through `registry.commit` inside the writer scope, after the read admission check.
- [ ] 1.6 Add `CallerView.scopes_admitted`, true only where `visible` is None, and a `context_views.scopes_admitted` helper that does not build the whole view.
- [ ] 1.7 Keep the manifest's declared `topics` raw on the parsed `CollectionManifest`, without changing what the parser accepts or refuses.

## 2. Resolver (unit tests first)

- [ ] 2.1 Write the resolver's unit tests first. Cover the lowest along every chain with no raise, and a row through its collection and its manifest's `topics`. Cover a plan item, a topic that resolves to no domain, and an unreadable file. Cover a bad value, an entry without a collection, and one resolution per call and collection.
- [ ] 2.2 Add `value_for_row(manifest)` to `capture_scopes`. Resolve the manifest's `topics` through the taxonomy, as the page rule does. Read a cached snapshot of the overlay, keyed by content hash.
- [ ] 2.3 Make an unreadable domain overlay give advisory to every row and plan item, as it does to every page.
- [ ] 2.4 Wire the callers. `records_disposition` takes the lower of the note's and the target collection's value. `require_field_bounds` and the `import_draft` extension draft take the collection's value. Leave `require_bounds`, the import create draft and the keep rule on the vault-wide value.

## 3. Serve

- [ ] 3.1 Extend the `capture_scopes` block for an unrestricted caller: one sentence per lowered collection, named by memory reference, after the domains, with the wider lead sentence. Keep the 600-character bound, one overflow pointer and one digest. Serve the unreadable-overlay sentence only to an unrestricted caller.
- [ ] 3.2 Cache the collection part per overlay hash, vault-wide value and the presence of each listed collection id. Leave the catalogue generation out of the key. Rebuild neither `CallerView` nor the block while the key is unchanged. While the catalogue cannot answer, name every entry below the vault-wide value.
- [ ] 3.3 In `capture_carrier.scopes_current`, change the outer gate from `domains_admitted` to domains or scopes admitted. Replace the domain-only `SCOPES_CLEARED` text with one that says the settings the earlier block listed no longer apply.
- [ ] 3.4 Extend the save line for an unrestricted caller to name a collection by memory reference, or a domain that its manifest's `topics` give. For a restricted caller, state only the level that binds the save, and name no holder. Put the line on committed row and plan-item save replies, at the top level and in diagnostics.
- [ ] 3.5 Update the inject hook's header to say the names are registry keys or memory references. Make `table_calls.CAPTURE_SCOPES_YIELD` cover every scope that the block names.

## 4. Settings

- [ ] 4.1 Make the `memory_settings` show list collection values for an unrestricted caller, with `applies`, `held_by` and the state. The states are in force, above the vault-wide value, overridden, stranded, could not check, and could not be read. Offer no reset in the view for "could not check".
- [ ] 4.2 Make `change` take `collection` beside `domain`, one per call. Resolve a collection by memory reference, id or exact title, and refuse not-found and ambiguity in the tool, naming candidates by memory reference. Refuse a value above the vault-wide value or the chain, naming the holder.
- [ ] 4.3 Make `reset` take any collection id or memory reference that the overlay holds, whatever the catalogue says and whether it can answer. Test a reset of a stranded collection and of one the catalogue cannot check yet.
- [ ] 4.4 Make no `memory_settings` reply carry a collection title or manifest path. Make a restricted caller's show omit collection values without a count, and refuse its change or reset with one fixed sentence.
- [ ] 4.5 Make the domain view's text name the unreadable state with its repair and reset, matching the modified requirement.

## 5. Proof and delivery

- [ ] 5.1 Write the unit tests for each caller in 2.4 and for the block gates: a restricted caller at full release, a quote-closing collection title, and the cleared text. Also cover the save line on a row, the read admission and the raw reset. Cover the commit guard's refusal of an agent's registry save, a restore and a direct `registry.commit`. Cover the settings refusals and resets, and the "could not check" state.
- [ ] 5.2 Run paired cases with and without this change at one draw, on the Claude subscription with no metered spend, with the Claude Code plugin and with MCP alone. Cover a lowered collection, a lowered domain that a collection's manifest declares, and a field addition into a lowered collection. Add a hostile collection title and the `pattern-breaking` moves. Record each run in the eval-runs collection.
- [ ] 5.3 Read the trace of every failure in 5.2 and fix its cause. Check that the agent asks where a value is lowered, keeps unrelated material, and keeps material the person asked to save.
- [ ] 5.4 Add a user note and a release-note line. Say that collection values apply only on machines that run this release or later. Say that a new collection starts under the vault-wide value until the owner sets its value. Say each behaviour that changes on release (proposal): rows in a collection that declares a lowered domain now ask first. An unreadable domain settings file now also lowers rows and blocks automatic field additions until it is repaired.
- [ ] 5.5 After release, read the installed service's health and the settings view. In a disposable vault on the released code, verify that a collection value appears in settings and activation, lowers a row save, and clears on reset.
