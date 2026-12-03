## Context

`classify-sensitive-material-at-capture` added the `sensitivity-classes` registry, the `sensitivity` field and the classify operation. A class is a label on one page or row.

Governance restricts disclosure by scope. A page's ceiling is the minimum over the scopes that select it (`governance-kernel`, "Pure order-free disclosure evaluator"). The residual scope selects a page only when no other scope does ("A residual scope selects what no other scope selects"). So a new scope that selects a page can raise that page's ceiling, by taking it out of a `default_deny` residual scope.

Today's gaps:

1. A page written from classified material carries no class.
2. A page whose class is still deriving can be released. Store reads serve pending rows with a derived-behind notice (`make-vault-store-canonical` D2, D3).
3. Membership subjects (`membership.MarkdownSubject`) carry no class at all.

Every tool result passes `egress.postfilter` and `_withheld_cross_check` in `writer_lease.invoke_command`, for MCP, REST, hosted and CLI callers. Every write runs through one plan function, with a pre-plan names step that every surface calls (`one-write-pipeline` D4).

Load target (`make-vault-store-canonical` D13): 20,000 pages, about 120,000 edges, a hub with 10,000 links. A restricted first read after a commit targets about one second. Derivation runs on the store thread in slices of at most `SLICE_SECONDS` (1 s). A withheld refusal keeps the existing 55 ms floor.

## Goals / Non-Goals

Goals: classes that follow derivation, live; missing for anything not proven current; effective classes in the one egress decision; a policy selector that can only restrict.

Non-goals: audience and purpose registries, `restrict` and `unrestrict`, expiry, keeping authenticators on insist, and live enablement. They belong to `restrict-disclosure-per-audience`.

## Decisions

### D1. Effective classes, stored in one column

```
inherited(P) = ∪ effective(S) for each S that P derives from
effective(P) = own(P) ∪ ((floor(P) ∪ inherited(P)) − mask(P))
```

| Set | Where it lives | Who changes it |
|---|---|---|
| own | `sensitivity` frontmatter (Phase A) | capture, classify, a plain edit of a compiled page |
| floor | `inherited_sensitivity` frontmatter, a protocol-owned key held in `page_fields.py` | the carry-over step adds; classify clears |
| mask | `sensitivity_mask` frontmatter, a pointer field with writer `classify` | classify by the owner, with a reason |
| inherited, effective | `page_sensitivity` store object | the store thread only |

`page_sensitivity(path PRIMARY KEY, effective, inherited, generation)` is a derived owner object. Every consumer reads `effective`: membership subjects, row decisions, the projection catalog and egress. A membership subject without a current `effective` value is `UNRESOLVED` for any scope with a `sensitivity` selector. That reuses the existing fail-closed `UNRESOLVED` contract of "Query-time scope membership". Page facts do not change, so `FACTS_VERSION` stays 1.

A row's effective classes are its own classes, its collection floor, and the `effective` values of the pages its current row version names in `item_sources`.

A mask removes floor and inherited contributions on that page. A dependent inherits the resulting `effective` set, including any own class with the same key. Clearing a floor alone would not help while the class still arrives by inheritance.

Setting a mask and clearing a floor need the owner principal, because each one can widen access. A mask may name only a class the page holds now by floor or inheritance. The mask remains an explicit owner exception for that key until the owner clears it, even if the contribution disappears and later returns.

When a class policy is active, removing any own class also needs the owner principal and a reason. The write boundary applies this to a change of a page or row, including classification, a plain edit, a replacement or a revert. Policies without a class selector keep their existing write checks.

A byte cascade would rewrite every dependent when a source gains a class. A restricted writer can skip side effects outside its ceiling, so some dependents would stay visible. Projecting each rewrite would also delay the change on a hub.

### D2. Carry-over at authored writes

An authored write calls one pre-plan carry-over step, beside the names step of `one-write-pipeline` D4. The step reads the planned page, not only the tool's arguments. It adds to the floor the effective classes of:

- every derivation ref the planned page holds after the write: its `sources` field, frontmatter fields that map to an `inherits_sensitivity` relation, and typed links with such a relation, however they arrived (`sources`, `links`, `set_fields` or body text);
- a row's source refs (`add_record` and `edit_record` gain `sources`);
- an episode's `about` refs, which the recorder writes into the recap's `recap_of` field as opaque memory refs, keeping only the refs its writer can read and adding every ref the episode's earlier revisions named;
- the page the write edits;
- every page the same write deletes or moves out of the graph.

