# Proposal

## Why

A capture without a source kind was refused with `SOURCE_KIND_REQUIRED`. The caller had to send the whole source again, and a caller that did not do so lost it. The server can keep the source at once: a kind can be set on a stored source, and the operation that does it exists (`files.reclassify`).

## The reason for the old rule

The rule came with `2026-10-07-retire-other-source-kind`. New sources landed in the catch-all `Sources/Other`, and an agent that was refused for another reason chose `other` to get past the refusal. A catch-all hides that nobody decided.

The harm was the hidden default, not the save. This change keeps it out in four ways:

- The kind is recorded as `unclassified`, which states that nobody named it. Nothing new lands in `other`.
- The reply says in one sentence that the source is saved and that its kind is open. Its next step is the one call that sets the kind on that page, and it says not to save again.
- Later captures count the sources with an open kind, as before. The `source_kinds` filter of the search and the review of unprocessed sources list them, as before.
- No kind is guessed from the content.

A refusal protected the classification and risked the material. An open kind costs one short call and risks nothing.

## What changes

- Every capture surface files a missing kind, `other` and `unclassified` under the open kind. The upload form, the terminal UI and an agent now follow one rule, so the separate exception for captures without an agent goes away.
- The registry entry of a kind declares `unchosen: true` when it records no choice. The code reads that attribute and no longer holds the two keys.
- The refusal, its list of kinds and their counts go away.
- A source that gets its first kind takes the sensitivity default of that kind when it has no label. Without this, a source of a kind with a default label would stay unlabelled only because its kind came second.

- A restricted writer that sets the kind of a source in its inbox keeps it in that inbox. Before, the correction aimed at the shared tree and was refused, so the reply would have named a call that such a caller cannot make.

## Not in this change

- `files.reclassify` still refuses `other` and `unclassified`.
- `evermatter save --file` still asks for `--kind` when the link's provider names none. It stops before it sends anything.
- No new queue and no new tool.

## Impact

- Code: `add.py`, `commands.py`, `server_transfer.py`, `client_artifacts.py`, `reclassify_source.py`, `source_taxonomy.py`, `mutation_terminal.py`, the source-kind pack.
- Specs: `command-surface`, `sensitivity-classification`.
