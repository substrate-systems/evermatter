---
name: evermatter-merge
description: 'Merge duplicate, stale or conflicting notes in Evermatter while keeping history: fold together, supersede or leave alone. Use when the user asks to merge, reconcile, deduplicate or defrag notes, or asks what is stale or contradictory on a topic.'
metadata:
  skill_contract: <exomem-release>
  version: "0.2.0"
---

# evermatter-merge

This workflow builds on the `evermatter` skill. Its rules apply here and are not
repeated. If that skill is not loaded, load it; a client that cannot load it calls
`read_instructions(profile="compact")` for the portable rules. Before the first
compiled-note write of the session, read [the authoring contract](references/semantic-authoring.md);
the same file sits in the `evermatter` skill's folder, and `read_instructions(section="authoring")` serves it too.
Each call's fields are in the tool's description and in `read_instructions(topic=<tool or operation>)`.

## Purpose
Merge duplicate, stale or conflicting memory without losing history.

## When to use
The user asks to merge or reconcile notes on a topic, find what is stale, or resolve notes that disagree.

## Workflow
1. Check the `skills` that `recall_context` returned for an owner skill that covers this task. If one does, read it with `read_page` and follow its method through the steps below: it decides what to keep and where it goes.
2. Find the candidates: `list_review_items(queue="stale")` and `list_review_items(queue="contradiction")`, then `search_memory(query=...)` on the topic, with `deep=true` when the state needs synthesis.
3. Read each candidate with `read_page`, and its history with `inspect_memory(operation="review.evolution", arguments={...})` when it matters.
4. Group the findings into keep, merge, supersede or leave alone.
5. A changed conclusion: `supersede_note`, with `by` when the note that holds the newer one exists already. One outdated claim inside a note: `add_observation` with the old one in `replaces`. A slip that changes no claim: `edit_note`.
6. Two notes that say the same: keep one and replace the other by it, after the user agrees which one stays. In every link to the kept note, write its path without `.md`, never its title: equal notes often share a title, and a title link can then open the other one.
   1. Add to the kept note what only the other holds, its sources and links included (`edit_note`, `add_observation`). Do this first: the next step moves no text, and a replaced note takes no further edit. If the other has `sensitivity` classes that the kept note lacks, add them to the kept note before its text moves (`edit_note(action="set_fields", fields={"sensitivity": [...]}, ...)`): text takes the classes of the note that holds it.
   2. `supersede_note(note="<other note>", by="<kept note>", why="Says the same as the kept note.")`. Name both by path. The other stays readable, and links to it still lead to the kept note.

   When that call says that this pair cannot replace one another, as for two entity pages or a kept note that is a draft, archive the other instead:
   1. List the pages that link to it with `inspect_memory(operation="connections.inbound_links", arguments={"target": "<other note>"})`, and point their links at the kept note.
   2. Link it to the kept note with `add_observation(note="<other note>", category="fact", text="Merged into [[<kept note's path>]].")`.
   3. Move it into an `_archive` folder beside it with `manage_memory(operation="files.move", arguments={"old_path": ..., "new_path": ...})`, then set its status with `edit_note(action="set_fields", fields={"status": "archived"}, ...)`.

   After any other refusal, do what it says and repeat the call.

   Copies of one Source or Evidence file take another route: a `fold-duplicate` step in the curation flow (`curation.work_item`, `curation.propose`, preview, one confirmation, `curation.apply`). That step refuses notes.
   Afterwards, check `list_review_items(queue="unlinked")` for the page you kept.
7. Close the review items you resolved with `decide_review_item(review_item=..., decision=..., why=...)`.

## Output contract
What was kept, merged, superseded or left alone, and why.

## Save rules
History stays readable: a superseded, archived or folded page stays in the vault and links to the page that replaced it. Sources and Evidence never change.

## Memory connectors
Each result's `store` block names the Evermatter that answered. When the user names a different Evermatter, use the connector they named; if it is unavailable, say so plainly and write nothing elsewhere. When you confirm a save, name the vault shown in `user_summary`.
If the user names no destination, try the default connector first, even if it is read-only. Only a `VAULT_READ_ONLY` refusal with `error.primary` can redirect the save.
Check `read_instructions` on candidate connectors. Send the refused call once, only where `store.vault_id` matches `error.primary.vault_id` and `store.read_only` is absent or false. Never guess by name. If none matches, tell the user and write nothing elsewhere.
Report every other failed write, a failure at the primary included. Never send its content through another memory connector.
Without a choice or default, check each connector's `store`; a connector you only read from is not a default. If writable connectors show different `store.vault_id` values, ask which to use before writing.

## Mistakes to avoid
Do not delete memory. Do not treat closeness of meaning as a contradiction by itself. Do not merge notes that answer different questions.