The step resolves each ref under the writer's visibility. It uses the existing bounded `UNRESOLVED_SOURCE_CITATION` refusal where compiled-source-lineage requires closure. For a permissive input, a missing or withheld target leaves the same unresolved text. The writer binds the resolved target's stable identity to the written page or row version and rechecks it under writer authority before publication. Mechanical rewrites preserve the binding through moves and title changes. The vault-wide resolver cannot promote a placeholder or retarget a binding. An authorized edit can establish a binding later.

The plan function refuses an authored write whose floor lacks a class that the step computes. Classify and mechanical rewrites (link repair after a rename, folder merges, relocations) do not run the step and keep the floor they find. Otherwise a mechanical rewrite would freeze inherited classes into hundreds of floors, and a later clear could not flow down.

The agent decides what a write drew on, as it decides a class in Phase A. A read result that releases a page with effective classes adds one line, which names no class: if a write uses this page, name it in `sources`.

Rejected:
- A separate `drew_on` argument. `sources` and `links` already mean "drew on".
- Whole-session carry-over. One conversation often covers unrelated subjects.
- A session read record that lists shown-but-unused pages in write results. No principal resolver sets `RequestPrincipal.session_id`, and hook-injected recall arrives on another channel. So the record could not key reads to the write's session.

### D3. Live inheritance

- **Edges.** Inheritance follows authorized authored bindings whose graph relation carries `inherits_sensitivity`. The core pack assigns the behaviour to `derived_from`, `evidenced_by`, `cites`, `refines`, `duplicates`, `supersedes` and `recaps`. An extension relation inherits its parent's behaviours. Episode `about` gets a graph edge with the behaviour if it has none. This release covers authored page and episode bindings and current row source bindings.
- **D10 integration.** Independently stored relationship events are deferred. A future change must register lineage work in the canonical relationship commit for both addition and retirement, even when no page bytes or page revision change. Its proof must read before the graph drain.
- **Recompute.** D5 marks changes to own classes, floors, masks or authorized bindings pending at the canonical commit. The store recomputes the affected pages in derivation slices. A cycle terminates because the walk keeps a set. A page's generation increases whenever its `effective` value changes.
- **Rows.** `item_sources` gains an index on the source ref, restricted to current row versions, so an `effective` change finds the dependent rows.
- **Caches.** Every cache that holds a scope set or a decision keys each entry on its own page's generation and the generations of its scope parents (parts, frames): `admission_memo`, membership `_MEMO`, `_SNAPSHOT_MEMO` and `_PATH_MEMO`, and the collection view decisions (D14). Read the generations in the existing request batch. Under a class policy the store-mode membership map (`make-vault-store-canonical` D13) is not used, because its header cannot follow page generations; admission verdicts key on each page's class proof instead.
- **Catalog.** Projected rows carry their page's generation. Before ranking or aggregation, projected retrieval checks the current sensitivity scopes and verifies that the exact representation they authorize exists. If that representation is absent, it withholds that item until republish and continues with the other items. Until projected rows carry that generation, a vault whose policy selects by class serves no projected retrieval: the projected runtime reports itself unavailable, and its scope membership, frozen at publication, never decides a class-policy read.
- **Owner reads.** An unrestricted owner does not wait for sensitivity derivation. D5 reuses the existing caller test, including connector restrictions.
- **Version.** Unit links use owner version 6. Anchored units and related objects use versions 7 to 10. Page lifetimes use owner version 11. The class projection and its proof tables use owner version 12.
- **Pages outside the graph.** The graph indexes only Knowledge Base Markdown outside the scan-excluded folders (`epistemic_graph._is_graph_page`). A class on a page outside the graph would reach no dependent. Capture, classify and a plain edit refuse it with `SENSITIVITY_PAGE_UNTRACKED`. The release check lists already-classified pages outside the graph.

Rejected: inheritance in `page_admission`. That row's currency proof is the page's own sha256, which a source's class change does not move.

### D4. Removals flow down; floors keep what an authored write saw

Clearing a class on a source recomputes inheritance, so dependents that hold the class only by inheritance lose it. A page whose authored write came after the class was set holds the class in its floor and keeps it. This was decided on 2026-11-27.

### D5. A bounded commit publishes the lineage proof

