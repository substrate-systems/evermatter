## 1. Store, writer and admission

- [ ] 1.1 Add a `capture-scopes` registry spec beside `topic_carriers.py`. Ship an empty pack at `vocabulary/packs/core/capture-scopes.yaml`. Declare `kind` (closed set `project` and `collection`), `match` and `proactive_capture` (range from `envelope.RANGES`). Make `kind` and `match` immutable, refuse a duplicate kind and match, and set a cap.
- [ ] 1.2 Write the adapter to read each entry on its own (design D3). Make only a YAML parse failure, a non-mapping `entries` section or a raising read mark the file unreadable. Keep a bad value as unreadable for its scope, and an entry without a readable kind or match as naming no scope.
- [ ] 1.3 Give `RegistrySpec` an owner-only flag. Make `contract.save` refuse every save without `owner_setting` on it and name `memory_settings`. Make `contract._admission_refusal` admit a read only for an unrestricted owner, whatever the path's release level. Make `contract.restore` refuse a restore of the registry, naming `memory_settings` reset, and make a save receipt's revert line name the `memory_settings` call.
- [ ] 1.4 Add the raw reset to `memory_settings` for an entry that names no scope, through `registry.commit` after the admission check, as `_drop_unresolved_value` does.
- [ ] 1.5 Add `CallerView.scopes_admitted`, true only where `visible` is None, and a `context_views.scopes_admitted` helper that does not build the whole view.
- [ ] 1.6 Keep the manifest's declared `topics`, `project` and `projects` raw on the parsed `CollectionManifest`, without changing what the parser accepts or refuses.
- [ ] 1.7 Test first, then make `project_keys` report a `project-keys.yaml` that cannot be read to its callers, beside the built-in set it still returns. Keep a missing file as the built-in set. Keep every current caller's behaviour.

## 2. Resolver (unit tests first)

- [ ] 2.1 Write the resolver's unit tests first. Cover the lowest along every chain with no raise, a page in a project, and a row through its collection and its manifest's subject. Cover a plan item, an automatic create with and without declarations, and an unreadable file. Cover a bad value, an entry without a scope, a project key the registry no longer holds, and one resolution per call and collection.
- [ ] 2.2 Extend `capture_scopes` with the project value for a page, `value_for_row(manifest)`, the automatic create's value from its declarations, and the context project's value. Read cached snapshots of the overlay and the project registry, keyed by content hash.
- [ ] 2.3 Make an unreadable domain overlay give advisory to every row, plan item and automatic create, as it does to every page.
- [ ] 2.4 Wire the callers. `records_disposition` takes the lower of the note's and the target collection's value. `require_field_bounds` and the `import_draft` extension draft take the collection's value. Workflow-contract capture adds the context project's value. The keep rule keeps the vault-wide value.

## 3. Automatic create declarations

- [ ] 3.1 Let `records.create` with `automatic: true` and `add_record`'s `new_collection` declare `topics` and `project` or `projects`. Add them to the minimal manifest and its key allowlist. Resolve each topic as a domain key through the taxonomy, as `topic_carriers._topic_findings` does, and each project key through the project registry. Check at validation and again at commit. Refuse a miss, naming the closest keys and the registry that adds one.
- [ ] 3.2 Make `require_bounds` decide the create under the value from 2.2. Test a create that declares a lowered topic, one that declares a lowered project, one that declares nothing, and a topic removed before commit, on a file-only vault and on a store vault.
- [ ] 3.3 Tell the agent to declare the rows' subject, in the `new_collection` description, the import preview's draft text and the keep rule's yield sentence. Keep the tool schema budget.
- [ ] 3.4 Let an import preview without a collection take `topics` and `project` or `projects` in its `import_request`. Make `import_draft` render them into the drafted manifest, check them as 3.1 does, and mark the create `automatic` only when the value they give by the page rule is silent. Test a draft that declares a lowered topic and one that declares nothing.
- [ ] 3.5 Make every manifest revise (the file revise and `records.revise`) refuse at commit a `topics`, `project` or `projects` value that it adds or changes and that does not resolve. Name the closest keys and the route that registers one. Keep a declaration the manifest already held and name it in a finding. Test both.
- [ ] 3.6 At archive, reconcile the key list in "An automatic collection creation is bounded by the server" (change `capture-structured-work-automatically`) with this change's records requirement, whichever change archives second.

