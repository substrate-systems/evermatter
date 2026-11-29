# recurring-outcomes Specification

## Purpose

Surface rows that record the same failure again, without the runtime judging anything: a `recurrence` binding authored in a Records manifest groups rows by the qualifying pages they link, a group past its threshold becomes a `recurring_outcomes` audit finding, the due-state projection and write advisories keep it current, and the recall packet points a fresh agent at the earlier open attempts before it proposes work again.

## Requirements

### Requirement: A manifest binding groups rows by the pages they link

A Records manifest MAY declare one `recurrence` binding: a `group` link field with `target` page predicates, an `occurred` date field, an `outcome` enum field, the `settled` outcome values, a `settle` mode of `row` or `streak`, and an optional `threshold` that defaults to 3. A link SHALL form a group when it resolves to a page that satisfies every `target` predicate, matched as `claims.match` matches. The runtime SHALL hold no list of mechanisms, outcomes or groups in code.

#### Scenario: Existing diagnosis links form groups

- **WHEN** an incident collection binds `group: {field: related_notes, target: {type: [failure]}}` and three rows link the same diagnosis page
- **THEN** the audit evaluates one group for that page holding those three rows

#### Scenario: A row that links two group pages joins both

- **WHEN** a row links two pages that satisfy the target predicates
- **THEN** the row counts in both groups

### Requirement: An invalid binding is reported, not guessed

A binding SHALL produce no finding and SHALL be reported as unevaluated, with the offending name or value, when a named field is undeclared or has the wrong type, a `settled` value is outside the outcome enum, `settle` is neither `row` nor `streak`, or `threshold` is below 2.

#### Scenario: An invalid settled value is reported

- **WHEN** the binding names a settled value that the outcome enum does not declare
- **THEN** the collection produces no recurrence finding and the audit lists the binding as unevaluated with that value

### Requirement: Rows have one order

In both modes, rows SHALL be ordered by `occurred`, then with unsettled outcomes before settled ones on the same date, then by natural key. This order SHALL define first and last dates, listed rows and a row's position.

#### Scenario: A success on the day of the failures closes them

- **WHEN** a `streak` group holds three failed rows and one settled row, all with the same date
- **THEN** the settled row orders last and the group has no open rows

### Requirement: Row mode counts each open row

In `row` mode, a row SHALL be open while its outcome is not in `settled`. A group's open rows SHALL be its rows that are open. A `recurring_outcomes` finding SHALL exist when a group has at least `threshold` open rows.

#### Scenario: Three open incidents raise a finding

- **WHEN** a group holds three rows whose status is not settled
- **THEN** the audit reports one `recurring_outcomes` finding for that group with open count three

#### Scenario: A status edited to settled lowers the count

- **WHEN** one of those three rows is updated in place to a settled status
- **THEN** the group has two open rows and the finding is gone on the next read

#### Scenario: A late fix does not hide earlier open rows

- **WHEN** a group holds four open rows and a later-dated row with a settled status
- **THEN** the finding remains with open count four

### Requirement: Streak mode counts rows since the last settled row

In `streak` mode, a group's open rows SHALL be the rows after the latest row whose outcome is settled, or every row when none is settled. A finding SHALL exist when a group has at least `threshold` open rows.

#### Scenario: Many failed rounds on one day raise a finding

- **WHEN** an attempt group holds fifteen rows with a failed outcome, all dated the same day
- **THEN** the audit reports one finding for that group with open count fifteen

#### Scenario: A success closes earlier attempts

- **WHEN** those fifteen rows are followed by one row whose outcome is settled
- **THEN** no finding is produced for that group

#### Scenario: Failure after success is a regression

- **WHEN** a settled row is followed by three rows with a failed outcome
- **THEN** the finding carries `regressed: true` and the date of the settled row

### Requirement: A finding carries its history

A `recurring_outcomes` finding SHALL carry the group page reference and title, the open count with the dates of its first and last open rows, the first eight open row references with the total, the settled row count with the latest settled date, and, in `streak` mode, `regressed` when a settled row precedes the open rows.

#### Scenario: A finding lists its rows

- **WHEN** a group has ten open rows
- **THEN** the finding lists the first eight open row references, gives the total ten, and gives the first and last open dates

### Requirement: A finding resolves only by state

A finding's fingerprint SHALL be the group identity plus the sorted open row keys. The finding SHALL resolve only when a state change brings the open count below the threshold or the binding is removed, never by time. The runtime SHALL NOT edit any row to resolve it.

#### Scenario: A new open row resurfaces a dismissed finding

- **WHEN** a user dismissed a finding and another open row joins the group
- **THEN** the finding resurfaces with a new fingerprint and the earlier dismissal record is retained

### Requirement: Rows without a group are measured

For each bound collection, the audit SHALL report the count of rows that link no group page and the latest such row, as a measurement outside the due-state projection. A link that no longer resolves SHALL count its row as a row without a group. The runtime SHALL NOT link any row to a page.

#### Scenario: Unlinked rows are counted, not carried

- **WHEN** a bound collection holds 40 rows and 25 of them link no group page
- **THEN** the audit reports 25 and the latest such row, and the `due_state` block carries no entry for them

#### Scenario: A broken link shows in the count

- **WHEN** the only group page linked by a row no longer resolves
- **THEN** the row leaves that group and the count of rows without a group rises by one

### Requirement: A write updates the groups it touches

A record append or update to a bound collection SHALL re-evaluate the groups that the row belonged to before the write and after it, and SHALL apply the result to the due-state projection as a delta that equals a full reconcile for those groups. It SHALL change the count of rows without a group by this row's change only.

#### Scenario: A row that moves groups updates both

- **WHEN** an update changes a row's link from one group page to another
- **THEN** the projection after the delta equals a full reconcile for both groups, and no other group changed

### Requirement: A write names the group state of its row

When the written row joins a group that has a finding, the compact response SHALL carry, after the write's own outcome, one advisory naming the group, the row's open position and the previous open row. When the written row links no group page, the advisory SHALL say so and name up to three of the collection's largest open groups from the projection. Neither advisory SHALL change the mutation outcome keys.

#### Scenario: A new incident joins a recurring group

- **WHEN** an agent appends an open incident to a group that already has four open rows
- **THEN** the response carries an advisory naming the group, the position five and the previous open row

#### Scenario: A new incident links no group page

- **WHEN** an agent appends an incident that links no page satisfying the target predicates
- **THEN** the advisory says so and names up to three of the collection's largest open groups

### Requirement: Recurrence respects disclosure

A row withheld from the reader SHALL contribute nothing to a count, a date or a reference list. A finding whose open rows are all withheld, or whose group page is withheld, SHALL be dropped for that reader, not served with a smaller count. The served fingerprint SHALL be recomposed from the surviving rows.

#### Scenario: A restricted reader sees fewer rows

- **WHEN** two of five open rows are withheld from a reader
- **THEN** that reader's finding counts three rows, lists only the visible references, and has a fingerprint composed from those three

### Requirement: Recurrence stays deterministic and agent-led

The family SHALL use no clock other than the rows' own dates, no random input, no model call and no semantic classifier. Its result SHALL NOT depend on read order.

#### Scenario: Read order does not change the result

- **WHEN** the same rows are read in two different orders
- **THEN** the findings and fingerprints are identical