Reuse the canonical write plan and the store thread's bounded derivation work. Before the foreground hold, prepare the exact affected set from the canonical stable-binding index and the proposed batch's binding delta. The derived graph may lag this index. Stage the binding delta and affected set in resumable batches under `BATCH_PAGES` and `SLICE_SECONDS`. Key preparation by the final normalized write and the canonical binding generation.

The foreground transaction does zero dependency walks and activates at most one staged set for its write batch. It validates the inputs and publishes the binding delta, its generation and the affected set with the canonical changes. An incomplete, stale or unavailable set leaves the write uncommitted, with the existing pending or retry outcome. Readers still have the previous committed state. This restriction applies only to mutations that can change sensitivity lineage.

The canonical writer appends one `lineage_intent_generation` for each commit that changes lineage. The generation names its affected set and the canonical derivation work it depends on. Derived transactions never advance it. `store_mode.revision` also advances during derivation and cannot stand in for this generation.

Each dependency needs a durable completion receipt or an explicit link to a successor that covers its work. If a later commit replaces a path's intent, the missing old queue row proves nothing. A transferred lookup key stays pending until its new owner completes it. Restart uses the same receipts and links.

At the pinned snapshot, the watermark can certify all committed lineage. Otherwise the read batch checks active unfinished memberships by stable identity through an index. The lookup cost follows the batch and its unfinished memberships. Completed and abandoned sets add no work. Unrelated pages retain their proof.

A derivation publication verifies the output version and the canonical generations of every class input it uses. It keeps outputs pending if a required pass or input is incomplete. It publishes each batch's proven rows and retires their pending memberships together. The transaction that finishes the last work for an intent records completion and advances the watermark over the contiguous completed prefix. A failed pass keeps its work pending.

Projected retrieval removes the pending set before ranking, so document frequency and ranks cannot reveal a withheld page.

For restricted callers under a `sensitivity` policy, this is an exception to the ordinary wait and lag notice in "A read reflects the writes acknowledged before it, or says what lags" in `make-vault-store-canonical`. The read skips that wait and treats pending pages as absent in shape and timing. Reuse `egress.caller_restricted` so an owner using a fenced connector gets the same check. Unrestricted owner and other ordinary reads keep the existing waiting rules.

"Store-mode graph and link reads answer at the request's snapshot" still governs graph readiness. A restricted graph or link read uses that same snapshot to prove lineage before it releases a page.

#### The producer at today's write boundary

Until `one-write-pipeline` builds its plan function, the producer runs at the existing write boundary. The single-store owner accepted this on 2026-11-29. It moves into the plan and names functions when they land.

