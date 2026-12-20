## 1. Store and writer

- [ ] 1.1 Add a `capture-scopes` registry spec and adapter beside `topic_carriers.py` and `homes.py`. Ship an empty pack at `vocabulary/packs/core/capture-scopes.yaml`. Declare the attributes `kind` (closed set `project` and `collection`), `match` and `proactive_capture` (range from `envelope.RANGES`). Make `kind` and `match` immutable, with one entry per kind and match, and set a cap.
- [ ] 1.2 Give `RegistrySpec` an owner-only flag. Make `vocabulary.contract.save` refuse every save without `owner_setting` on such a registry, and name `memory_settings`. Keep restore available, and make its receipt name each scope whose value it sets, changes or drops.
- [ ] 1.3 Add `CallerView.scopes_admitted`, admitted only at full release, as the project registry is.
- [ ] 1.4 Keep the manifest's declared `topics`, `project` and `projects` raw on the parsed `CollectionManifest`, without changing what the parser accepts or refuses.

## 2. Resolver (unit tests first)

- [ ] 2.1 Write the unit tests for the resolver: the lowest along every chain, with no raise; a page with a project value; a row with the collection value and the manifest's subject; a plan item; an unreadable overlay; an unquoted `off`; a project key the registry no longer holds; a stranded collection value; resolution once per call and collection.
- [ ] 2.2 Extend `capture_scopes` with the project value for a page, `value_for_row(manifest)`, and the workflow context's project value. Read cached snapshots of the overlay and the project registry. Treat an unreadable overlay and an unreadable entry as design D2 says.
- [ ] 2.3 Callers: `records_disposition` takes the lower of the note's and the target collection's value; `automatic_collection.require_field_bounds` and the `import_draft` extension draft take the collection's value; workflow-contract capture adds the context project's value. Keep the vault-wide value for the automatic create, the table keep rule and a create draft.

## 3. Serve

- [ ] 3.1 Extend the `capture_scopes` block with project and collection sentences under the D3 gates. Name a collection by its record reference and its catalogue title as one bounded, quoted line. Order domains, projects, collections within one bound, one overflow pointer and one digest. Serve the unreadable-overlay sentence to a caller with `scopes_admitted`.
- [ ] 3.2 Extend the save line to name a project key or "this collection" as the caller's view admits. Put the line on committed row and plan-item save replies, at the top level and in diagnostics.
- [ ] 3.3 Update the inject hook's header for record references and quoted titles. Make `table_calls.CAPTURE_SCOPES_YIELD` cover every scope that the block names.

## 4. Settings

- [ ] 4.1 Make the `memory_settings` show list project and collection values with `applies`, `held_by` and the state (in force, above the vault-wide value, overridden, stranded, could not be read). Show a collection by title and reference.
- [ ] 4.2 Make `change` and `reset` take `project` and `collection` beside `domain`, exactly one per call. Check admission before resolving a name. Refuse an unregistered project with the closest keys, a hidden or missing collection as not found, an ambiguous title with its candidates, and a value above the vault-wide value or the scope's chain, naming the holder. Allow a reset of a stranded value and of a value that could not be read. Keep the tool schema budget.
- [ ] 4.3 Make the domain view's text name the unreadable state with its repair and reset, matching the modified requirement.

## 5. Proof and delivery

- [ ] 5.1 Write the unit tests for each caller in 2.3, the block gates (restricted caller, hidden collection, multi-line title), the save line on a row, the agent save refusal, the settings refusals and resets, and the restore receipt.
- [ ] 5.2 Replay mixed cases with the Claude Code plugin and with MCP alone: a lowered project, a lowered collection and a lowered domain that a collection declares. Include a hostile collection title and the `pattern-breaking` moves. On both clients, check that the agent asks where a value is lowered, keeps unrelated material, and keeps material the person asked to save.
- [ ] 5.3 Add a user note and a release-note line: project and collection values apply only on machines that run this release or later.
- [ ] 5.4 After release, read the installed service's health and the settings view. In a disposable vault on the released code, verify that a project and a collection value appear in settings and activation, lower a row save, and clear on reset.
