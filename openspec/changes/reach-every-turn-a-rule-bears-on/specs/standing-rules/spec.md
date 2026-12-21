## ADDED Requirements

### Requirement: A Save Says Whether Every Turn Gets The Rule
A write that adds or replaces a unit carrying `standing` or `position` SHALL return `reach`: `every_turn` when the stance compiled after the write serves the line, `over_bound` when the line is on the global profile or a stance page and only the stance bound left it out, `unknown` in the cases the next requirement names, otherwise `when_relevant`. The server SHALL NOT decide this from the unit's words.

#### Scenario: A rule saved on an ordinary page
- **WHEN** an agent saves a `[decision]` line on a project page
- **THEN** the reply says `when_relevant`, carries the call for the global profile, and says that the call is for a rule meant for every turn

#### Scenario: A rule on a full global profile
- **WHEN** an agent saves a line on the global profile and the stance has no room for it
- **THEN** the reply says `over_bound`

#### Scenario: A writer who may not edit the global profile
- **WHEN** such a writer saves a rule on an ordinary page
- **THEN** the reply says `when_relevant`, carries no call and does not name the profile

#### Scenario: A preference on a domain profile
- **WHEN** an agent saves a `[preference]` line on a domain profile, which the stance does not read
- **THEN** the reply says `when_relevant`, not `over_bound`

### Requirement: A Save That Cannot Tell Says Unknown
A save SHALL return `unknown` when the check could not run or finish, as when the stance is turned off or could not be compiled in the save's time. It SHALL also return `unknown` when the written page is a stance page or the global profile that the catalogue does not yet hold as ready, because it is pending or not yet listed, and when a concurrent edit replaced the saved text.

#### Scenario: A global profile the catalogue does not hold yet
- **WHEN** an agent saves a line on a global profile that it has just created, and the catalogue does not yet hold the page as ready
- **THEN** the reply says `unknown` and carries no call

### Requirement: The Ready Call Goes Only Where The Stance Does Not Read
For `when_relevant`, the reply SHALL carry the ready call that saves the line on the global profile only when the line is not on a page the stance reads, the writer may edit the global profile, and, when no global profile is ready, the catalogue owes no pending one, so that the call never creates a second one. `unknown` SHALL carry no call.

#### Scenario: A dropped line on the global profile
- **WHEN** a line on the global profile is expired or refuted, so that admission drops it from the stance
- **THEN** the reply says `when_relevant` and carries no call to save it there again

#### Scenario: A stance that cannot be compiled
- **WHEN** the stance cannot be compiled at the save
- **THEN** the reply says `unknown` and carries no call

### Requirement: Every Turn Holds At The Save
`every_turn` SHALL describe the stance for this caller at the time of the save. The reply SHALL say that a later line can push the line out of the stance.

#### Scenario: A later line takes the room
- **WHEN** a rule was saved with `every_turn` and a later line fills the stance bound
- **THEN** the stance names the rule among the lines it leaves out

### Requirement: An Unreadable Relation Does Not Hide Its Rule
A unit whose text is readable SHALL stay a candidate when one of its relations or properties has a parser error. Its readable relations SHALL still apply. When an unreadable relation could name a replaced unit, the block SHALL say `supersession: unchecked`. A `supersedes` target that uses any authored name of a unit SHALL resolve to that unit.

#### Scenario: A relation type that the registry does not know
- **WHEN** a rule replaces an earlier rule on its page and also carries a relation of an unregistered type
- **THEN** the block serves the newer rule and does not serve the earlier rule as current

### Requirement: A Rule Past Its Review Date Says So
A served rule whose unit has a review date in the past SHALL carry `review_due`.

#### Scenario: An overdue rule
- **WHEN** a rule's review date has passed and nothing replaced the rule
- **THEN** the rule is served with `review_due`

### Requirement: One Page Bound Covers The Whole Reply
The text that a reply serves from one page in `standing_rules` and `positions` together SHALL stay within that page's text bound for the caller. `standing_rules` SHALL spend the bound first. The terminal guard SHALL check the sum of both blocks against the bound.

#### Scenario: A rule and a position on one page
- **WHEN** a caller's bound for a page holds a rule or a position but not both
- **THEN** the reply serves the rule and only counts the position
