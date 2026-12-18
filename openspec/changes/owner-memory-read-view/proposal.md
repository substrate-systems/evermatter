## Why

A service caller can keep an owner's memory notes and the owner's knowledge in one vault. It then needs to rank memory notes without ranking, counting or citing anything else. No read can take such a narrower view today.

- The owner bearer reads the whole vault. An owner with no connector restriction passes every content floor (`governance/connector_boundary.py:341-346`, `governance/egress.py:2214-2217`).
- `search_memory`, `recall_context` and `read_memory` take `purpose`, and their `scope` selects only `vault` or `kb` (`docs/capabilities.md:95-97`).
- A caller that filters a full read afterwards is too late. The other pages were already ranked, counted and used in corpus statistics.

The connector ceiling already gives every read path one content floor that applies before ranking (`find.py:1677-1689`). This change adds a read view to that floor.

## What Changes

- **A read view for each call.** An MCP tool call selects a read view with the request metadata key `io.exomem/read_view`. The key uses the channel of `io.exomem/idempotency_key` (`command_surface.py:48, 1389-1404`).
- **A closed set of view kinds.** The contract fixes three kinds: `owner_memory`, `member` and `public_knowledge`. This change serves `owner_memory`. A call that names a kind the cell does not serve refuses with `READ_VIEW_UNKNOWN`.
- **Membership is policy data.** One governance scope declares `serves_view: owner_memory`. Its selectors decide which pages the view admits. A read under a view that no scope serves refuses with `READ_VIEW_UNDECLARED`.
- **The kernel enforces the view before ranking.** The view joins the connector ceiling, so an operation that accepts it applies it before ranking, counting and release. The view also binds the owner and a vault with no connector configuration.
- **Outside pages are absent.** A read under a view answers as the same read of the vault without the pages outside the view. An outside path refuses as a missing path.
- **Writes stay inside the view.** A view only narrows writes. A write under a view must be one that the caller could make without the view, and its page must lie in the view scope. A note created under a view takes a name tag from its draft id instead of a number, so its name never depends on an outside page.
- **Two operations accept a view.** The view is declared per door operation. This change declares it on the page search of `search_memory`, and on the guarded unit operations of issue #3970 when they ship. A write among them accepts it only when it applies both write checks and has its sample in the differential run. Every other operation refuses with `READ_VIEW_UNSUPPORTED`, the typed reads and note writes included.
- **A view search can rank by cosine.** `search_memory` takes `temporal` in its options. Under a view, a vector-only search keeps each hit's cosine, `signals.vector_score`, which a filtering caller does not receive today.
- **Echo and discovery.** Each successful reply under a view carries the view in the result `_meta`. A refusal carries no echo. The service contract lists the `read_views` feature and the kinds that the cell serves.
- **Default-off and soft-fail.** Nothing changes until the owner declares a serving scope. A read narrows only when a caller sends the key. A refused view never falls back to a full read. To roll back, a caller stops sending the key. The capability runs no model.
- **The declaration has effects for every caller.** On a vault with no governance policy, the declared scope makes the policy non-empty. Non-owner connectors then become restricted writers. An older release cannot compile the scope field. So a declaring cell records an optional state compatibility ID, and an older release refuses to start that cell. Cells that declare no scope keep no floor.
- Add a user note.

Not in this change:

- The narrow vector read: on a `service-v1` cell, a view search that reads only the admitted vector rows by primary key. A later change adds it.
- The view on any other operation, and the full read floor behind it: the audit of every owner fast path, shared derived items, walks and listings, pointers on other reads, continuation tokens, and the differential over every registered read. They move with the member view below, where one missed path leaks.
- The member view. It is the read side of `add-service-cell-contract` Stage 3, because the member comes only from a gateway-verified subject assertion (that change's design.md:225-246, 364).
- The public-knowledge view.
- A typed view field on the service profile's operations (Stage 1 of the same change).

## Capabilities

### New Capabilities

- `read-views`: the per-call read view and its declaration in governance policy. It also covers enforcement on the two declared operations, the write rule, the echo, discovery, the cosine under a view and the differential proof.

## Impact

- `governance/principal.py` and `command_surface.py`: the MCP wrapper reads the key and binds the view on the request principal.
- `governance/policy.py`: one new closed scope field, `serves_view`.
- `governance/connector_boundary.py`, `governance/egress.py` and `governance/admitted_view.py`: the ceiling carries the view scope, and every admission and cache identity includes it.
- `commands.py`: `ask_memory` takes `temporal`; a view search keeps `vector_score`; `search_memory` refuses `more` and `deep` under a view.
- `note.py`, `guarded_notes.py` and `relation_review.py`: the view name tag, the receipt proof for a resend, and the receipt read without the view.
- `server.py` and `write_intake.py`: an MCP prompt or resource read refuses the view key, and a reply under a view carries no save notice or unsettled-writes block.
- Other read leaves: no change. Their operations refuse under a view until the Stage 3 member-view change.
- `cell_identity.py`: the feature and the served kinds in the service contract.
- `cli_ops.py`: four refusal codes.
- `state_migration.py`: one optional state compatibility ID, recorded with the first serving scope and dropped with the last.
- `docs/runbooks/cloud-platform-deploy.md`: the new floor in the state-floor list.
- Tests: the store visibility parity harness gains a view arm through the MCP door, for the declared operations in both modes.
- Cost: admission tests one scope membership per page. The result is memoized per request and by policy fingerprint (`governance/membership.py:1-9`). The change adds no index or migration. Its only stored state is the compatibility ID.
