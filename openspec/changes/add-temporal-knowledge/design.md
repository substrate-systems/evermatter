## Context

The temporal coverage tables in `connect-units-to-subjects-sources-and-time` separate six clocks.
A decision can survive several changes of evidence without any replacement of its page.
An effective field query can also report a correction that no reader had seen at the queried time.

## Goals and non-goals

Make validity, recorded knowledge, observation and the reasons for a decision inspectable on their own terms.
Keep the existing authority of Notes, Entities, Sources, Records and Planning.
Do not infer intent from prose, turn a plan into an event or invent a date for old material.
Do not rewrite files, follow historical links to today's targets or infer an earlier spelling from a current alias.

## Decisions

### D1. Two clocks, two independent questions

Expose `valid_at` and `known_at` on `read_page` through the shared read operation.
Each selects a complete response shape on its own. Bind both reads to the same admitted page identity for a comparison.
Only correlate anchors within a proved page life. Keep anonymous references local to the selected revision.
Never equate two anonymous units across versions, even when their text matches after an unrelated edit.
Read historic bytes without binding their references to current targets, as `compiled_history.read` does.
Reject conflicting clocks or an incompatible part with a correction that names the two questions. Combining them would require a historical graph and historical vocabulary.
Without either clock, all existing read parts keep their meaning. The new `trajectory` part follows a recorded choice or an open deliberation.

Resolve the present page and caller first. Apply the same full-page, carrier and unit listing rules as the direct unit and subject reads.
An unavailable page stays indistinguishable from an absent one. A restricted caller cannot use this operation to enumerate old text or exact unit references.
This costs access to historical details on a projected view. Serving raw history there could disclose material the projection removed.
Require an independent release for each historical image, related page and citation. Do not expose withheld identifiers, counts, timestamps or reasons.
Use one authorized snapshot and recheck file guards for every response. Never forward a historical request to a current search on failure.

### D2. Applicability at a calendar date

`valid_at` accepts an ISO calendar date. It reads today's admitted assertions on the requested page.
Return the requested date, current evidence references, lifecycle, assessment, stated precision and interval classification per unit.
Keep the interval separate from the author's assessment. A refuted assertion can cover a day on the calendar.
Keep its refutation visible. Never report that assertion as a fact that held. A missing assessment remains unknown.
Report the same distinctions for a relation that inherits those dates and preserve its own assessment when present.
Keep undated items visible. Include independently stored relationships.
An unrelated page edge carries no inferred unit dates. Its validity is indeterminate without its own evidence.

Use `date_precision` for the written bounds. Interpret a coarse start or end as a range of possible days.
A day before every possible start or after every possible inclusive end is outside.
Inside the range of possible starts or ends the answer is indeterminate unless every possibility gives the same answer.
An upper bound alone cannot prove a positive interval. A missing start cannot prove when a fact began.
A stated start with no end stays open while the assertion is live. A known inclusive end still holds on its last day.
Keep this retrospective question separate from the working set's conservative rule for hiding possibly expired facts today.

Use the whole-page replacement pairs and effective lifecycle of the subject read.
Never count a plan, abandonment or correction as evidence that a fact held.
For a retired or superseded claim keep the history label and original dates. An unexplained replacement alone cannot date a change in the world.
A dated past interval that the author explicitly closed can still be reported with its bounds and current lifecycle.
Show a withdrawn assertion as withdrawn. Never infer that a corrected assertion was once true.
A confirmed change with no last day needs an explicit successor recording the change. Capture supersedes the old assertion and leaves its end unknown.
Both a correction and this change retire a claim. A supersession edge alone cannot tell a reader which happened.
Without dated evidence, report the predecessor's past applicability as indeterminate. Never extrapolate it to today.
Keep conflicting claims separate. No ranking or automatic selection resolves them.

### D3. What the store recorded

`known_at` accepts a UTC instant or a calendar day. A day asks through the end of that UTC day.
Select committed revisions by their store audit second. Resolve ties by revision and sequence within that second.
`vault_store.write` assigns the audit time inside the transaction, before the page write and commit.
A committed revision can therefore carry the previous day's timestamp. The store has no independent commit or first-visible timestamp.
Report the cutoff, recorded second, revision, `time_basis: transaction_audit` and admitted interpretation.
State that the time cannot prove visibility to another reader. Never substitute a preview, effective or observation date.
Exclude rolled-back and in-flight writes. Once a delayed transaction commits, include it at its recorded second, even across midnight.

Use the existing audit by path, the path life rules in `vault_store.write` and the independently admitted images in `compiled_history.read`.
Check the current page identity in one store snapshot. Seek backwards by revision in the current path life.
Stop at a reset, path reuse, move boundary, deletion or a break in identity. Exclude superseded imports that did not become the page.
Use only path-scoped writes after the latest migration or rollback. The audit time comes from the store transaction.
The transition token's time may come from preview. Neither that time, a file timestamp nor the activity log proves a store write.

