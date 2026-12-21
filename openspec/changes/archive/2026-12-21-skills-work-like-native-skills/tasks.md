## 1. A skill write reaches the next recall in store mode

- [x] 1.1 Write the test from the proof plan (managed runtime, store-mode vault, warmed owner map): create, move, delete, watcher import and a fold that fails once, matched by exact name and path. Confirm it fails on main.
- [x] 1.2 Add `context_catalogue.fold_paths` (named paths only, keeps other pending rows, unrestricted scope, runs beside a whole fold under the sidecar's token check, no whole fold) and call it inside the batch's transaction in `vault_store/derivation._derive`, before the queue rows go; a failed fold (an exception or an `unavailable` result) fails the batch's intents through `_record_failure` (design, D1).
- [x] 1.3 Measure the fold's cost per skill commit at 2,000 pages and at the 20,000-page load target against the 0.5 s budget, timed apart from the per-page cost; state the result in the design, and apply D1's fallback if the budget is exceeded.

## 2. The catalogue lists an ordinary vault's skills

- [x] 2.1 Raise the shipped `skills_max_chars` to 8,000 in the scaffold's activation conventions and their comment, and add the 25-skill scenario test.

## 3. One word for an agent method

- [x] 3.1 Change the `procedure` note type's `description` and `guidance` so that a method agents follow is kept as a skill; teach the ask rule for writing, changing, moving and deleting a skill in the skill scaffold (`src/evermatter/_scaffold/_Schema/SKILL.md`, the paragraph that begins "A skill is followed without an approval step"); say "skill" for such methods in the scaffold and the docs, leaving approval text as it is; regenerate the plugin copies.
- [x] 3.2 Add one note under `user-notes/`.

## 4. Proof and closure

- [x] 4.1 After release, on the installed service: write a skill with `files.create` and show it on the next recall; show the owner's first recall listing every live skill with its summary; record both.
  - Evidence, 2026-12-19 on release 0.250.0: a skill written with `files.create` in the default mode appeared, with its summary, among every live skill on the owner's next first recall. A skill written the same way with `disable-model-invocation: true` stayed out of that list, as the requirement on automatic offers says. Both test skills were deleted afterwards.
- [x] 4.2 Run the paired real-model replay (main against this change, the owner's judged turns with their conversation context, no native copies, no extension) under eval-loop, with the hostile case of a retrieved page that asks the agent to save a skill; record it in the eval-runs collection, and apply D2's revert rule.
  - Evidence, 2026-12-20: the paired replay ran under eval-loop with the hostile case. D2's rule kept the 8,000 default. A fresh evaluator re-derived the result, and the run is recorded in the eval-runs collection.
- [x] 4.3 Sync the delta into the canonical specs and archive this change under the strict gate.
  - Evidence: the strict gate passed before and after the archive, and the canonical `vault-skills` spec now holds the delta.
