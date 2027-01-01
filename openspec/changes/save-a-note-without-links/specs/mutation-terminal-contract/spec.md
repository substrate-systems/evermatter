## ADDED Requirements

### Requirement: An optional next step says that it is optional

A reply to a committed write MAY hold one `next_action` that the write does not need, and the fields that the step is about. The sentence SHALL start with the word "Optional" and SHALL say that the page is saved. It SHALL NOT tell the agent to send the page again or to ask the person. When a reply also has a step that the agent must take, it SHALL hold that step alone. The outcome sentence SHALL be that of an ordinary save.

#### Scenario: A page without a link is saved
- **WHEN** a create saves a page that has no link
- **THEN** the compact reply holds `not_linked_yet` and one optional `next_action`, and `user_summary` reads as for any saved page

#### Scenario: A required step takes the place
- **WHEN** the same write also needs a step from the agent
- **THEN** the reply holds the required step alone, and `not_linked_yet` stays