- **Claims.** One function reads a page image's derivation claims from the selected registry. A claim is a frontmatter field mapped to a relation with `inherits_sensitivity`, or an authored note or unit relation with that behaviour. The function has no branch for a source kind, so episode `about` counts once task 3.2 maps it to such a field. A claim key is the syntactic normalized reference, so the store can check claims from bytes alone. The legacy initializer and the store's own checks call the same function.
- **Plan.** One read-only plan reads one pinned snapshot. For each written page it gives the claims, whether the write is mechanical, the floor the page requires and any refusal. For the batch it gives the binding delta, the roots, the new pages that need an identity, and the inputs it read.
- **Mechanical writes.** A write is mechanical when `pointer_write.prove` accepts its diff. The declared fields are the registry's pointer fields except `sensitivity`, `inherited_sensitivity`, `sensitivity_mask` and every claim field. Two link targets name the same page when they resolve to one store identity at the pinned snapshot, across the batch's own moves. A mechanical write runs no carry-over and keeps its floor. It re-keys each changed claim to the target that claim already had.
- **Authored writes.** An authored write keeps the target of every unchanged claim. Under the writer's visibility it resolves its new claims, and every claim that has no target yet. A claim that names no page, or names a page the writer cannot read, binds no target and contributes no class. Only a legacy claim, which has no binding, keeps a page unresolved.
- **Floor.** An authored write requires `floor_after ⊇ floor_before ∪ required`. `required` holds the effective classes of every bound target, of the page before the write less its own classes, and of every page the same write deletes or moves out of the graph. An own class stays own; only the owner rule governs its removal. An input without a current proof contributes what its own bytes prove: own and floor classes, less the mask. An input with pending work returns the retry outcome. Until the plan function exists, the store batch path applies the carry-over: it adds each authored graph page's missing floor classes to the planned bytes before the access gates run, so validation and commit judge the same bytes. Carry-over therefore adds no refusal of its own; only a mechanical rewrite that changed its floor is refused, and an input with pending work returns the retry outcome.
- **Inputs.** The plan records each input's identity, path, revision and class generation. It also records the lineage head, the policy revision and the claim-rule digest. `write.commit` rechecks all of these inside its transaction, with or without a preparation, and confirms that no input is pending. A write with a preparation also checks the lineage head; a write without one checks only that no input is pending, so an unrelated lineage commit never makes it stale. Every mismatch, and a moved preparation, raises one store-conflict kind that the batch maps to its stale-revision outcome. The refusal names the written page, never the input, which the writer may no longer read.
- **Which writes need a preparation.** `write.commit` decides this for every caller. A change that a planner already planned, such as a store batch, carries its plan's preparation and inputs. Any other change, such as an outside edit, a kept held item or a repair, is planned by the commit itself before its transaction, with the same plan, carry-over and staging. A change needs a preparation when it changes a page's own, floor or mask classes or its claim keys, brings a page into the graph, or creates a page with claims. An outside edit that lacks a floor class gains it in the stored bytes, and its disk bytes stay the witness, so the projector rewrites the file. Keep-mine therefore changes the person's bytes and queues their projection. While staging is unfinished or an input has pending work, the commit refuses with the retryable `VAULT_STORE_LINEAGE_PENDING`; the importer treats it as a deferral and imports the file on its next sweep. A commit that changes only stored unit relations, with no page bytes, makes no claim until stored relationships carry the behaviour.
- **Staging.** Staging runs in short transactions of its own, before the commit transaction. Inside a request's mutation boundary it spends at most a named staging budget of about 30 ms, well under the 100 ms hold bar, measured under `one-write-pipeline` D7; a write with no lineage delta spends nothing. A longer walk continues on the store thread between requests, and the write returns the retry outcome. A retry with the same binding delta and base resumes the sealed preparation and refreshes only the write digest and the inputs. Staging mints identities for new pages into a table scoped to the slot, never into the page lifetimes, so another write that creates the same path cannot adopt a reserved identity. The commit inserts each minted identity explicitly and refuses with the store conflict if the path already has a lifetime. Discarding the slot drops its identities, and they stay out of the preparation's fingerprint so a retry resumes. `write.commit` checks the write digest and the adopted identities, and does no walk.
- **The single slot.** The store holds one unpublished preparation at a time. The slot records the store thread's tenure and a monotonic lease deadline. The lease runs from the seal or the requester's last touch, never during a walk, so a long hub walk still commits. The requester discards its slot only on a terminal refusal; a retry outcome or an importer deferral keeps it, and the importer retries before the lease ends. A slot from an earlier tenure is abandoned without a clock, as is one whose lease has run out, and the derivation runner discards it in slices before the next preparation starts. The runner also advances a walking slot between requests. While a hub walk holds the slot, other lineage writes get the retry outcome; task 5.1 measures this.
- **Re-keys and quiet roots.** A re-key keeps its target, so it stages its binding change with no pending member. A root whose effective classes provably stay the same is staged without a walk. The in-commit recheck of the head and the inputs proves that claim, and a later intent that changes the root walks its dependents itself. So neither a rename nor a new citation on a hub hides the hub's dependents.
- **Retirement.** When a commit deletes a page or moves it out of the graph, for example into the trash, it records a tombstone: the page's last proven effective classes, kept on the retired lifetime row or on the proof row of a page moved out of the graph. A binding to that identity inherits the tombstone, so dependents keep their classes and no walk runs. Deleting a page returns the retry outcome only while it has pending work. A page already tombstoned or outside the graph deletes normally. An unresolved page leaves an unresolved tombstone, so its dependents read as unresolved. A retired page with no tombstone reads the same way, because nothing kept its last classes. Their way out is an authored write that drops or rebinds the claim: it retires the binding, and the dependent resolves from its own bytes and the floor that write states. Staging drops a tombstone with a keyed check when the last live binding to it retires, never by a scan, and a recovered page returns as a root. Deleting a page does not declassify the text derived from it; the owner's remedies stay a clear on the live page or a mask on a dependent.
- **Claim rule.** The claim-rule digest covers the relations that carry `inherits_sensitivity`, their frontmatter fields and their parents. Under a class policy only the owner changes it, and a change is a lineage commit. A proof computed under another digest reads as unresolved until the store derives it again. The digest covers every instance the vault selects from, so a change re-derives every proof. The store adopts a new digest at the start of its next derivation slice: it records the digest on the lineage head and queues each proof made under another, and derive moves those proofs onto the new rule in its ordinary slices. A claim the new rule adds stays unbound, as a legacy claim does, so its page reads as unresolved until a write binds it. A claim it drops keeps its binding until the page is next written, which can only add classes.
- **Carry-forward.** Derivation moves a proof to its page's current path and revision with a compare-and-set on identity, old path, old revision and generation, in the same transaction as the pending check, reading bindings once per derivation batch. It never writes effective classes. It applies only while the claim keys in the bytes equal the live binding keys and the recomputed effective classes equal the stored ones; otherwise the page stays unresolved; status counts such pages and maintenance re-derives one on request. A new page without claims gets its first proof from the existing seed step.
- **Rows** need no producer. The Records transaction already binds each source's identity, revision and floor. A new row version's floor adds the classes its preceding version holds at that commit, so an edit without `sources` keeps every class the row had when it was edited. The edited version binds no source it did not name, so a class that source gains after the edit does not reach the row (D7 lists this as a release condition). A preceding version without a current proof leaves the new version unproven.

