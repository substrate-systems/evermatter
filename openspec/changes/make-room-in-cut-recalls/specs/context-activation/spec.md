## MODIFIED Requirements

### Requirement: The saving policy says where durable material is found

Unless the disposition is `off`, the `capture_policy` block SHALL carry one sentence under the key `durable`; the shortest form only where the cut leaves it room. The sentence SHALL say that durable material is also found in what the person says beside another request. It SHALL lift no limit that stands: a fleeting preference, a one-off, an incidental association and trivia get no note, as `durable-personal-baseline-capture` states. The `say` text SHALL NOT carry it. It SHALL count as map room.

#### Scenario: The shortest form names an idea

- **WHEN** the disposition is `silent` or `advisory`, a reply has room for the shortest form of the policy only, and the key fits beside all that goes after it
- **THEN** that form carries the key `durable`
- **AND** its sentence says that durable includes what the person says beside another request, and names an idea that the person is only thinking of

#### Scenario: The quiet disposition carries no such sentence

- **WHEN** the disposition is `off`
- **THEN** no form of the policy carries the key `durable`
- **AND** no form says what counts as durable

#### Scenario: The sentence lifts no standing limit

- **WHEN** the reply to a turn's recall carries the key `durable`, and in that turn the person says, beside another request, a preference of the moment, an anecdote about a stranger, or a date from somebody else's story
- **THEN** the agent performs no durable write for that preference, that person or that date
- **AND** this holds also where that reply carries the shortest form of the policy

#### Scenario: A hook that renders `say` and `rules` alone renders them as before

- **WHEN** such a hook renders a block that carries the key `durable`, at any disposition except `off` and at any `link_acceptance` value
- **THEN** it renders the whole `say` text within 1,600 characters, header included, and not its first sentence alone
- **AND** it renders `rules` after it
- **AND** the rendered text equals the text for the same block without the key

#### Scenario: The key takes map room

- **WHEN** the server attaches a block that carries the key `durable`
- **THEN** it reserves the key's characters from the map's room and counts them in `budget.used_chars`

#### Scenario: The sentence gives way to a wish

- **WHEN** a cut reply holds the shortest form of the policy, and a line of the stance's first half fits only without the key `durable`
- **THEN** the reply holds that line, and the policy without the key

#### Scenario: Later parts give way to the sentence

- **WHEN** a cut reply holds the shortest form of the policy, and the key `durable` does not fit beside the third lead, an owed profile entry and the other stance lines
- **THEN** these go before the key does

#### Scenario: A small reply does not fail for the sentence

- **WHEN** a recall names a size that holds a reply without the key `durable` but not with it
- **THEN** the reply comes without the key and is no `RECALL_NEEDS_ROOM`
- **AND** `omitted` names `capture_policy`, as it does for each shorter form

### Requirement: Every reply says what may be saved unasked

A default reply to a caller without the current saving policy SHALL carry `capture_policy`, in the longest form that has room: whole, without `rules`, or one sentence each for `disposition` and, except under `off`, `link_acceptance` and, where it has room, `durable`. A shorter form SHALL name full detail only when that holds the whole. The subjects that the owner quieted SHALL come whole. The continuity token SHALL name only a policy that was sent whole. A refusal SHALL carry none.

#### Scenario: An engine left the policy out

- **WHEN** an agenda takes the room that a packet of 2,500 characters would reserve for the policy
- **THEN** the reply still holds the disposition with its lead sentence, and the `link_acceptance` disposition with its own
- **AND** except under `off` it holds the sentence under the key `durable`, unless a part that goes after the key needs the room

#### Scenario: The rest comes when there is room

- **WHEN** a caller echoes the token of a reply that shortened the policy, and the next reply has room for the whole block
- **THEN** that reply holds the whole block, its token names the policy, and the reply after it carries none

#### Scenario: Full detail has no policy either

