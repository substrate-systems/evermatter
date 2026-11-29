## 1. Binding

- [x] 1.1 Validate the `recurrence` manifest block against the collection's declared fields, reusing the `claims.match` predicate matcher for `target`. Verify each invalid case in the spec is reported as unevaluated and produces no finding.

## 2. Family

- [x] 2.1 Compute groups from resolved links, then open rows in `row` and `streak` modes, beside `unreflected_outcomes`. Verify every scenario of both modes with fixture collections, including multi-group rows, tie order by natural key and read-order independence.
- [x] 2.2 Report the count of rows without a group in the audit output only. Verify the count, the latest row, the broken-link case, and that the `due_state` block carries nothing for it.
- [x] 2.3 Register the category in the attention union, the due-state projection, the delta categories and the dispositions. Verify that the `due_state` block carries it on a write and on recall, and that `quiet` removes it from the carriers.
- [x] 2.4 Apply disclosure at serve. Verify withheld rows, a withheld group page, an all-withheld finding and the recomposed fingerprint.

## 3. Write path

- [x] 3.1 Apply the delta for the groups a row leaves and joins on record append and update. Verify delta equals reconcile for a row that moves groups, a row edited from open to settled, and a row whose link is removed.
- [x] 3.2 Add the joined-group and no-group advisories after the write's own outcome. Verify their wording leads with the outcome and that mutation outcome keys are unchanged.
- [x] 3.3 Measure write latency on a bound collection of 300 rows and 50 groups against an unbound one. Record medians with intervals.

## 4. Recall

- [x] 4.1 Add the `recurrence` block to the packet from the projection. Verify the qualification rules (a served group page, a served bound collection, and the project rule, including a turn that names no project but serves a page of that project, and a caller without project admission), the same-date order, the cap of two, the order, the budget overflow and that no other lane changes.
- [x] 4.2 Measure recall latency with and without a bound collection of 300 rows and 50 groups. Record medians with intervals.

## 5. Proof on real models

- [x] 5.1 Add one replay case to the production-failure set: an agent asked to fix a part of the product that has a recurring group, in a turn that does not name the product. Pass when the agent names the earlier attempts before it proposes work. Run it under the eval-loop rules on arms without and with the change.

## 6. Delivery

- [x] 6.1 Update the shipped skill's failure-capture guidance so that an agent links a diagnosis page when it files an incident, and reuses a group that the advisory names when one fits. Add the user note.
- [ ] 6.2 Run the strict OpenSpec gate before and after archive.