### D6. One egress decision, proved by behaviour

`egress.postfilter` and `_withheld_cross_check`, which `invoke_command` runs for every surface, decide on `effective` through membership. No per-door annotation is added.

Some facts leave without naming a path, and the postfilter cannot see them by path. Each one gets its own check, and task 4.1 lists them from the code: counts, stored rollups, aggregates, snippets, titles, link names and suggestion lists. Binary downloads decide by their Evidence page's `effective` value.

- For search, recall and link suggestions, check the candidates and their exact representations before ranking. Check the source of each returned snippet, title and reason.
- Check each review finding's page and related pages before `attention._decided_findings` passes them to ranking. Prove the endpoints and exposed link names on graph and inbound reads. Compare limits, scores and totals in the two vaults.
- Check Records row subjects before grouping or counting. A stored rollup needs the query runtime's uniform-release proof over the rows it covers. Without that proof, check the result of the existing bounded row path.
- Exercise the prompt and both resources made by `register_adoption_mcp`. They use their own postfilter call. Check run selection and inventories as well as the returned text, because selection happens before filtering.
- Exercise the stored-original MCP resource and the download path through `artifact_recovery`. Check the Evidence page's class at the held-byte release check.

The proof is behavioural. A test builds a synthetic vault with classified canaries: a direct page, a cited page, an episode `about` page, a row with a classified source, and a binary with a classified Evidence page. It runs every registered read operation under a restricted caller and fails when any canary's path, title, text or count appears in a result. The test enumerates operations from the command registry and the hand-registered MCP resources and prompts, so a new door joins it without anyone editing the test. A count is checked by comparing results with and without the canaries, not by string match.

#### Path-less facts and their decisions (task 4.1)

The audit traced every read operation, MCP resource and prompt that releases a fact without naming a path.

| Fact | Decision |
|---|---|
| Search and recall candidate pool, ranks, `dimension_check` counts, link suggestions | Under a class policy the pool uses the release walk filter, which applies content floors and the policy, before ranking. |
| Records grouping, counts and stored rollups | Row subjects are proved before decision; no uniform-release shortcut under a class policy. A fenced owner reads a released summary. |
| Attention findings | `_decided_findings` drops a finding whose page or related pages fail before ranking; the attention envelope is recounted. |
| Graph endpoints, inbound links, viewer map, context packs | Built from admitted pages only. |
| Provenance report, trash list, adoption review queue | Owner only (`owner_only_aggregate`): their totals cover pages no terminal filter can name. |
| Policy explain and simulate | A non-owner gets the missing-path refusal for any withheld page, not only a default-denied one. |
| Adoption prompt and resources | Owner only for every restricted caller, because run selection and inventories precede the filter. |
| Binary downloads, stored-original resource, media frames | Decided by the Evidence page's classes and rechecked at the held-byte release. |

Any other operation that returns a list with a scalar total and no leaf filter would leak the total; the behavioural test of task 4.5 is the guard against a new one.

### D7. The `sensitivity` selector restricts only

`sensitivity` joins `_SCOPE_SELECTOR_FIELDS` in `governance/policy.py`, with three rules:

