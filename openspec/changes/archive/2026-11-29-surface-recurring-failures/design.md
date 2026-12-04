## Context

`context-miss-learning` already links one observed miss to its evidence and correction. It keeps learning with the active agent: no server-side classifier, no model call and no autonomous writer. What it lacks is any count across misses. Two existing shapes show how to add one inside that contract:

- `unreflected_outcomes` reads an authored manifest binding, produces deterministic findings, joins the due-state projection and settles on a write delta.
- `entity_recurrence` counts how far one identity spreads across pages. It gives the agent evidence and creates nothing.

This change adds the same kind of count for outcomes: rows that record a failure or an attempt, grouped by the page that names what failed.

## Goals / Non-Goals

**Goals**

- Raise an alarm when a group of failures or attempts keeps growing without being settled.
- Bring that alarm to an agent at the start of related work, without the agent having to ask for it.
- Work on links that rows already carry, so that a binding reports groups on its first reconcile.

**Non-Goals**

- Deciding which mechanism a row belongs to. The agent decides; the runtime counts.
- Fixing recall quality, the coding harness's review rounds, or failed-write retention.
- Reading files outside the vault, such as harness ledgers or code-host comments.

## Decisions

### D1. A binding groups rows by the pages they link

A Records manifest gains an optional `recurrence` block. Planning manifests are excluded: a plan item has its own lifecycle, and an attempt at it is an event that belongs in Records.

```yaml
recurrence:
  group: {field: related_notes, target: {type: [failure]}}
  occurred: observed_on
  outcome: status
  settled: [fixed, not-a-bug, not-reproducible]
  settle: row          # or streak
  threshold: 3         # optional; the default
```

`group.field` is a link field, single or multi-valued. A link forms a group when it resolves to a page that satisfies every `target` predicate. The predicates use the same frontmatter keys and matching as `claims.match`. A row that links two qualifying pages belongs to both groups. All values come from the manifest, and code branches only on the closed `settle` value and on which binding keys are present, so no category set lives in code (C4).

The binding is invalid, and is reported as unevaluated with the offending name or value, when any of these is true:

- a named field is undeclared or has the wrong type;
- a `settled` value is outside the outcome enum;
- `settle` is not `row` or `streak`;
- `threshold` is below 2.

Alternative rejected: a new `mechanism` field. It needs every existing row to be relabelled before anything fires. Where rows already link diagnosis pages, grouping by links reports groups on the first reconcile.

Alternative rejected: row references to a mechanisms collection. Diagnosis pages already exist as the capture workflow's carrier for a mechanism; a parallel collection would split them.

### D2. A group is one resolved page

A link resolves through the existing link resolver to one page identity. A page move keeps its group only as far as the move operation's existing handling of stored rows updates their links; this change adds no link rewriting. A link that no longer resolves forms no group, and its row counts as a row without a group (D5). A broken group therefore shows as a rise in that count, not as silence. A page superseded by another stays a separate group until rows are relinked, and the finding names the superseded page.

### D3. Two settle modes, declared by the author

Incidents and attempts settle differently, and one rule does not fit both:

In both modes, rows are ordered by `occurred`; on the same date a row with an unsettled outcome comes before a settled one, and the natural key breaks remaining ties. This order defines first and last dates, the listed rows and a row's position.

- **`row`**: a row is open while its outcome is not in `settled`. A group's open rows are its rows that are open. Status edited in place (open to fixed) changes the count on that write. This mode fits incident collections.
- **`streak`**: the open rows are the rows after the latest row whose outcome is settled, or every row when none is. A settled row therefore closes the attempts before it, including failed rounds on the same day. This mode fits attempt collections, where a merged change or a passed run ends a series of failed rounds.

A finding exists when a group has at least `threshold` open rows. There is no condition on distinct dates: many failed review rounds on one pull request in one day is the pattern this change is meant to raise.

Alternative rejected: one streak rule for both. On incidents, one row marked fixed late in a group would hide every earlier open row.

### D4. A finding carries its history and resolves only by state

The finding carries:

- the group page reference and title;
- the count of open rows, with the dates of the first and last open rows;
- the first eight open row references and the total;
- the count of settled rows and the latest settled date;
- in `streak` mode, `regressed: true` when a settled row precedes the open rows.

The fingerprint is the group identity plus the sorted open row keys, so a new open row resurfaces a dismissed finding under the existing material-change rule. The finding resolves only when a state change brings the open count below the threshold, or when the binding is removed. Time never resolves it, and the runtime edits no row.

