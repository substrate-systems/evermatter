# Context Activation Specification

## ADDED Requirements

### Requirement: A reply owes the standing lines that its caller does not hold

A stance line SHALL be owed when the released packet's `stance` block holds it and the block's state is not `unchanged`. A profile entry SHALL be owed when the packet's `domain_profiles` block holds it with at least one line and its state is not `unchanged`. Nothing else SHALL be owed: no other block, no position, and no name without lines. The fit SHALL decide this from the released packet alone.

#### Scenario: The caller holds the stance

- **WHEN** the caller returns the token of a reply that held the stance whole, and the stance has not changed
- **THEN** the packet's stance is `unchanged`, nothing of it is owed, and the reply loses no lead to it

#### Scenario: The caller returns no token

- **WHEN** a caller asks twice and returns no continuity token
- **THEN** the stance is owed on both calls

#### Scenario: Nothing to owe

- **WHEN** the stance is `empty` or `unavailable`, or the profiles block only names an entry that did not fit its own bound
- **THEN** nothing is owed

### Requirement: Owed lines arrive before the later leads

A default reply SHALL hold the owed stance whole when it fits beside the reply's status, the rules in force, the first three leads with the owner's approaches, `anchors`, `ambiguity` and `turn_slice`. It SHALL hold owed profile entries whole, in the packet's order, while room remains after the stance. An owed line SHALL NOT count as something that the turn reached.

#### Scenario: A stance beside many leads

- **WHEN** the packet holds a stance of three lines and ten leads, the caller returned no token, and the reply of the default size is too long
- **THEN** the reply holds all three lines and at least the first three leads
- **AND** leads after the third are cut before any of the three lines

#### Scenario: A full stance and full profiles

- **WHEN** the stance and the domain profiles are both at their shipped bounds and the reply has the default size
- **THEN** the reply holds the stance before any profile entry, and as many whole entries as fit
- **AND** it names each entry that it gave up

#### Scenario: A stance is no find

- **WHEN** the packet holds leads and a stance, and the reply has room for stance lines but for nothing that the turn reached
- **THEN** the reply is the refusal `RECALL_NEEDS_ROOM`

### Requirement: A cut reply words the owed lines shortly

When a reply does not fit as released, the fit SHALL word the owed blocks shortly before it gives up anything, whatever the size. Neighbouring stance lines of one page SHALL share one item `{ref, lines}`: `ref` is the page's reference, without a unit, and `lines` holds the exact texts in their order. The `about` of `domain_profiles` SHALL take its short form. The rewording SHALL NOT count as a cut, and a block's generation SHALL be the one computed before it.

#### Scenario: Three lines of one page

- **WHEN** the stance holds "Never uses exclamation marks.", "Gives prices with tax." and "Signs with the first name." from one page, and the reply is too long
- **THEN** `stance.items` holds one item with the page's reference and the three texts in `lines`

#### Scenario: Leads and profile entries keep their fields

- **WHEN** the owed blocks of a reply are reworded
- **THEN** each lead has the references that it was released with, and each profile entry has its `domain`, `label`, `lines` with their references, `basis` and `subjects`

#### Scenario: The rewording alone is enough

- **WHEN** the reply fits once its owed blocks are reworded
- **THEN** it holds everything that was released, `omitted` is absent, and `user_summary`, `limits` and `next_action` stay as they were

#### Scenario: A reply that fits

- **WHEN** the released reply fits its size
- **THEN** each stance line keeps its own item with `ref` and `text`, and the profiles keep the long framing

#### Scenario: The reworded stance is held

- **WHEN** a reply held the whole stance in its short form and the caller returns the token
- **THEN** the next packet marks the stance `unchanged`

### Requirement: A reply counts the standing lines that it lacks

When an owed line was given up, `limits` SHALL count the standing lines that the reply lacks, those of whole entries included, name their subjects, and tell the agent to get them before it writes or decides for the person. Every form of the status SHALL carry that limit, and no step SHALL cut it. While the reply holds a part of the block, `stance.omitted` SHALL count the lines that the fit gave up, and `domain_profiles.omitted` SHALL name each entry that it gave up.

#### Scenario: A profile entry was given up

- **WHEN** the reply holds the stance and one of two owed entries, and gave up the entry Cooking with four lines
- **THEN** `omitted` names `domain_profiles`, and the block's `omitted` names Cooking with its page
- **AND** `limits` says that the reply leaves out 4 standing lines, for Cooking, and names the recall that has more room

#### Scenario: Stance lines were given up in the shortest status

- **WHEN** a small reply holds the first lead, the shortest status and one of three stance lines
- **THEN** `stance.omitted` is 2 and `limits` says that two standing lines for every chat are missing

#### Scenario: Nothing owed was given up

- **WHEN** a cut reply holds every owed line
- **THEN** `limits` says nothing of standing lines

#### Scenario: How to get the lines

- **WHEN** the reply that gave up an owed line had less than the largest size
- **THEN** `limits` names a new recall with the largest size
- **AND** in a reply that already had the largest size it names `read_page` with the page of the first line that was given up

## MODIFIED Requirements

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL give up its parts in the order of the scenario "The complete order", each only when the reply is still too long without all parts before it. A list SHALL shorten from its end, never inside an item, and rows by whole collections. A stance line and a profile entry SHALL go whole. Freed room SHALL go back in the reverse order, the items of a block from the front: the owed stance lines, then the owed profile entries, before the leads after the third.

#### Scenario: The complete order

