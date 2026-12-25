# Context Activation Specification

## ADDED Requirements

### Requirement: The served-context row names lines, not only pages

The short wording of a cut reply SHALL NOT enter the served-context row. The row SHALL name the ref of each standing line that the reply holds.

#### Scenario: A cut reply holds two of a page's three lines

- **WHEN** a cut reply holds two of three stance lines of one page in one item
- **THEN** the row names those two lines by their own refs, and neither the third line nor the bare page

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

A default reply SHALL hold the owed stance and the owed profile entries whole when they fit beside the reply's status, the agenda's rows for `today` and `overdue`, the rules block with every rule in force, or the block that says that no rule is, the first three leads with the owner's approaches, `anchors`, `ambiguity` and `turn_slice`. An owed line SHALL NOT count as something that the turn reached.

#### Scenario: A stance beside many leads

- **WHEN** the packet holds a stance of three lines and ten leads, the caller returned no token, and the reply of the default size is too long
- **THEN** the reply holds all three lines and at least the first three leads
- **AND** leads after the third are cut before any of the three lines

#### Scenario: A stance is no find

- **WHEN** the packet holds leads and a stance, and the reply has room for stance lines but for nothing that the turn reached
- **THEN** the reply is the refusal `RECALL_NEEDS_ROOM`

### Requirement: The first half of the stance outlives the profiles

Where owed lines do not all fit, the stance lines beyond the first half SHALL go first, then the owed profile entries, then the first half. The first half SHALL be the lines, from the first, that together stay within half of `budgets.stance_max_chars`, each counted as that bound counts it, and always the first line.

#### Scenario: A full stance and a small profile

- **WHEN** the stance is at its shipped bound, the message touches the Cooking profile, and both do not fit whole
- **THEN** the reply holds the first half of the stance and the whole profile, and gives up stance lines from the end
- **AND** `limits` counts those lines

#### Scenario: The rest of the stance comes on the next call

- **WHEN** a reply held the first half of the stance and the whole Cooking profile, and the caller returns its token with the next message about cooking
- **THEN** the token names the profile and not the stance, so the packet holds the profile `unchanged` and the stance with all its lines
- **AND** the reply holds the whole stance where it fits as "Owed lines arrive before the later leads" says, because no owed profile stands before its later lines

#### Scenario: Profiles that do not fit

- **WHEN** the first half of the stance fits and only one of two owed entries does
- **THEN** the reply holds the first half and the first entry, and names the other entry

### Requirement: A cut reply words the owed lines shortly

When a reply does not fit as released, the fit SHALL word the owed blocks shortly before it takes any step, whatever the size. In the stance and in each profile entry, neighbouring lines of one page SHALL share one item `{ref, lines}`: `ref` is the page's reference, without a unit, and `lines` holds the exact texts in order. `domain_profiles.about` SHALL take its short form. The rewording SHALL NOT count as a cut, and a block's generation SHALL be the one computed before it.

#### Scenario: Three lines of one page

- **WHEN** the stance holds "Never uses exclamation marks.", "Gives prices with tax." and "Signs with the first name." from one page, and the reply is too long
- **THEN** `stance.items` holds one item with the page's reference and the three texts in `lines`

#### Scenario: A profile entry names its page once

- **WHEN** the Cooking profile holds a preference and a goal on one page, the goal has a review date, and the reply is too long
- **THEN** the entry's `lines` holds one item with the page's reference and two strings, each with its category before the text, and the goal's with its review date, as the hook shows them
- **AND** the entry has its `domain`, `label`, `basis` and `subjects`

#### Scenario: The rewording alone is enough

- **WHEN** the reply fits once its owed blocks are reworded
- **THEN** it holds everything that was released, `omitted` is absent, and `user_summary`, `limits` and `next_action` stay as they were

#### Scenario: A reply that fits

- **WHEN** the released reply fits its size
- **THEN** each stance line and each profile line keeps its own item with `ref` and `text`, and the profiles keep the long framing

#### Scenario: The reworded stance is held

- **WHEN** a reply held the whole stance in its short form and the caller returns the token
- **THEN** the next packet marks the stance `unchanged`

### Requirement: An owed block says what it lacks

A default reply that holds an owed stance SHALL carry `stance.omitted` when it is above zero, also a reply that fits: the number of stance lines that the reply lacks, those that the stance's own bound left out and those that the cut gave up. While a cut reply holds a part of the profiles block, `domain_profiles.omitted` SHALL name each entry that it gave up.