### D5. Rows without a group are measured, not nagged

The audit reports, for each bound collection, the count of rows that link no group page and the latest of them. This is a measurement in the audit output and is not a due-state finding, so it never pins a permanent entry in the `due_state` block. A write of such a row carries the advisory in D6 instead.

### D6. A write updates the groups it touches and says so

A record append or update re-evaluates the groups that the row belonged to before the write and the groups it belongs to after it. The write applies the result to the projection as a delta that equals a full reconcile for those groups. It adjusts the collection's count of rows without a group by the change in this row only. `reconcile` remains the healer and the only full recomputation.

The compact response leads with the write's own outcome, and then carries at most one advisory:

- When the row joins a group that has a finding: "This is open row N in <group>; the previous one is <ref>."
- When the row links no group page: "This row links no <target> page; the collection's largest open groups are <A>, <B>, <C>." The groups come from the projection, so this reads no other row.

Neither advisory changes the mutation outcome keys.

### D7. Recall serves at most two pointers

The packet gains a `recurrence` block with at most two pointers. A group qualifies when either of these is true:

1. Its group page, or the manifest of its bound collection, is served in the packet as an anchor, a task-context lead or a method. A served collection means the turn reached the place where these failures are recorded, even when it did not reach the diagnosis page.
2. A served page or a resolved anchor has a project that the bound collection's `claims.match.project` declares. This rule applies only to a caller admitted to the project registry, the same gate that already withholds project anchors from other callers; other callers get rule 1 only.

Rule 2 covers a session that works on the product without naming it. A turn about recall, for example, serves pages whose `projects` frontmatter names the product even when the turn does not resolve a project anchor. The caller's `workspace` key is not used, because an existing ruling keeps it out of resolution.

Qualifying groups are ordered by open count, then by the latest date, then by group identity. Each pointer gives the group title and reference, the open count and dates, `regressed` where it applies, and the two latest open row references. A pointer has no unit text and counts against the packet budget. When the budget is spent, it becomes an overflow reference. The block is absent when nothing qualifies, and no other lane changes.

Alternative rejected: rank failure notes into task context. That changes the ranking of every turn, and an ordinary recall miss would hide the alarm too.

### D8. Disclosure and cost follow the existing families

A row withheld from the reader contributes nothing to a count, a date or a reference list. A finding whose open rows are all withheld is dropped, never served with a smaller count. A group whose page is withheld from the reader is not served to that reader. The served fingerprint is recomposed from the surviving rows, as for `unreflected_outcomes`.

The audit reads bound collections and the frontmatter of the pages their rows link, which the `target` predicates need. A write reads at most the groups its row leaves and joins, and the frontmatter of the pages the row links. Recall reads the projection.

### D9. Tried-approach notes stay pages

The shipped guidance records a tried approach as an `experiment` note with a verdict, and a retry as a new note that links the earlier one. Those are pages, and this change counts Records rows only. An attempt that a harness logs as a row, such as a review round, can link the experiment note that holds its verdict, and the group page can be the goal that both serve. Counting chains of refuted experiment notes directly is a later change with its own trigger.

## Risks / Trade-offs

- **Coverage depends on links.** Rows that link no group page are not counted. D5 measures the gap, and D6 asks for a link at the moment of capture, when the agent has the context. The shipped capture guidance is updated to link a diagnosis page when filing.
- **Fine-grained diagnoses split a mechanism.** If agents write one diagnosis per incident, groups stay small. The finding cannot fix that; the advisory names the existing large groups so that an agent can reuse one.
- **Alarm fatigue.** The existing emission rules (on change only, one block per batch) and family dispositions apply unchanged.
- **A settled value that is not verified.** If a manifest settles on "fixed" without a verified readback, a recurrence can be hidden. `context-miss-learning` already requires verified closure. The binding records the vault owner's choice and does not check it.

## Migration Plan

1. Ship the binding, the family and the recall block. Nothing changes for a vault without a binding.
2. A vault owner adds a binding to a collection. The next reconcile builds the projection from the links that rows already carry. Later writes keep it current.
3. The vault owner may link older rows to diagnosis pages through governed curation.

Rollback: remove the binding. The findings resolve on the next reconcile.

## Open Questions

None for the product. Whether to bind a given personal collection, and whether to link its older rows, is the vault owner's decision.
