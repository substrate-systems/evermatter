## MODIFIED Requirements

### Requirement: Bounded optional conversation argument

`activate_context` SHALL accept an optional `conversation` object on every door: MCP, the CLI and the REST facade, all over the same leaf. The object has three optional fields:

- `focus`: a string of at most 240 characters;
- `recent`: a list of at most 6 entries `{role, text}`, where `role` is `user` or `assistant`, ordered oldest first;
- `refs`: a list of at most 12 canonical page refs.

The server SHALL enforce every bound itself, deterministically:

- A `focus` over its bound SHALL be cut at the last whitespace at or before the bound.
- A `recent` entry's text over 600 characters for a `user` entry, or 300 for an `assistant` entry, SHALL be cut to that bound. The cut SHALL keep the start of the text and, in the larger share, its end, with a mark between them. Each kept part SHALL end or start at whitespace, or at a letter of a script written without spaces. A text whose end holds no such place SHALL keep its start alone.
- Entries beyond six SHALL be dropped oldest first.
- Entries SHALL then be dropped oldest first until the texts total at most 2,400 characters.
- Refs SHALL be deduplicated keeping first occurrence, non-string refs SHALL be dropped, and refs beyond twelve SHALL be dropped from the end.
- An entry with an unknown role or empty text SHALL be dropped.

A request whose `conversation` is not an object, or whose every field is empty after bounding, SHALL be served exactly as a request without it. The argument SHALL never cause a refusal or an error.

The packet SHALL report `generation.conversation`:

- `absent` when nothing survived bounding;
- `truncated` when any cut or drop above was applied;
- `applied` otherwise.

The value SHALL be computed before any visibility filtering. A request without `conversation` SHALL produce a packet byte-identical to the packet it produces before this change, apart from `generation.conversation = "absent"`. The argument is distinct from the continuity token's keyless thread (`generation.continuity_thread`) and SHALL NOT read or change it.

The CLI SHALL expose the fields as:

- `--focus`;
- repeatable `--recent-user` and `--recent-assistant`, kept in the order given;
- repeatable `--conversation-ref`.

#### Scenario: Omitting the conversation changes nothing

- **WHEN** a turn is compiled with no `conversation`, before and after this change, against the same vault state, index generation and continuity token
- **THEN** anchors, roles, units, pointers, current state, missing, ambiguity and budget are identical
- **AND** the new packet reports `generation.conversation = "absent"`

#### Scenario: An oversized conversation is bounded, not refused

- **WHEN** a caller sends ten `recent` entries of 2,000 characters each, a 1,000-character `focus` and thirty refs
- **THEN** the packet is served, compiled from at most six entries totalling at most 2,400 characters with the newest kept, a `focus` of at most 240 characters and the first twelve distinct refs
- **AND** it reports `generation.conversation = "truncated"`

#### Scenario: A malformed conversation is ignored

- **WHEN** `conversation` is a string, or every entry has an unknown role
- **THEN** the packet equals the packet for the same request without `conversation`
- **AND** it reports `generation.conversation = "absent"`

#### Scenario: An earlier message asks at its end

- **WHEN** a `user` entry of 2,000 characters ends with a question of one line
- **THEN** the bounded entry holds the start of the message and the whole question