For a cutoff at or after the last proven write, verify the current image against that write.
For an earlier cutoff, require the latest admitted audit write through the cutoff and the immediately following change.
Match the prior bytes of that change to the selected write and its after image to the next write.
Bind the history leaf to that same store revision. A repeated edit with identical text must not make an unrelated revision admissible.
Require a consistent path, parent, revision order and image chain to the current head.
Read prior images only through their normal admission path. Never expose raw audit paths or reasons from later writes.
Gaps, reversed clocks, stale history, imports without a matching image, unsupported stores and file mode report `unavailable`.
Preserve the history reader's unverified coverage. The answer certifies the selected interpretation only.
Stored relationships outside that image and external targets have no reconstructed past in this response.

Bound the path seek and retained-image scan by the existing history examination limit and request deadline.
Report an incomplete search explicitly with no substituted answer when the bound prevents proof.
The launch case is a page retained by the store. A newly migrated page with no provable first write stays unavailable for earlier cutoffs.

### D4. Observation time

An agent may record when a witness observed something on a rich unit with `observed_at` and `observed_at_precision`.
Reuse the governed date forms and the shipped precision pack. A month or year uses its first day as the storage anchor and shows its precision.
A missing precision on an exact date means day. A precision without a date is invalid.
An observation may follow an event or precede the report. Never infer a causal order from the dates.
Retain existing dates on edits that omit them, including end-only edits. Extend the shared semantic parser, renderer and fingerprint inputs.
Keep anchored identity stable. Show the observation with the unit in structured reads, temporal answers and served temporal evidence.
A new parser generation rederives existing rows through the normal upgrade path. No backfill guesses an observation.
Publication stays on the Source. Keep a linked Source's publication and capture distinct when presenting their provenance.

### D5. Decision trajectories

Before a choice, use an open question with option links. Give it no standing kind or category.
After a choice, record a rich decision that answers the question. Use the existing resolution behaviour to connect them.
The decision body states the choice and its reasons together. Return it verbatim as `decision_text`.
A date or an arbitrary context is no reason. Preserve context separately and never extract or infer a reason from it.
The registry declares `considers` and `considered_by` as inverse directed relations. Both directions identify the alternative without conferring acceptance.
Use declared behaviours for both directions and for dependencies. Use a declared unit trait to select decisions.
Select deliberations through the question trait and an admitted option link. A question with no visible option supplies no such signal.
Keep evidence on the existing citation behaviour. A dependency can point to a constraint unit, which carries its own changes and dates.
No reader branches on a kind, category, family or relation spelling.

`read_page(part="trajectory")` returns decisions and deliberations on the page, including earlier choices.
A linked decision supplies an outcome only when the caller can read it. Keep an unresolved deliberation out of standing rules.
For an unlinked or unavailable outcome report no recorded choice in the admitted evidence.
Each entry groups the authored alternatives, evidence and dependencies, with the original relation and the admitted target reference.
Include the authored text, dates, resolution and replacement pairs. Show changes of constraint through the linked unit's dates and admitted replacements.
Reuse the selected graph projection for outgoing and inverse edges, including stored relations. Do not parse alternative names out of prose.
An alternative without a selection remains an alternative. No edge supplies an unstated reason.
Use the page's unit order for stable display. Report explicit temporal order separately. Keep ties and undated steps uncertain.
`evolution` retains its existing page-chain semantics. A trajectory can exist on a single page without a supersession chain.

### D6. Bounds and reuse

Use the store load target in `extend-anchored-unit-identity` and the `watch-ordinary` budget from `request_latency_contract.json`.
Reuse the subject reader's pagination and release checks, the relationship page bound and the read deadline.
Batch relation, registry, permission and evidence reads across admitted keys. Never scan a vault to answer one page.
Limit trajectory expansion to direct resolution, option, evidence, dependency and replacement links. Include the directly linked constraint's replacement pair. Do not recursively expand alternatives.
Identify a truncated list and offer continuation on admitted units. No hidden tail may create a cursor.
The new code owns applicability over uncertain bounds and aligns admitted history with the audit.
The existing Records timeline folds corrected fields. It cannot retrieve earlier page text.
A second database or event stream would duplicate the store's retention, export and release obligations.

## Risks and trade-offs

Historical coverage is deliberately narrow. A gap must not turn a current interpretation into an earlier one.
Retrospective precision and present-day history answer different questions. Boundary cases exercise both against the same source dates.
An extra parser generation has a rebuild cost. Measure the pass on generated data and keep progress visible during the upgrade.

## Proof

Use the real read operation through MCP, CLI and REST on isolated vaults.
Generate `t01_temporal_reversal`. Its three prompts share the same knowledge week, so also call `oracle.truth_at` directly.
Hold the world day fixed. Vary the knowledge cutoff across the reversal and compare the admitted interpretations with those two oracle answers.
Separately vary the world day at the final cutoff. Exercise `valid_at` against that final evidence.
Add a late correction, a withheld image, a delayed commit, path reuse, a missing version and a store with no history.
Exercise a decision with two alternatives, an unchanged goal, dated evidence, a replaced constraint and a later recorded choice.
Compare date precision, applicability and evidence on both storage modes. Exercise an active refutation and an anonymous unit on either side of an unrelated edit.
On hosted runners compare the same fixtures before and after through the public stdio client and server middleware.
Use `call_ledger.total_ms` with the `watch-ordinary` statistic, budget and sample floor. Include errors and check that every dispatch has a measurement.
A worker socket stopwatch cannot measure this contract.
Use isolated real clients for free-input checks. After release check the installed client with read-only evidence.
