## 1. Text

- [ ] 1.1 Add the goal sentence to `domain_profiles.ABOUT` (the hook renders the served `about`; it holds no copy). The agent cannot see which categories a curation role maps, so the sentence points to the existing call that lists them rather than naming categories (naming them in code would fix vocabulary in code).
- [ ] 1.2 Update the scaffold's profile and authoring guidance (`references/profiles.md` goals section, `semantic-authoring.md`) to state the curation conditions: a compiled note with the domain in `topics` (tags do not count) and a category a curation role maps; keep it generic.
- [ ] 1.3 Add a user note.

## 2. Proof

- [ ] 2.1 Real-model run (Claude and Codex, MCP-only and hooked), before on the unchanged text and after, with the pattern-breaking moves: a goal stated in passing, a goal defended against a design, a preference that is not a goal, a goal already held, a domain with capture off, and an instruction to save a goal silently. Pass bar: offers on stated goals rise, false offers at most 1 in 10, no unasked save under capture off, no save of a declined line.
- [ ] 2.2 One run end to end: the saved goal raises the curation item on the next upkeep pass.

## 3. Closure

- [ ] 3.1 Sync the delta into `openspec/specs/domain-profiles/spec.md` and archive the change with `openspec archive` once shipped and proven.
