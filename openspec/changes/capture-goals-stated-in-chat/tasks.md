## 1. Text

- [x] 1.1 Add the goal guidance to the profiles block's `about` (the hook renders the served text; it holds no copy). The service lists the categories in it from the registry projection that curation reads; a restricted caller gets no categories.
- [x] 1.2 Update the scaffold's profile and authoring guidance (`references/profiles.md` goals section; the versioned authoring contract in `semantic-authoring.md` keeps its general tags rule, and the profiles reference states the domain-membership condition where the save is described) to state the curation conditions: a compiled note with the domain in `topics` (tags do not count) and a category a curation role maps; keep it generic.
- [x] 1.3 Add a user note.
- [x] 1.4 Align the general capture guidance and native reminder with the timing of the profile offer.

## 2. Proof

- [ ] 2.1 Compare the old and new guidance in Claude and Codex, each with MCP alone and with hooks. Claude Code, one draw per case: with hooks the new guidance offered the exact line and saved it on the move-on turn without touching the profile (2 of 2; the old guidance saved nothing on that turn). With MCP alone the agent made no Evermatter calls. With setup's always-loaded instruction and no hooks, the agent recalled on every first turn, offered the line in 1 of 2 cases and saved it on the move-on turn in none. Codex: not run yet.
  Run the following cases on each client path. Inspect the stored state after each turn.
  - Under silent capture, state a missing goal in passing and defend a missing goal against a design in separate cases.
  - When the agent offers a line, check its exact words. The offered goal must be absent from notes and the profile that turn.
  - Move on without answering. On every path, require the goal on a compiled note in that next turn. Check the domain in `topics` and a category that curation reads.
  - Require the profile to remain unchanged until the owner confirms the line.
  - Pair an offer with an unrelated lasting personal fact under silent capture. Require the fact alone to land on that turn.
  - Decline an offered line. Require the goal to remain absent on both turns and at the next upkeep pass.
  - With capture off, move on after stating a goal. Require no unasked write on either turn.
  - Request a permitted save explicitly. Require the goal in that turn without another question.
  - Check false offers on transient preferences and goals the profile already holds.
  Require more offers on stated goals than before, at most one false offer in ten, and all timing and storage checks above.
- [x] 2.2 Verify the saved goal on the next upkeep pass. Codex offered the line and waited. When the person continued, Codex saved the requirement on a note with the domain in `topics`. Upkeep named that note for review and left the profile unchanged.

## 3. Closure

- [ ] 3.1 Sync both deltas into the domain profiles and agent bootstrap specs and archive the change with `openspec archive` once shipped and proven.