- **WHEN** the packet at the requested size is too small for the policy, so that full detail returns none
- **THEN** the short form does not name full detail, and `omitted` names `capture_policy`

#### Scenario: Only the policy was shortened

- **WHEN** a reply holds everything but the longer text of the policy
- **THEN** `omitted` names `capture_policy`, and `user_summary` stays as it was
- **AND** `limits` stays as it was, and also counts the lines that the stance's own bound left out, when there are any
- **AND** `next_action` stays as it was, except that it names the reference that the leads hold, when they gave up the second one

#### Scenario: A lowered setting

- **WHEN** the disposition is `off` or `advisory`
- **THEN** also the shortest form says that the setting outranks every keep-unasked rule

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL give up its parts in the order of the scenario "The complete order", each only when the reply is still too long without all parts before it. A list SHALL shorten from its end, never inside an item, rows by whole collections, a stance line and a profile entry whole. Freed room SHALL go back in the reverse order, a block's items from the front, a lead's second reference never. Only the shortest status and the day's dates SHALL depart from that.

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
  8. `map`;
  9. `learning`;
  10. `vocabulary_delta`;
  11. `episode_due`;
  12. the longer text of `capture_policy`, never its shortest form;
  13. the `unchanged` entries of `domain_profiles`, and the block when no entry in it is owed;
  14. `relevant_due_refs`;
  15. the turn's own `skills`;
  16. the text that explains every other rules block, which beside a rule becomes one sentence;
  17. `records`;
  18. `subject_records`;
  19. `positions`;
  20. the leads after the third;
  21. the rows of `agenda` other than those for `today` and `overdue`, down to their counts; the count of the agreed follow-ups is the fallback for their rows, and goes before the other rows only where none of these rows stands;
  22. the definitions of the categories in `domain_profiles`;
  23. what the rows of `agenda` for `today` and `overdue` say beside `title`, `state` and `id`, only as "The day's items shorten for an owed line" says;
  24. the owed stance lines beyond the first half;
  25. the third lead;
  26. the owed profile entries;
  27. the key `durable` of `capture_policy`;
  28. the first half of the owed stance;
  29. the second lead;
  30. a rules block that holds no rule;
  31. the owner's approaches for the task, then the first lead;
  32. the rules in force;
  33. `anchors`;
  34. `ambiguity`;
  35. `turn_slice`;
  36. in the shortest status, the first lead, which then does not go at 31

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list and the map are cut and the policy is shortened, and the named pages and the rules in force stay
- **AND** a line of the stance's first half is missing only when it does not fit in the room of the positions, the rows, the leads after the second, the owed profile entries and the key `durable`, or when the reply has the shortest status and that room goes to a find or to a short block of rows, as "The shortest status gives its room to a find" says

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

### Requirement: Owed lines arrive before the later leads

A default reply SHALL hold the owed stance and profile entries whole when they fit beside its status, the day's agenda rows, the rules block with every rule or with none, the first two leads with the owner's approaches, `anchors`, `ambiguity` and `turn_slice`; all but the stance's first half also beside the key `durable`, and the other stance lines beside the third lead. Only in the shortest status MAY a find or a short block of rows come before them. An owed line SHALL NOT count as a find.

#### Scenario: A stance beside many leads

- **WHEN** the packet holds a stance of three lines and ten leads, the caller returned no token, and the reply of the default size is too long
- **THEN** the reply holds all three lines and at least the first two leads
- **AND** the leads after the third go before any of the three lines, and the third goes before any line of the stance's first half

#### Scenario: A stance is no find

- **WHEN** the packet holds leads and a stance, and the reply has room for stance lines but for nothing that the turn reached
- **THEN** the reply is the refusal `RECALL_NEEDS_ROOM`

### Requirement: The day's items shorten for an owed line

