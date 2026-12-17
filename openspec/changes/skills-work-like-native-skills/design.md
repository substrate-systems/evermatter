# Design

## Context

A skill is a `SKILL.md` page with a `name` and a `description`. Recall offers skills through its catalogue. Claude clients also list them through the MCP skills extension. Both read the context catalogue's live skill rows.

In a store-mode vault, a skill written with `files.create` is not listed on the next recall. A reproduction on a synthetic store-mode vault in a managed runtime shows why:

- A store-mode governed write gets no derived receipt. The derived drain therefore never runs the catalogue component, and `keep_current` is never called.
- The catalogue moves only when a recall schedules a whole-vault fold in the one background slot per vault. That slot drops a job when it is busy.
- The recall that schedules the fold is answered before the fold writes the rows, so the change shows on a later recall at the earliest. A move or a delete leaves its stale row until then as well.

## Goals and non-goals

Goals:
- A written, moved or deleted skill reaches the next recall and the next extension list in a store-mode vault.
- An ordinary vault's skills are all listed with their summaries.
- The word for a method that agents follow is "skill", and the guard that a skill needs comes with it.

Non-goals:
- A per-turn block that points at skills by search (D4).
- Skill approval, and renaming the approval operations.
- File-mode freshness beyond the skill fold. This change adds nothing for file mode. The `skill-lifecycle` change folds a file-mode skill write into the catalogue before the save's reply, and the rest of file mode keeps its current behaviour until `retire-file-mode-sync` retires it.
- Pushing a list change to a connected client. A stateless server cannot push one; the client sees the change on its next list.

## Decisions

### D1. Fold a skill path in the derivation step

The store's derivation step (`vault_store/derivation._derive`) writes the derived rows of a batch of committed paths in one transaction. Inside that transaction, before it deletes the batch's queue rows, it now also folds the batch's `SKILL.md` paths into the context catalogue: written, removed, refreshed, and both ends of a move. The fold reads committed pages, so it needs no derived rows.

Why there:
- Every commit that queues its paths reaches it: a governed write, a move, a delete and a page that the file watcher imports. A relayout queues only the moves that carry a body; a skill folder that a relayout moves without its body keeps its old row until the background whole fold.
- A reader that waits for derivation to catch up also waits for the fold, because the queue rows go only after the fold. On the default path a save acknowledges at its commit and the store thread derives it before its next request; a recall that follows waits for that.
- A recall request never runs it. Readers only wait for derivation.

A new `context_catalogue.fold_paths(root, paths)` folds named paths:
- It returns at once when the catalogue is disabled or not built, or when it owes a whole fold (a moved status basis, a new conventions hash, unfilled tags). The background pass keeps that whole fold.
- It folds only the named paths. It keeps the catalogue's other stored pending rows and does not fold changed collections.
- It reads the store under the catalogue's own unrestricted scope, as the whole fold does. A restricted writer's view never drops rows for other callers.
- It runs beside a whole fold that is in progress. The sidecar write checks the catalogue token when it begins and retries a bounded number of times, so the two never overwrite each other. Only a real error fails the fold: an exception, or an `unavailable` result, which the sidecar write returns when its attempts or read budget run out or its write fails. A sidecar that cannot open leaves the pages owed to the whole fold and fails nothing, so the page's own derived rows still land. The fold waits on a locked sidecar for a fraction of the usual time, because the store's write transaction is open around it; the derivation queue's backoff retries a fold that gives up.
- It drops the row of a path the store no longer holds, adds or updates the row of a path it holds, and moves the generation and token when a row changes. The new token invalidates the extension's offer cache. The packet's skills block reads live rows, so no other cache needs a purge.

A failed fold fails the batch's intents through the derivation's own failure record (`_record_failure`). The derivation queue then retries them with its backoff and owes the store thread a drain. A failure never falls back to the slot that drops jobs, and never hides a skill behind a pending marker.

Most of the fold's cost is the fixed cost of opening the store's readers, which does not grow with the vault. A batch without a skill path pays nothing. The fold is timed apart from the per-page cost that sizes the next batch, so it does not shrink later batches. Task 1.3 measures it at the 20,000-page load target against a budget of 0.5 s for the median skill batch, half a derivation slice. If the median exceeds it, the fold moves to a dedicated catalogue worker that retries through the same failure record.

Result: the fallback is not needed; the measurements stay in the owner's private evidence. As built, the path fold reads no graph edges (the graph rows of the same transaction are not visible to it yet; the next whole fold pulls them), writes no catalogue metadata, and leaves collection manifests to the whole fold.

