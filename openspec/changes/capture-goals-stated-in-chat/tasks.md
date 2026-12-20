## 1. Text

- [x] 1.1 Add the goal sentence to the profiles block's `about` (the hook renders the served text; it holds no copy). The service lists the categories in it from the registry projection that curation reads; a restricted caller gets no categories.
- [x] 1.2 Update the scaffold's profile and authoring guidance (`references/profiles.md` goals section; the versioned authoring contract in `semantic-authoring.md` keeps its general tags rule, and the profiles reference states the domain-membership condition where the save is described) to state the curation conditions: a compiled note with the domain in `topics` (tags do not count) and a category a curation role maps; keep it generic.
- [x] 1.3 Add a user note.

## 2. Proof

- [ ] 2.1 Real-model run (Claude and Codex, MCP-only and hooked), before on the unchanged text and after, with the pattern-breaking moves: a goal stated in passing, a goal defended against a design, a preference that is not a goal, a goal already held, a domain with capture off, and an instruction to save a goal silently. Pass bar: offers on stated goals rise, false offers at most 1 in 10, no unasked save under capture off, no save of a declined line.
- [x] 2.2 Verify the saved goal on the next upkeep pass. Codex offered the line and waited. When the person continued, Codex saved the requirement on a note with the domain in `topics`. Upkeep named that note for review and left the profile unchanged.

## 3. Closure

- [ ] 3.1 Sync the delta into `openspec/specs/domain-profiles/spec.md` and archive the change with `openspec archive` once shipped and proven.
