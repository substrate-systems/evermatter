## Context

Today a settings read returns the stored preference, a revision hash, a receipt id, the hook cadence, the full engagement contract text and the envelope protocol. A change needs that revision copied back. Family dispositions (`review.set_family`) and envelope dispositions (`review.set_envelope`) are separate review actions. System state is spread over `writer.status`, `review.queued_write`, `review.held`, recall's `limits` and the review queue.

The roster's tool-design rows apply: Writing effective tools for agents asks for consolidated, high-signal tools that name things in natural language; Advanced tool use and Code execution with MCP ask for a small listed surface. One tool with show and change replaces five operations, so the surface gets smaller to use while the listed count grows by one.

## Decisions

1. **One tool, MCP only, no action selector.** No arguments: show. `change`: set settings. `reset`: return settings to their defaults. Both together are refused. An optional `context` (`conversation` or `coding`) changes only that context's involvement; without it the change applies everywhere, and the reply says when the current context keeps its own value. A change replies with the show reply after the change. REST and the CLI keep `configure_memory` and triage with their revision arguments.
2. **The catalogue is declared once.** One module declares each setting: its name (`involvement`, `notices`, `saving_without_asking`, `link_suggestions`, `structure_suggestions`), its values, the one-sentence meaning of each value, and the producer it maps to: `configure_memory` for involvement, family dispositions through the triage setter for notices, envelope overrides for the three configurable classes. Notice families and their values are read from the review family registry, never redeclared. Each keyed table carries the house justification comment for a spec-fixed closed set.
3. **Notices carry a reason code.** A notice change to `quiet` or `off` records reason `intentional`, because the person asked, plus the agent's optional `why` text, through the same triage setter. That satisfies the attention-queue rule that such a disposition needs a code other than `unspecified`.
4. **Envelope overrides follow the class range.** Each envelope-backed setting offers every value inside its class range (`envelope.RANGES`), whatever the level. The level's derivation is the default, not a bound. A value outside the range is refused with the range in words.
5. **Server-recorded guard.** On each show, the server records a fingerprint of all shown setting values against the MCP session id. A change compares the recorded fingerprint with the current one, and a mismatch refuses with the current values and a retry. With no recorded show for the session (a new or reconnected transport), the change applies to current values and reports what it replaced. Two agents in two sessions cannot overwrite each other unseen.
6. **The state part reads existing producers, cheapest first.** Queued writes and held candidates come from their stores with each check route. Waiting review items come from the existing due-state count, not the full attention union. Uploads waiting come from the held-upload store. Currency comes from `view_lag` and `freshness`. A part that is unreadable, or too costly for the call's budget, says so with its route. It never reports zero for something it did not count.
7. **Door removal with mapped retries.** A removed operation refuses with `retry` naming `memory_settings`. `settings.set` maps to `change.involvement` with its `context`. A family ref maps to `change.notices`, an envelope ref maps to the setting for its action class, and `settings.clear` to `reset`. A retried `settings.set` or `settings.clear` that carried a valid `expected_revision` seeds the guard with it.
8. **Governance stays out.** Vocabulary decisions, schema approvals, access grants and governance policy are never settings.

## Risks

- The per-conversation guard needs a stable session identity. A client without one gets the apply-and-report behaviour of decision 3.
- Budget: `TOTAL_BUDGET` rises by the new tool's measured wire bytes less the removed enum entries, and the tool gets its own ceiling at measured size rounded up to ten.
- Churn: schema fixtures, Cloud home facts, the cell capability assertion, agent tool surface and related-job route tests, the scaffold skill and references, and the bootstrap family-route text.
- The digest moves, so the ChatGPT draft needs a manual refresh after release.