- **WHEN** a packet holds every block, and the reply must be shorter and shorter
- **THEN** its parts go in this order:
  1. a block that this list does not name;
  2. the text that explains a rules block that was checked and holds no rule;
  3. `owner_page`;
  4. `related`;
  5. `domain_registers`;
  6. the general list of `skills`, down to the turn's own items and a count;
  7. `map`;
  8. `learning`;
  9. `vocabulary_delta`;
  10. `episode_due`;
  11. the longer text of `capture_policy`, never its shortest form;
  12. the `unchanged` entries of `domain_profiles`, and the block when no entry in it is owed;
  13. `relevant_due_refs`;
  14. the turn's own `skills`;
  15. the text that explains every other rules block, which beside a rule becomes one sentence;
  16. `records`;
  17. `subject_records`;
  18. `positions`;
  19. the leads after the third;
  20. the rows of `agenda`, down to its counts, when an owed line would otherwise go;
  21. the owed profile entries;
  22. the owed stance lines;
  23. the third lead, then the second;
  24. a rules block that holds no rule;
  25. the owner's approaches for the task, then the first lead;
  26. the rules in force;
  27. `anchors`;
  28. `ambiguity`;
  29. `turn_slice`;
  30. in the shortest status, the first lead, which then does not go at 25

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list and the map are cut and the policy is shortened, and the named pages and the rules in force stay
- **AND** an owed stance line is missing only when it does not fit in the room of the positions, rows and leads after the third

#### Scenario: A large block leaves room

- **WHEN** the reply gives up a long profile entry and a stance line that was given up now fits
- **THEN** the reply holds the stance line, before any lead after the third comes back

#### Scenario: Later leads yield to an owed line

- **WHEN** the reply holds an owed stance, an owed profile entry and eight leads, and is too long by less than five leads
- **THEN** leads go from the eighth down, and the stance and the entry stay whole

#### Scenario: A profile entry goes before a stance line

- **WHEN** no lead after the third is left and the reply is still too long
- **THEN** the last owed profile entry goes whole, then the entries before it, and only then the last stance line

#### Scenario: No rule is in force

- **WHEN** the rules block holds no rule and the reply is too long
- **THEN** the text that explains the block goes before any other block, and every other field stays, an empty list too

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

### Requirement: A reply with leads holds the first one before the owner's approaches

A cut reply SHALL place the first lead before the owner's approaches for the task, and those before the other leads. An approach SHALL NOT count as a lead. The first three leads and the approaches SHALL outlive the owed lines, and the leads after the third SHALL NOT. Whenever the packet holds leads and the first one fits beside the shortest status, the reply SHALL hold it. For one packet, a larger reply SHALL NOT lose the first lead that a smaller one holds.

#### Scenario: A selected approach with a long contract

- **WHEN** the packet holds a selected approach and leads, and the approach leaves no room for a lead beside the whole status
- **THEN** the status takes a shorter form and the reply holds the first lead

#### Scenario: The next step names an approach that was cut

- **WHEN** `next_action` says to follow the contract of a returned method, and the reply holds the first lead but no approach
- **THEN** `next_action` names a step for what the reply holds

#### Scenario: A long approach leaves no room for the stance

- **WHEN** the approach's contract and the first three leads leave no room for an owed stance
- **THEN** the approach and the three leads stay, and `limits` counts the stance lines that the reply lacks

### Requirement: A fitted reply keeps its status

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the caller's unsettled saves and an order to discard held skills. Only when a find, a lead or a rule would otherwise get no room MAY it shorten: first the agenda to its counts, cut rows and unchecked coverage, then `user_summary`, `limits` and `next_action` to a short sentence each. For an owed line only the agenda SHALL shorten.

#### Scenario: The words of the status are short

- **WHEN** `user_summary`, `limits` and `next_action` take their short sentences
- **THEN** an update notice waits for a later reply

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The agenda's rows leave no room for the stance

- **WHEN** no lead after the third is left, and the stance fits only without the agenda's rows
- **THEN** the agenda goes to its counts and the reply holds the stance, with `user_summary` and `next_action` in their whole form

#### Scenario: The first recall of a conversation on a chat surface

- **WHEN** a packet carries `later_turns` and the reply is cut at any size
- **THEN** the reply holds `later_turns`, because the engine does not offer it to a call with a token

#### Scenario: A limit names query_records and the status is short

- **WHEN** a released limit says that rows were not searched or may be missing, and `limits` takes its short form
- **THEN** `limits` still sends the agent to `query_records`, with the names of collections that were not searched

#### Scenario: Agreed follow-ups without their rule

- **WHEN** the agenda is reduced to its counts
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part

### Requirement: Only what a reply holds counts as delivered

The continuity token SHALL NOT attest a block that the reply cut, and the served-context row SHALL NOT name what the fit cut. For the token, a block that lacks one owed line or entry is cut. An owed block that the reply holds whole in its short form is not cut, nor is a profiles block that lacks only `unchanged` entries. A notice that comes once and that the fit leaves out SHALL still be owed. A refusal delivers nothing and SHALL leave no served-context row.

#### Scenario: The next call sends the cut block

- **WHEN** a reply cut the map and the caller returns its token
- **THEN** the token does not name the map's generation, so the next recall does not call the map unchanged

#### Scenario: A vocabulary notice did not fit

- **WHEN** a reply has no room for a new vocabulary notice
- **THEN** the notice is still owed to that conversation

#### Scenario: One stance line was given up

- **WHEN** a reply holds two of three stance lines and the caller returns its token
- **THEN** the next packet holds the stance with all three lines, not `unchanged`

#### Scenario: An unchanged profile was left out

- **WHEN** the caller holds the current Cooking profile, and a cut reply leaves out its `unchanged` entry
- **THEN** the token still names the profile's generation, and the next recall about cooking does not send its lines again
