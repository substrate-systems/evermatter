## MODIFIED Requirements

### Requirement: The census lists every open plan item
The census SHALL serve each row in the first part whose rule it meets, in the recall agenda's order: today,
waiting, overdue, the next seven days, ended but open and `agreed_undated`. It SHALL serve every other open plan
item in the part `open`, which comes after `agreed_undated`. A plan that declares no dates SHALL NOT make the reply
incomplete. `coverage` SHALL name it.

#### Scenario: An undated open item
- **WHEN** a plan item is open, not awaited, has no dates and is not an agreed follow-up for the owner
- **THEN** the census serves it in part `open`

#### Scenario: A plan with no date declaration
- **WHEN** a plan declares no dates and holds open items
- **THEN** its items are served in part `open`, `coverage` names the plan, and `complete` stays true

#### Scenario: An agreed follow-up with no date
- **WHEN** a plan item is open, agreed, owned by a value that its plan counts as the owner's, and has no dates
- **THEN** the census serves it in part `agreed_undated`, and part `open` does not hold it

#### Scenario: A follow-up that is put off
- **WHEN** such an item has `deferred_until` set to a later day
- **THEN** the census serves it in part `open` with its `deferral`, and the item moves to `agreed_undated` on that day

### Requirement: Recall and the census read the agenda once
Recall's agenda block and the census SHALL use one reading of the part rules. Recall SHALL keep its row caps and
its reserve. For one store and one day, recall's counts SHALL equal the census counts of the same parts, including
`agreed_undated`.

#### Scenario: Counts agree
- **WHEN** recall and the census read the same store at the same instant
- **THEN** each of recall's counts equals the census count of that part

#### Scenario: Recall keeps its caps
- **WHEN** the store holds twenty rows for today
- **THEN** recall's block shows at most twelve rows and counts twenty, and the census serves all twenty

#### Scenario: Recall keeps its file sentence
- **WHEN** recall reads the agenda of a store vault
- **THEN** its counts line still ends "File collections, if present, were unchecked."

#### Scenario: Agreed follow-ups agree
- **WHEN** a plan holds five agreed follow-ups with no date and recall serves three of them
- **THEN** recall counts five under `agreed_undated`, and the census counts five under the same part
