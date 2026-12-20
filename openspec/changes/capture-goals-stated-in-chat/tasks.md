## 1. Text

- [x] 1.1 Add the goal guidance to the profiles block's `about` (the hook renders the served text; it holds no copy). The service lists the categories in it from the registry projection that curation reads; a restricted caller gets no categories.
- [x] 1.2 Update the scaffold's profile and authoring guidance (`references/profiles.md` goals section; the versioned authoring contract in `semantic-authoring.md` keeps its general tags rule, and the profiles reference states the domain-membership condition where the save is described) to state the curation conditions: a compiled note with the domain in `topics` (tags do not count) and a category a curation role maps; keep it generic.
- [x] 1.3 Add a user note.
- [x] 1.4 Align the general capture guidance and native reminder with the timing of the profile offer.

## 2. Proof

- [ ] 2.1 Compare the old and new guidance on Claude and Codex, each with MCP alone and with hooks. Include stated and defended goals, a transient preference, a held goal, capture off, a declined line and an explicit save. Check the stored state after the offer and after the next user message on every path. Require more offers on stated goals, at most one false offer in ten and no automatic write on the offer turn. Require no unasked write with capture off and no write for a declined line. Verify a permitted explicit save in the requested turn.
- [x] 2.2 Verify the saved goal on the next upkeep pass. Codex offered the line and waited. When the person continued, Codex saved the requirement on a note with the domain in `topics`. Upkeep named that note for review and left the profile unchanged.

## 3. Closure

- [ ] 3.1 Sync both deltas into the domain profiles and agent bootstrap specs and archive the change with `openspec archive` once shipped and proven.