#### Scenario: The bound left lines out of a reply that fits

- **WHEN** a reply fits as released, and the stance's own bound left three lines out
- **THEN** `stance.omitted` is 3

#### Scenario: Both causes

- **WHEN** the stance's own bound left three lines out and the cut gave up two more
- **THEN** `stance.omitted` is 5

### Requirement: A reply counts the standing lines that it lacks

In a cut reply that lacks owed lines, or that owes a stance whose own bound left lines out, `limits` SHALL count the standing lines that are missing, for both causes, with those of whole entries. For what the cut gave up it SHALL name a new recall with more room. For what the stance's own bound left out it SHALL say that the list for every chat is full, and SHALL name no page.

#### Scenario: A profile entry was given up

- **WHEN** the reply holds the stance and one of two owed entries, gave up the entry Cooking with four lines, and the stance's bound left nothing out
- **THEN** `omitted` names `domain_profiles`, and the block's `omitted` names Cooking with its page
- **AND** `limits` says that 4 standing lines are missing, for Cooking, and names the recall that has more room

#### Scenario: Both causes in one sentence

- **WHEN** the cut gave up four lines, and the stance's own bound left three out
- **THEN** `limits` says that 7 standing lines are missing: 4 come with a new recall, and for 3 the list for every chat is full

#### Scenario: Only the bound left lines out

- **WHEN** a cut reply holds every owed line, and the stance's own bound left three lines out
- **THEN** `limits` counts 3, says that the list for every chat is full, and names no new recall for them

#### Scenario: The largest size was not enough

- **WHEN** the reply that gave up an owed line already had the largest size
- **THEN** `limits` names `read_page` with the page of the first line that was given up

#### Scenario: Nothing is missing

- **WHEN** a cut reply holds every owed line and the stance's bound left nothing out, or the caller holds the stance
- **THEN** `limits` says nothing of standing lines

### Requirement: The count costs no first lead and no rule

The sentence on missing standing lines SHALL take a short form once the agenda gave up its rows for the day, and SHALL be absent in the shortest status. Before a rule in force goes, the sentence SHALL take its short form and then leave. Where it is absent, `omitted` alone SHALL name a block that was cut.

#### Scenario: The shortest status

- **WHEN** a small reply holds the first lead, the shortest status and one of three owed stance lines
- **THEN** `omitted` names `stance`, `stance.omitted` is 2, and `limits` has no sentence on standing lines

#### Scenario: Rules and no lead

- **WHEN** a packet holds two rules in force, an owed stance and no lead, and both rules fit the size only without the sentence on missing lines
- **THEN** the reply holds both rules, `omitted` names `stance`, and `limits` has no sentence on standing lines

### Requirement: A cut reply holds what fits after the fewest steps

The fit SHALL take the steps in their order and SHALL stop at the first one after which the reply fits. It SHALL NOT assume that a reply gets shorter with each step, because the sentence that counts a missing line can be longer than the line.

#### Scenario: One short line at the limit

- **WHEN** the only owed line is "Be brief.", and the size asked for rises one character at a time around the size at which the line fits
- **THEN** each reply fits its size, and holds the line whenever the reply with it fits in the same form of the status

## MODIFIED Requirements

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL give up its parts in the order of the scenario "The complete order", each only when the reply is still too long without all parts before it. A list SHALL shorten from its end, never inside an item, and rows by whole collections. A stance line and a profile entry SHALL go whole. Freed room SHALL go back in the reverse order, a block's items from the front, so owed lines SHALL come back before a lead after the third.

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
  20. the rows of `agenda` other than those for `today` and `overdue`, down to their counts;
  21. the owed stance lines beyond the first half;
  22. the owed profile entries;
  23. the first half of the owed stance;
  24. the third lead, then the second;
  25. a rules block that holds no rule;
  26. the owner's approaches for the task, then the first lead;
  27. the rules in force;
  28. `anchors`;
  29. `ambiguity`;
  30. `turn_slice`;
  31. in the shortest status, the first lead, which then does not go at 26

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list and the map are cut and the policy is shortened, and the named pages and the rules in force stay
- **AND** a line of the stance's first half is missing only when it does not fit in the room of the positions, the rows, the leads after the third and the owed profile entries

#### Scenario: A large block leaves room

- **WHEN** the reply gives up a long profile entry and a stance line that was given up now fits
- **THEN** the reply holds the stance line, before any lead after the third comes back

#### Scenario: Later leads yield to an owed line

