# Proposal

## Why

A person's standing goals for a subject reach an agent as the `domain_profiles` block of `recall_context`. Two gaps remain in that block:

- A served profile does not say which project it came from. A person or agent cannot tell whether the goals belong to the work at hand.
- When neither selection reading can run, for example while the store rebuilds, the block is `unavailable`, even when the request names its project through `repository` or `workspace`.

## What Changes

- **Each profile names its project.** A served or omitted profile entry that a working subject brought carries `subjects`, a list of `{label, how}`. `how` is `repository`, `workspace` or `folder` (a working-folder key that the project lists). An entry the turn picked on its own, or an ancestor, names no project.
- **A known subject's goals survive an unrun selection.** When neither selection reading can run, the working subject's profiles are still served, with `selection: none`. The block is `unavailable` only when no working subject's domain has a profile page the caller sees.
- **The gap stays visible.** In that case the reply's `limits` says that the turn's own topics were not checked and only the project's goals are shown. The limit comes from the full block, so a held, `unchanged` profile still carries it.

## Capabilities

### Modified Capabilities

- `domain-profiles`: per-entry project names; profiles served for a known subject when no selection reading ran, with a limit that says so.

## Impact

- **Code.** `src/evermatter/domain_profiles.py` (per-entry names and the unrun selection), `src/evermatter/context_views.py` and `src/evermatter/vocabulary_topics.py` (working subjects with how they were found), `src/evermatter/project_keys.py` (the project's label and how each binding matched), `src/evermatter/recall_summary.py` (the limit; the compact reply keeps the per-entry names).
- **Tool schemas.** None change.
- **Privacy.** Only an entry the caller sees can name a project, so a hidden profile leaves no trace that its project exists.
- **Hooks.** No change.