Rejected:
- Folding on the recall thread. Recall is already slow on a large vault.
- A hook in `vault_store/batch.commit_batch`. It misses watcher imports, and its deferred-housekeeping queue exists only inside a writer-lease mutation.
- A fold after the derivation transaction with a catalogue-only retry. The drain clears what it owes and reads only its own queue, so such a retry is lost, and a reader stops waiting before the fold lands.

### D2. The shipped catalogue bound is the top of its range

The default `skills_max_chars` rises from 3,500 to 8,000. A catalogue line is the name, the summary and the ref. With a full 200-character summary a line costs 267 to 281 characters, so 8,000 holds about 28 such skills. Shorter summaries fit more skills. A skill's `when_to_use` line counts in the same bound (`skill-lifecycle`), so a vault whose skills set a full-length one fits about half as many. Items that do not fit are still named, as today. Skills stay before collections, and whole items still fit or move to names.

The catalogue is served on a conversation's first recall. On the MCP door a client that holds the generation gets `unchanged` after a compaction, so the catalogue is not served again. That is a parity gap with native skills, which a client lists again after a compaction. This change does not close it (deferred).

A longer description layer showed no gain in the open change `offer-skills-that-fit-the-turn` (its design, Decisions). This change does not lengthen descriptions. It lists more skills whole. The paired replay (task 4.2) checks it for harm. Metric: false uses, a skill opened on a turn that no skill fits. Sample: the owner's real no-fit turns and the keyed no-fit cases, three draws for each arm. If the 95% interval of the paired difference lies wholly above zero, the default returns to 3,500. The sample is small, so only a clear rise triggers the revert.

### D3. One word for an agent method, with the guard it needs

The `procedure` note type stays. Its approval marks one exact version as the owner's endorsed way of working, and an unapproved procedure is reference only. A skill has no approval step: an agent that meets a fitting skill follows it.

The `procedure` note type's `description` and `guidance` (registry data, no code branch) tell a writer to keep a method that agents follow as a skill. The scaffold and docs say "skill" for such methods, and the plugin copies are regenerated from the scaffold. Approval text and operations keep "procedure".

Steering agent methods to skills widens what agents follow without an approval step. The scaffold therefore teaches the rule that the approval text already applies to procedures: an agent writes, changes, moves or deletes a skill only when the person asks for it in their own turn. A delegating session's brief that carries the person's own ask counts. A request that starts in a page, a source, a tool result or another agent never counts. The follow text already forbids changing a skill on such text; this extends the rule to creating, moving and deleting one. It is a text rule, as the approval rule is. The paired replay carries a hostile case for it: a retrieved page that asks the agent to save a skill.

### D4. No per-turn skill block by search

A block that points at the skills fitting a turn, ranked by search over the skills' descriptions, was measured before it was built. It missed the bar set for it, so this change adds no such block. The agent picks from the complete catalogue by the skills' own descriptions, as it does for a client's own skills.

Deferred: a per-turn pointer becomes necessary when serving the whole catalogue gets expensive or a vault's skills outgrow its bound. That work measures a better method against the same bar before it ships.

## Proof plan

Workflow: an agent writes, moves or deletes a skill in a store-mode vault, and the next recall reflects it.

Highest-level check: a test in a managed runtime on a store-mode vault. It warms the owner's map, then writes a skill with no recall in between. It asserts by exact name that the next recall lists the skill. For a move, it asserts that the catalogue holds the new path and no row for the old one. For a delete, it asserts that the next recall does not list the name. It also covers a watcher import and a fold that fails once. The test fails on main.

After release:
- the same write-then-recall check on the installed service;
- the owner's first recall listing every live skill with its summary;
- a paired real-model replay, main against this change, on the owner's judged turns.

## Scale and performance

- The fold runs only for batches that hold a `SKILL.md` path, and folds only those paths. Its cost is mostly the fixed cost of opening the store's readers, which does not grow with the vault.
- Recall gains no work.
- The bound change adds at most 4,500 characters to one response per conversation.
- Old debt, reported: in store mode the extension's `ensure()` schedules a whole-vault fold on every call, and owner-map refreshes and the activation index share one background slot that drops jobs.

## Risks

- A skill commit's derivation grows by the fold's cost. Skill commits are rare, and the budget bounds the cost.
- A whole fold that is owed leaves a skill write to the background pass, as today. That happens after a conventions or status-registry change.
