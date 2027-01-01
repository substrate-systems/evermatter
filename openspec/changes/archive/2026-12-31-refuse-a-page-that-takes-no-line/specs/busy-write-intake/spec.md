## ADDED Requirements

### Requirement: A save that its page's front matter condemns is refused before queueing

Before it queues, the intake SHALL refuse with the commit's code an `observe_memory` save to a page without front matter, and a typed `edit_memory` save that leaves a page without a compiled type in a folder that needs one. Each refusal SHALL stand only while no save that is open, accepted since the check began or in flight may set a frontmatter field or make the sent title or file name mean another page. A grouped edit SHALL stay at the replay.

#### Scenario: A page without front matter behind an unrelated save

- **WHEN** a busy `observe_memory` names a page that has no front matter
- **AND** the open saves are observations
- **THEN** the call gets `FRONTMATTER_REQUIRED` and nothing queues for it

#### Scenario: A queued edit may give the page its front matter

- **WHEN** a queued `edit_memory` gives that page its front matter
- **AND** a busy `observe_memory` adds a line to it
- **THEN** the observation queues and lands after the edit

#### Scenario: A typed edit leaves a page of a type folder without a type

- **WHEN** a busy typed `edit_memory` changes the text of a page that has no front matter in a folder of compiled notes
- **THEN** the call gets the commit's `SEMANTIC_CONTRACT_BLOCKED` refusal, which names `COMPILED_TYPE_MISMATCH`
- **AND** nothing queues for it
