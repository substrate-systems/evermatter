## MODIFIED Requirements

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL give up its parts in the order of the scenario "The complete order", each only when the reply is still too long without all parts before it. A list SHALL shorten from its end, never inside an item, rows by whole collections or to their first rows, a stance line and a profile entry whole. Freed room SHALL go back in the reverse order, a block's items from the front, a lead's second reference never. Only the shortest status and the day's dates SHALL depart from that.

#### Scenario: The complete order

- **WHEN** a packet holds every block, and the reply must be shorter and shorter
- **THEN** its parts go in this order:
  1. the second reference of each lead, as "A cut reply names each lead once" says;
  2. a block that this list does not name;
  3. the text that explains a rules block that was checked and holds no rule;
  4. `owner_page`;
  5. `related`;
  6. `domain_registers`;
  7. the general list of `skills`, down to the turn's own items and a count;
  8. `map`, but for the lines of collections that carry a row;
  9. `learning`;
  10. `vocabulary_delta`;
  11. `episode_due`;
  12. the longer text of `capture_policy`, never its shortest form;
  13. the `unchanged` entries of `domain_profiles`, and the block when no entry in it is owed;
  14. `relevant_due_refs`;
  15. the turn's own `skills`;
  16. the text that explains every other rules block, which beside a rule becomes one sentence;
  17. the lines of `fitting_lines` after the third;
  18. `records`, but for the first rows that "The first rows of a reached collection stay longer" keeps;
  19. `subject_records`, where no first rows of `records` are kept;
  20. the first three lines of `fitting_lines`;
  21. `positions`;
  22. the leads after the third;
  23. the rows of `agenda` other than those for `today` and `overdue`, down to their counts; the count of the agreed follow-ups is the fallback for their rows, and goes before the other rows only where none of these rows stands;
  24. the definitions of the categories in `domain_profiles`;
  25. what the rows of `agenda` for `today` and `overdue` say beside `title`, `state` and `id`, only as "The day's items shorten for an owed line" says;
  26. the owed stance lines beyond the first half;
  27. the third lead;
  28. the lines of `map` that carry a row of a collection;
  29. those first rows of `records`: two rows of each of two collections, then one row, then `subject_records`, then the block;
  30. the owed profile entries;
  31. the key `durable` of `capture_policy`; the dates of 25 do not go for the key itself, and it does not count in the comparison that decides on them;
  32. the first half of the owed stance;
  33. the second lead;
  34. a rules block that holds no rule;
  35. the owner's approaches for the task, then the first lead;
  36. the rules in force;
  37. `anchors`;
  38. `ambiguity`;
  39. `turn_slice`;
  40. in the shortest status, the first lead, which then does not go at 35
- **AND** the entries of `records` that show a row found by its name do not go at 18 but after 32, one collection at a time from the end; and the collection of the first one, or of the first that only counts such rows where none shows one, goes after all other parts, with the call that reads the row

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list and the map are cut and the policy is shortened, and the named pages and the rules in force stay
- **AND** a line of the stance's first half is missing only when it does not fit in the room of the positions, the rows not found by their name, the leads after the second, the owed profile entries and the key `durable`, or when the reply has the shortest status and that room goes to a find or to a short block of rows, as "The shortest status gives its room to a find" says

#### Scenario: A large block leaves room

- **WHEN** the reply gives up a long profile entry and a stance line that was given up now fits
- **THEN** the third lead comes back first where it fits, then the stance line, and only then a lead after the third

#### Scenario: The shortest status gives its room to a find

- **WHEN** the reply has the shortest status and freed room goes back
- **THEN** a block of rows comes back first when the reply with it is no longer than the reply without it
- **AND** when the reply would still hold nothing that the turn reached, all that the turn reached comes back before any owed line and before the key `durable`

#### Scenario: Later leads yield to an owed line

- **WHEN** the reply holds an owed stance, an owed profile entry and eight leads, and is too long by less than five leads
- **THEN** leads go from the eighth down, and the stance and the entry stay whole

#### Scenario: The owed lines give way in three parts

- **WHEN** no lead after the third is left, the agenda holds only its rows for the day, the profiles hold no definition, and the reply is still too long
- **THEN** the stance lines beyond the first half go from the end, then the third lead, then the owed profile entries from the end, then the key `durable`, and only then the lines of the first half
- **AND** the second lead goes after all of them

#### Scenario: No rule is in force

- **WHEN** the rules block holds no rule and the reply is too long
- **THEN** the text that explains the block goes before any other block that the order names, and every other field stays, an empty list too

#### Scenario: The rules could not be read

- **WHEN** the rules block says that the rules could not be read and the reply is too long
- **THEN** the text that says that rules may exist goes only after the skills list and the map

#### Scenario: A block with rules does not fit whole

- **WHEN** the text that explains the rules block takes the room of a rule
- **THEN** one sentence on how to use a rule replaces that text before any rule is cut
- **AND** where later changes to the rules were not checked, the short text tells the agent to say that one may not be shown

#### Scenario: A block without a rule costs the only lead

- **WHEN** a rules block that holds no rule and the first lead do not both fit, also without the block's text
- **THEN** the whole block goes and `omitted` names it

### Requirement: A recall reply keeps what the turn needs
A compact connector reply for a caller that names no `max_chars` SHALL cut what the turn can do without to 6000
characters plus what `fitting_lines` takes, and SHALL grow beyond that for rows, positions, fitting lines, standing lines, rules in force, what falls due, choices and
the first three leads, up to 20000 bytes of UTF-8. A named `max_chars` SHALL bound the reply. Each reply SHALL name what
it left out.

#### Scenario: Rows are longer than the list bound
- **WHEN** the rows found for a turn do not fit 6000 characters with the rest
- **THEN** every row the block holds is in the reply, and general lists are named in `omitted`

#### Scenario: A named size
- **WHEN** the caller names a `max_chars` that an answer fits
- **THEN** the reply is no longer than that