## 4. Serve

- [ ] 4.1 Extend the `capture_scopes` block for an unrestricted caller: one sentence per lowered project (key) and collection (memory reference), after the domains, with the wider lead sentence. Keep the 600-character bound, one overflow pointer and one digest. Serve the unreadable-overlay sentence only to an unrestricted caller.
- [ ] 4.2 Cache the collection part per overlay hash, vault-wide value and the presence of each listed collection id. Leave the catalogue generation out of the key. Rebuild neither `CallerView` nor the block while the key is unchanged. While the catalogue cannot answer, name every entry below the vault-wide value.
- [ ] 4.3 In `capture_carrier.scopes_current`, change the outer gate from `domains_admitted` to domains or scopes admitted. Replace the domain-only `SCOPES_CLEARED` text with one that says the settings the earlier block listed no longer apply.
- [ ] 4.4 Extend the save line for an unrestricted caller to name a project key, a collection by memory reference, or a subject its manifest declares. For a restricted caller, state only the level that binds the save, and name no project or collection. Put the line on committed row and plan-item save replies, at the top level and in diagnostics.
- [ ] 4.5 Update the inject hook's header to say the names are registry keys or memory references. Make `table_calls.CAPTURE_SCOPES_YIELD` cover every scope that the block names.

## 5. Settings

- [ ] 5.1 Make the `memory_settings` show list project and collection values for an unrestricted caller, with `applies`, `held_by` and the state. The states are in force, above the vault-wide value, overridden, stranded, could not check, and could not be read. Offer no reset for "could not check". While `project-keys.yaml` cannot be read (1.7), show every project value as "could not check", with no stranded state and no reset. Refuse `change` with a `project` then, naming the repair.
- [ ] 5.2 Make `change` and `reset` take `project` and `collection` beside `domain`, one per call. Resolve a collection by memory reference, id or exact title, and refuse not-found and ambiguity in the tool, naming candidates by memory reference. Refuse an unregistered project with its closest keys, and a value above the vault-wide value or the chain, naming the holder.
- [ ] 5.3 Make no `memory_settings` reply carry a collection title or manifest path. Make a restricted caller's show omit project and collection values without a count, and refuse its change or reset with one fixed sentence.
- [ ] 5.4 Make the domain view's text name the unreadable state with its repair and reset, matching the modified requirement.

## 6. Proof and delivery

- [ ] 6.1 Write the unit tests for each caller in 2.4 and for the block gates: a restricted caller at full release, a quote-closing collection title, and the cleared text. Also cover the save line on a row, the agent save refusal, the restore refusal, the read admission and the raw reset. Cover the settings refusals and resets, and the "could not check" state for a collection and for an unreadable project registry. Cover a restricted caller's save line and automatic-create refusal, which name no scope.
- [ ] 6.2 Run paired cases with and without this change at one draw, on the Claude subscription with no metered spend, with the Claude Code plugin and with MCP alone. Cover a lowered project, a lowered collection, a lowered domain that a collection declares, and an automatic create about a lowered subject. Add a hostile collection title and the `pattern-breaking` moves. Record each run in the eval-runs collection.
- [ ] 6.3 Read the trace of every failure in 6.2 and fix its cause. Check that the agent asks where a value is lowered, declares a subject on an automatic create, keeps unrelated material, and keeps material the person asked to save.
- [ ] 6.4 Add a user note and a release-note line. Say that project and collection values apply only on machines that run this release or later. Say each behaviour that changes on release (proposal). Rows in a collection that declares a lowered domain now ask first, and so does an automatic create that declares one. An unreadable domain settings file now also lowers rows, and blocks automatic creates and field additions until it is repaired. A manifest revise that adds an unknown topic or project key is refused. An unreadable project registry is reported.
- [ ] 6.5 After release, read the installed service's health and the settings view. In a disposable vault on the released code, verify that a project and a collection value appear in settings and activation, lower a row save, and clear on reset.
