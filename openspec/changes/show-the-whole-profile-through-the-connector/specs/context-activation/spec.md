## MODIFIED Requirements

### Requirement: The default connector reply fits the size asked for

The JSON text of a default `activate_context` reply SHALL be at most the clamped `max_chars` long. Keys, escapes, the store block and every notice count, the transport's too. From the default size up, for an unrestricted caller, domain profiles and all that the names of undescribed skills add SHALL stand beside it, the profiles last, after every notice. A reply that fits SHALL keep every value, unless it owes the saving policy. REST, the CLI and `response_detail="full"` SHALL NOT be cut.

#### Scenario: A short reply from a memory with many skills

- **WHEN** a caller asks for 2,500 characters and the skills list alone is longer
- **THEN** the whole returned text is at most 2,500 characters long

#### Scenario: Escaped and non-Latin text

- **WHEN** the leads hold quotes, tabs, newlines and non-Latin text
- **THEN** the returned text, with its escapes, is at most `max_chars` long

#### Scenario: A notice arrives after the packet

- **WHEN** a service notice, a disk warning or a save notice joins the reply
- **THEN** the reply with that notice is at most `max_chars` long

#### Scenario: A small memory

- **WHEN** the whole reply is shorter than `max_chars` and the caller holds the saving policy
- **THEN** the caller gets every field and value that the reply held before this bound existed

#### Scenario: Full detail

- **WHEN** a caller asks for `response_detail="full"` with `max_chars` 500
- **THEN** the reply holds the whole released packet

#### Scenario: A whole profile beside a full reply
- **WHEN** a default recall, by a caller from whom nothing can be withheld, reaches a product with a long profile and the rest of the reply fills `max_chars`
- **THEN** the text that the server sends holds the whole profile as its last field, after a save notice too, and the text without the profile and without all that the skills' names add is at most `max_chars` long

## ADDED Requirements

### Requirement: A connector reply to a recall begins with its outcome

Every connector reply to `activate_context`, in full detail too, SHALL begin with `user_summary`, `limits` and `next_action`, in this order, each where the reply has it. The packets of REST, the CLI and the hooks SHALL keep the order of their fields. Every part of the text that is longer than 200 characters SHALL have a line end after each entry.

#### Scenario: A client that cuts a long reply
- **WHEN** a client shows its model only the first part of a long reply
- **THEN** that part begins with the summary, the limits and the next step

#### Scenario: A client that cuts at a line end

- **WHEN** a client cuts the text of a long reply at the end of a line
- **THEN** the lines before the cut keep the outcome, the count of the profile's lines and every goal that came before it