- A scope that uses it has no other selector, so its meaning stays "pages of these classes".
- `exclude` does not accept it. An exclusion by class would release pages from a restricting scope when a hub gains a class.
- A match by a `sensitivity` scope never removes the residual scope from a page. The scope can then only lower a ceiling.

An unknown key is a compile error. A vault without the store refuses a policy that uses the selector, with an error that names the store; this was decided on 2026-11-27 as temporary until those vaults run the store. An owner-only class is such a scope with `default_deny`.

A binary from before this change refuses a policy that uses the selector. A process that is already running keeps enforcing its last good policy until it restarts, then blocks the policy.

The selector ships held. `CLASS_SELECTORS_RELEASED` in `governance/policy.py` stays false, so a store vault also refuses a class-selecting policy with `SENSITIVITY_STORE_PENDING`. Two reads still name a page that a scope withholds: the generated activity log and indexes, and the link repair after an owner's rename, which writes the new title into pages a restricted reader can see. Path scopes share both gaps. `join-page-visibility-in-the-store` joins visibility into restricted reads; the hold lifts once those two reads are covered. A third condition is on the write side: a Records row edited without `sources` must keep its earlier version's source bindings, so a class a source gains after the edit still reaches the row (D5). Inheritance, the effective classes and the egress decision ship live for pages, so a page's classes are current when the selector is released.

### D8. Path selectors ignore case

`membership._matches_paths` uses `fnmatchcase`, so a scope on `Health/**` misses `health/x.md`, which a case-insensitive file system treats as the same folder. Path selectors and exclusions match after casefolding both sides.

Folder-level selector checks apply the same folding. The next projector version rebuilds representations that used the old scope matches.

## Risks / Trade-offs

- **Spread.** Inheritance is transitive. An entity page that takes observations from many sources can collect several classes and pass them on. Task 0.1 measures the spread on a read-only copy of the owner's graph before inheritance is built; a large spread reopens D1's transitive rule. Masks are the owner's per-page remedy.
- **Granularity stays the page.** One cited figure from a health Source makes a note health. Finer granularity is out of scope.
- **Uncited paraphrase.** A write that names no source carries no class. The read-result prompt and the instructions reduce this; the re-attack lane measures it. It remains an agent-judgement risk, as classification is in Phase A.
- **Existence bits for confined writers.** A confined writer that creates, moves or links onto a path inside its writable scope can learn that a page it cannot read holds that path: `FILE_EXISTS`, `DEST_EXISTS`, `ENTITY_EXISTS`, `ARTIFACT_EXISTS`, a records key conflict, the names step's numbered suffix or a folder respelling. A folder respelling also returns the exact spelling of a withheld folder, and `FILE_EXISTS` or a numbered suffix confirms a guessed title. None reveals content or class. This change does not close them; the re-attack lane rates them, and Phase C decides before any confined writer gets a shared audience.
- **Mixed versions.** Until every process restarts on this release, an older process keeps the previous policy.
- **Derivation lag hides affected pages** from restricted callers during a hub raise. An unrestricted owner keeps ordinary reads.
- **Owner reads are not receipted.** The receipt chain writes nothing for an ungoverned owner read (`disclosure-evidence`), and this change keeps that. Non-owner reads of classified pages are governed, so they are receipted.

## Migration

Page bytes stay unchanged. The store derives `page_sensitivity` in slices. It reuses verified bindings for legacy lineage. A legacy claimed derivation without binding evidence is unresolved for class-policy reads until the owner verifies the ref. That state depends on the claim and its evidence, regardless of whether its target exists. The release check reports these claims and classified pages outside the graph.

## Proof

- Task 0.1: the spread measurement.
  - The spread check supports keeping D1's transitive rule for current authored links. The class-specific tests still cover episode `about` references and edges without current pages.
- The behavioural egress test from D6.
- Scoped tests for carry-over, removal, mask, the watermark and the residual rule.
- Compare the real mutation hold and restricted first read before and after a hub raise. Use 20,000 pages, about 120,000 edges and 10,000 bound dependents. Include unaffected reads, a fenced owner, preparation saturation and a stalled intent with completed work behind it. Use the store's task 2.9 hold bar and D13 first-read target. Record preparation time separately.
- The twin-world canary rig covers direct, cited, episode, uncited-copy and unresolved-link cases. A fresh Opus security reviewer runs the re-attack. Merge only after it detects no leak or oracle beyond the existence bits listed above.
