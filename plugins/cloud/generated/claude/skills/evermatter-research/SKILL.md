---
name: evermatter-research
description: 'Research a focused question with Evermatter: check what is already known, gather and keep sources, and save attributed findings. Use when the user asks to research, investigate, compare options, check a claim, or dig deeper into a topic.'
metadata:
  skill_contract: 9c85d9ee4bc24f7992e3a3e79ac1272fe8dfc527e6c3397a714f0e4d236f0ddd
  version: "0.2.0"
---

# evermatter-research

This workflow builds on the `evermatter` skill. Its rules apply here and are not
repeated. If that skill is not loaded, load it; a client that cannot load it calls
`read_instructions(profile="compact")` for the portable rules. Before the first
compiled-note write of the session, read [the authoring contract](../evermatter/references/semantic-authoring.md);
the same file sits in the `evermatter` skill's folder, and `read_instructions(section="authoring")` serves it too.
Each call's fields are in the tool's description and in `read_instructions(topic=<tool or operation>)`.

## Purpose
Answer a focused question and save what should compound.

## When to use
The user asks to research a topic, compare options, investigate a claim or save findings from a research pass.

## Workflow
1. Start from memory: `recall_context(turn=<the request>)` if this conversation holds no context for the subject, then `search_memory(query=...)` for prior conclusions and sources. Check the `skills` that `recall_context` returned for an owner skill that covers this task. If one does, read it with `read_page` and follow its method through the steps below: it decides what to look for and where it goes.
2. Gather external sources only as needed. Keep each one that a finding rests on with `save_source` (`files` for a document, `content` for text). Take a document's title, authors, year, venue and DOI from the document itself; compare them with the reply's `identity` block and fix a mismatch with `options={"correction": ...}`; a document that cites the work is not the work. Set `document_form`; label an abstract or citation record as such.
3. Attribute each finding to its source and keep evidence apart from interpretation.
4. Write the result with `create_note` as a research note unless another type fits better, with every kept source in `sources` and the related notes you found linked.

## Output contract
Findings, cited sources, limits, the saved note and follow-up questions.

## Save rules
Save findings that answer the question, change a decision or create reusable context. Keep attribution explicit.

## Memory connectors
Each result's `store` block names the Evermatter that answered. When the user names a different Evermatter, use the connector they named; if it is unavailable, say so plainly and write nothing elsewhere. Never tell the user a write landed in a store other than the one `user_summary` names.
After a `VAULT_READ_ONLY` refusal with `error.primary`, send the refused call once, only through the connector whose results show that `vault_id` as `store.vault_id` and do not show `store.read_only: true`. If no connector shows that id, tell the user and write nothing elsewhere.
Report every other failed write, and never send its content through another memory connector. When the writable connectors that could hold an item show two or more `store.vault_id` values and the user has not said which, ask which one before the first write. A connector whose results show `store.read_only: true` is not writable.

## Mistakes to avoid
Do not research from scratch before checking memory. Do not save a source list without synthesis. Do not hide uncertainty or gaps in the sources.
