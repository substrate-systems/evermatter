## Why

A release that raises `semantic_index.PARSER_VERSION` makes the store derive every stored page again. Until that pass reaches the last page, search refuses with `RETRIEVAL_INDEX_WARMING` and recall reports that memory is unavailable. Readiness gives the installer and supervisor no indication of the outage. The incident on 2026-12-15 exposed this gap.

A parser pass walks pages in path order and preserves the page content. Readers can use that content while the pass updates the derived rows.

Two further causes make the outage long. Each 32-page batch of the pass rereads every page's path and title and rebuilds the link resolver, so the cost of the whole pass grows with the square of the page count. And the parser version also restarts the pass for changes that alter no semantic unit, such as a new admission-facts version.

## What Changes

- Search, recall and other answer reads serve the snapshot's rows during a parser pass. A parent whose stored summary predates the running parser returns as a page hit, and its units are left out, so a stale unit identity never surfaces. The answer carries the existing registry notice, the pass's progress and a `parser_pass` degraded marker.
- While the pass runs, negative filters cannot rely on missing edges. An unread answer cannot make a question look open. Counts that depend on incomplete rows stay unknown.
- Edits, unit moves, corrections and category removal check the parser before relying on any result, including an empty set of references.
- `/health/ready` reports the pass state without changing the readiness verdict. Probes with proven loopback origin also receive progress when known. The unattended upgrade reports the pass and finishes.
- The registry pass reuses the link resolver and its page count across batches. A refresh that preserves the paths and titles shares the existing maps.
- This change amends the scenario "A parser upgrade never becomes an exact empty answer" of the active change `make-epistemic-language-dynamic` to the partial-not-exact contract.

## Capabilities

### Modified Capabilities

- `live-index-freshness`: recall stays available while a parser pass runs; the registry pass reuses its link resolver across batches.
- `install-readiness`: readiness reports a running parser pass without changing readiness status (new requirement).

## Impact

- Code: `find.py`, `lexstore.py`, `semantic_index.py`, `epistemic_graph.py`, `unit_edges.py`, `unit_embeds.py`, `vocabulary/usage.py`, `vault_store/read.py`, `vault_store/rederive.py`, `vault_store/derive.py`, `vault_store/resident_catalogue.py`, `runtime_readiness.py`, `scripts/_unattended-upgrade.sh`.
- Behaviour: after a parser bump, recall answers at once with a notice instead of refusing until the pass ends. Write-side checks are unchanged.
- A release that raises the owner schema together with the parser serves the same way, provided the stored owner objects are at or past a declared floor whose readers can answer. A store older than the floor still refuses.
