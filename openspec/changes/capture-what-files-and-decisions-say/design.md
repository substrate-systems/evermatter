## Context

The saving agent knows what a file shows, which subject a save belongs to and whether a decision replaces an earlier one. The server knows the registries, the person's collections and what is already in force. Today neither side passes on what it knows: Evidence titles are the file name, only `save_source` takes a domain, and a newer decision in another note leaves the older one in force.

Sources: the Continual Orchestration Bench (arXiv:2612.00604v1) shows that policy shocks and lossy corrections defeat agent memory, and recommends action-level currency checks. Letta's "Evaluating Memory in Production Agents" separates memory generation from memory use; this change improves generation.

## Decisions

### The agent names the file; the description is the fallback

For a call that saves one file, `save_evidence` takes an optional `title`. The page title is that `title`; else the first sentence of `description`, cut at a word boundary within the title limit; else `Evidence: <file name>` as today. A call with several files keeps each file's name, because one caption applies to every file in the call and one title would make the pages indistinguishable.

- Rejected: a required `title`. Upload completions and older clients send none.

A title from `title` or `description` counts as set by capture. Media extraction keeps it: the re-render that rebuilds the heading (`media_processing._SIDECAR_BOILERPLATE_RE`) replaces only the `Evidence:` and `Source:` headings that capture did not set. Where capture set none and extraction produces a caption, extraction may set the title once; desktop media ingestion owns that step and agrees its wording.

### A domain on every save tool, landing where the settings read it

`create_note` and `save_evidence` take `domain`, as `save_source` does. The key lands in the page's `topics`, the field that the capture and recall settings read (`vocabulary_topics.page_domain_origins`), so the person's per-domain settings reach the save. Task 1.1 checks whether `save_source` writes `topics` today and makes it do so.

A key that the registry lacks is registered on first use, as `save_source` does today: the vocabulary stays open, and the person never has to manage it. A key that is a near miss of a registered one (`DOMAIN_NEAR_MISS`, `add.py`) is refused at the three tools' entry, naming the registered key to send instead. The shared resolver is not changed, so link acquisition, adoption and reclassification keep their behaviour.

- Rejected: refusing every unregistered key. It closes an open vocabulary that the canonical spec keeps open, and asks the person to manage it.

### The server finds candidates; the agent supersedes on the old page

A save whose category carries the registry trait `standing` (a decision, a rule) gets, in its reply, up to three earlier `standing` units that are still in force and sit on pages sharing a domain, project or topic with the save, as `possible_supersedes` with a ref and one line each. Retrieval ranks them within that shared subject; a save with no domain, project or topic gets none.

When the new rule replaces one of them, the agent writes the new rule with `edit_note`'s `supersede_observation` on the earlier unit's page. Recall already reads that same-page edge: the old unit stops counting as in force, and the standing rule carries what it replaced ("A Standing Rule Carries The Rule It Replaced"). A note that the save also produces links to the replacing unit and holds no second copy of the rule. When the earlier page is not writable for the caller (a Source, a read-only or restricted page), or the agent is unsure the new rule replaces the old one, the agent names the candidate to the person instead.

No new argument: the edge is the existing same-page supersession.

- Rejected: a cross-page `supersedes` link. Recall applies supersession on the same page only, deliberately, because an edge on another page may sit on a page the reader cannot see (`working_set_currency.py`). Recall accuracy keeps cross-page reading deferred, with itself as owner.
- Rejected: superseding automatically on similarity. Two decisions on one subject can both hold.
- Rejected: no server help. Agents rarely search before saving, which is how an older and a newer decision on one subject stay in force together.

The supersession reference keeps its rule for claims: a refuted claim keeps its verdict and is not superseded. It adds that a decision, rule or plan that the person replaces is superseded on its own page. The capture check names standing choices, not "conclusions".

### Files bring their rows through the reply

The `save_evidence` reply lists up to three collections that share the save's domain or project, ranked by how well their description and fields match the file's description, as `record_candidates`, with the line "If the file shows a row for one of these, add it now with add_record". A save with no domain or project lists none. No list of kinds lives in code. The capture skill says the same in its file step.

### A named place is part of its event

The capture skill's event step says to keep a named venue in the event's row, in a declared field or `new_fields`, or in the event's note line. Skill text only; no code.

## Proof

Iterate runs on the incidents runner, Claude Code actor, one draw per arm, main against branch, each with a tool-argument oracle; admission of each new case at three draws:

1. A meal photo with a caption, in a vault with a meals collection in the same domain: the Evidence page title says what it shows, and a row lands in that collection.
2. A newer decision on a subject with an older one in force on another page of the same domain: the agent supersedes the older unit on its own page, and recall then serves the new rule with what it replaced.
3. A note about a registered subject: its `topics` hold the registered key. A near-miss key is refused and corrected in the same turn.
4. An event at a named place: the place lands in the event's row.

Then the read-only recall measurement that found the Evidence gap runs again with its own method on saves made after the release, by its owner (continuity discovery).

## Risks

- A near-miss domain is refused where it used to be registered as a near duplicate. The refusal names the key to send.
- Each save with the `standing` trait runs one bounded retrieval within its shared subject (three candidates). The cost is a recall-sized query on a minority of saves.
