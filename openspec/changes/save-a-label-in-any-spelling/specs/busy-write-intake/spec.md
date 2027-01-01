## MODIFIED Requirements

### Requirement: An observation that its page's type or the registry refuses is refused before queueing

Before an `observe_memory` save queues, the intake SHALL refuse, with the commit's code, a relation or a kind that the commit would refuse for the page, and a change of a profile page sent without its preview. The refusal SHALL stand only while no save that is open, accepted since the check began or in flight may set a frontmatter field or make the sent title or file name mean another page. A refusal that read a target unit SHALL stay at the replay.

#### Scenario: An unknown kind behind an unrelated save is refused

- **WHEN** a busy `observe_memory` states no category and a kind that the registry does not hold
- **AND** the open saves are observations
- **THEN** the call gets `UNSUPPORTED_SEMANTIC_KIND` and nothing queues for it

#### Scenario: A queued replacement may move the title

- **WHEN** a busy `observe_memory` names a page by its title
- **AND** a `replace_memory` save is open
- **THEN** the observation queues and its replay judges the page that the title then names

#### Scenario: A queued edit may change the page's type

- **WHEN** a queued `edit_memory` sets the type of a profile page to an ordinary type
- **AND** a busy `observe_memory` adds a line to that page without a preview
- **THEN** the observation queues and lands after the edit

#### Scenario: An unknown kind beside a category queues

- **WHEN** a busy `observe_memory` states a category and a kind that the registry does not hold, and no verdict, check date or relation
- **THEN** the observation queues, and its receipt says that the line got no kind from that word

#### Scenario: An unknown kind beside a check date is refused

- **WHEN** a busy `observe_memory` states a category, a kind that the registry does not hold and a check date
- **THEN** the call gets `UNSUPPORTED_SEMANTIC_KIND` and nothing queues for it