Where a cut reply would lack an owed line or the key `durable`, its agenda rows for `today` and `overdue` SHALL keep only `title`, `state` and `id`, if the reply then holds more of what follows these dates in "The complete order", compared from its end, and no less of the owed lines and the key that go after the third lead. Else the rows SHALL stay as released. Freed room SHALL bring the dates back first. `limits` SHALL say that they stand without dates and plan, or that only titles are shown.

#### Scenario: The person's wishes and a day with plans

- **WHEN** the packet holds a stance of three lines, three items for today, three overdue ones and ten leads, and the three lines fit beside two leads only without the dates of the items
- **THEN** the reply holds the three lines, the first two leads and all six items, each with its title, state and id
- **AND** the agenda's counts stay exact, `omitted` names `agenda`, and `limits` says that the agenda shows only item titles for today or overdue

#### Scenario: A whole profile goes before the third lead

- **WHEN** a reply with the dates of the day's items holds three leads and the whole stance but not the owed Cooking profile, and without these dates that profile fits beside two leads and the first half of the stance
- **THEN** the reply holds the whole profile, two leads, the first half of the stance and the items without their dates, and as much of the rest of the stance as fits

#### Scenario: The dates would free too little

- **WHEN** an owed line is missing, and without the dates of the day's items the reply would hold no more of the first two leads, the owed lines, the key `durable` and the third lead
- **THEN** the reply holds the items as released, and `limits` counts the missing line

#### Scenario: A second lead does not take the room of the wishes

- **WHEN** a reply with the dates of the day's items holds one lead and two owed lines of the stance's first half, and without the dates it would hold two leads and neither line
- **THEN** the reply holds the items as released, the one lead and both lines

#### Scenario: Nothing is owed on a day with plans

- **WHEN** the caller holds the stance and the saving policy, asks "What do I have on today?", and the reply is too long
- **THEN** no item for today or overdue lacks its dates, also where the second or third lead goes for them

#### Scenario: Room comes back to the day

- **WHEN** a long profile entry that did not fit leaves room for the dates of the day's items
- **THEN** the dates come back before the third lead and the rest of the stance

#### Scenario: The sentence on ideas and a day with plans

- **WHEN** a caller holds the stance but not the saving policy, and the key `durable` fits only without the dates of the day's items
- **THEN** the reply holds the key, and the items with title, state and id

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the field on unsettled saves, an order to discard skills, and the agenda's `today` and `overdue` rows, counts and unchecked coverage. It MAY shorten only for a find, the first lead or a rule: first those rows go, then the three texts shorten. The sentence on missing lines MAY for the second lead, the day's dates for owed lines or `durable`.

#### Scenario: The words of the status are short

- **WHEN** `user_summary`, `limits` and `next_action` take their short sentences
- **THEN** an update notice waits for a later reply

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The day's items outlive the later leads and the standing lines

- **WHEN** the owner asks "What do I have on today?", the packet holds two items for today, one overdue item, five for the next days, a full stance and ten leads, and the reply is too long
- **THEN** the two items for today and the overdue one stay, each with its title, state and id, before the second and third lead and before any owed line
- **AND** the five for the next days become a count before an owed line goes

#### Scenario: Some of the agenda's rows are gone

- **WHEN** the agenda holds only its rows for `today` and `overdue`
- **THEN** its counts for the dated parts stay exact, it gives the number of rows not shown, and `limits` does not say that it shows a plan's other dated or waiting items

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** no row of the agreed follow-ups fits, and so their rule on when to raise them leaves
- **THEN** the agenda gives how many there are, with the short rule never to raise them in a crisis turn or an autonomous or agent-only session, before a lead after the third comes back
- **AND** where that does not fit beside the agenda's other rows that came back, neither its counts nor `user_summary` counts them, and `limits` does not say that the agenda gives counts for the rest

#### Scenario: Failed saves beside a cut reply

- **WHEN** the caller has failed saves and the reply is cut at any size
- **THEN** `unsettled_writes` holds the short field of `busy-write-intake`, and the reply has no `save_notice`
- **AND** `user_summary` says nothing of saves