- **WHEN** the reply holds an owed stance, an owed profile entry and eight leads, and is too long by less than five leads
- **THEN** leads go from the eighth down, and the stance and the entry stay whole

#### Scenario: The owed lines give way in three parts

- **WHEN** no lead after the third is left, the agenda holds only its rows for the day, and the reply is still too long
- **THEN** the stance lines beyond the first half go from the end, then the owed profile entries from the end, and only then the lines of the first half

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

A fitted reply SHALL keep `user_summary` with the vault's name, `limits`, `next_action`, `later_turns`, `store`, the abstention, the continuity token, the caller's unsettled saves, an order to discard held skills, and the agenda's rows for `today` and `overdue`, its counts and unchecked coverage. Only when a find, the first lead or a rule would otherwise get no room MAY it shorten: first those rows go, then `user_summary`, `limits` and `next_action` become a short sentence each.

#### Scenario: The words of the status are short

- **WHEN** `user_summary`, `limits` and `next_action` take their short sentences
- **THEN** an update notice waits for a later reply

#### Scenario: The agenda gives up its rows

- **WHEN** the agenda's rows leave no room for anything that the turn reached
- **THEN** the agenda keeps its counts, the number of rows not shown and its unchecked coverage

#### Scenario: The day's items outlive the later leads and the standing lines

- **WHEN** the owner asks "What do I have on today?", the packet holds two items for today, one overdue item, five for the next days, a full stance and ten leads, and the reply is too long
- **THEN** the two items for today and the overdue one stay, each with its state and id, before the second and third lead and before any owed line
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

- **WHEN** the agenda is reduced to its counts, or to its rows for `today` and `overdue`
- **THEN** neither its counts nor `user_summary` counts the agreed follow-ups, whose rule on when to raise them left with their part

### Requirement: A cut reply says what it left out

`omitted` SHALL name each block that the reply holds in part or not at all, except a profiles block that lacks only `unchanged` ones. When memory was cut, `user_summary` SHALL say so, and `limits` SHALL say that it may still be in memory and how to get it. For cut rows, `limits` SHALL name `query_records` and say that a page search finds none. No sentence SHALL claim content that was cut. `next_action` SHALL NOT point at a block that the reply lacks, nor call skills listed when only a part is.

#### Scenario: The rows were cut

- **WHEN** a reply leaves out rows of any collection, in part or whole
- **THEN** `limits` says to query the records before saying what the person has, whatever the recall itself lacked

#### Scenario: A cut reply to an ambiguous message

- **WHEN** the released summary says that `next_action` lists the choices, and the reply is cut
- **THEN** `user_summary` says that this reply lists them when it holds all, that it lists some when any was cut, and says nothing of them when it holds none

#### Scenario: A cut reply without a lead

- **WHEN** the released summary says to open a lead, and the reply holds no lead that can be opened
- **THEN** `user_summary` does not say to open one

#### Scenario: The list that the next step names was cut

- **WHEN** `next_action` points at a block that the reply no longer holds
- **THEN** it names a step for what the reply still holds, or a new recall with more room

#### Scenario: Only a profile that the caller holds went

- **WHEN** a cut reply leaves out the `unchanged` entry of the Cooking profile and holds every owed entry
- **THEN** `omitted` does not name `domain_profiles`, and nothing tells the agent to ask again for lines that it holds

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

### Requirement: Recall carries the owner's dated agenda
Every recall that is not withheld SHALL carry an `agenda` block for the owner, whatever the turn resolves, except
as "The agenda states what it could not check" says for a vault that keeps its collections in files. Its
parts SHALL be `today`, `waiting` (status declares `awaits`, any date), `overdue` (past `due`, or past the end
of a window with no start), `next_days` (the next seven days) and `ended_open`. A row SHALL appear in the first
part, in that order, whose rule it meets.

#### Scenario: An untopical question gets the agenda
- **WHEN** the owner asks "What do I have on today?" and recent activity is all engineering work
- **THEN** the reply carries the agenda with that day's windows, awaited items, overdue items and the next seven
  days, each with its state and id
- **AND** only a reply that must be cut may hold less: the rows for `today` and `overdue`, each with its state and
  id, and a count for every other part, until "A fitted reply keeps its status" lets those rows go too

#### Scenario: An approval awaited beyond the horizon
- **WHEN** an open item in an `awaits` status is dated ten days ahead
- **THEN** it appears under `waiting`

#### Scenario: An item retracted from its plan
- **WHEN** a dated item or row is retracted
- **THEN** the next agenda does not list it
