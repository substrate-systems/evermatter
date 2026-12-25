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

### Requirement: A cut reply names each lead once

In a default reply that does not fit as released, a lead of `task_context` SHALL lose `read_ref` and keep `ref` when `read_page` opens that `ref` for this caller as the lead's own page. Otherwise it SHALL keep both. This SHALL be the first step, before any block goes. It SHALL NOT count as a cut, and the lead's title SHALL stay. The served-context row SHALL still hold the page's path, and `next_action` SHALL name the reference that the leads hold.

#### Scenario: A page with an id

- **WHEN** a lead's `ref` is the page's id reference and its `read_ref` is the page's path, and the reply is too long
- **THEN** the lead holds `ref` alone, and `read_page` with it returns the page and its path

#### Scenario: A page without an id

- **WHEN** a lead's `ref` and `read_ref` are the same path, and the reply is too long
- **THEN** the lead holds `ref` alone

#### Scenario: Two pages hold one id

- **WHEN** two pages that the caller may see hold the same id, one of them is a lead, and the reply is too long
- **THEN** that lead keeps both references, because a read of the id is refused as ambiguous and a read of the path is not

#### Scenario: The twin is hidden

- **WHEN** a restricted caller is served a lead whose id a page that it may not see holds too
- **THEN** the lead holds `ref` alone, exactly as without the other page

#### Scenario: One reference is enough

- **WHEN** the reply fits once its leads hold one reference each
- **THEN** `omitted` is absent, and `user_summary` and `limits` stay as they were

#### Scenario: An approach keeps its read reference

- **WHEN** a cut reply holds one of the owner's approaches in `task_context.methods`
- **THEN** the approach has the `read_ref` that it was released with

### Requirement: A cut reply words the owed lines shortly

When a reply does not fit as released, the fit SHALL word the owed blocks shortly before it takes any step, whatever the size. Neighbouring stance lines of one page SHALL share one item `{ref, lines}`: `ref` is the page's reference, without a unit, and `lines` holds the exact texts in their order. The `about` of `domain_profiles` SHALL take its short form. The rewording SHALL NOT count as a cut, and a block's generation SHALL be the one computed before it.

#### Scenario: Three lines of one page

- **WHEN** the stance holds "Never uses exclamation marks.", "Gives prices with tax." and "Signs with the first name." from one page, and the reply is too long
- **THEN** `stance.items` holds one item with the page's reference and the three texts in `lines`

#### Scenario: Profile entries keep their fields

- **WHEN** the owed blocks of a reply are reworded
- **THEN** each profile entry has its `domain`, `label`, `lines` with their references, `basis` and `subjects`

#### Scenario: The rewording alone is enough

- **WHEN** the reply fits once its owed blocks are reworded
- **THEN** it holds everything that was released, `omitted` is absent, and `user_summary`, `limits` and `next_action` stay as they were

#### Scenario: A reply that fits

- **WHEN** the released reply fits its size
- **THEN** each stance line keeps its own item with `ref` and `text`, and the profiles keep the long framing

#### Scenario: The reworded stance is held

- **WHEN** a reply held the whole stance in its short form and the caller returns the token
- **THEN** the next packet marks the stance `unchanged`

### Requirement: The stance names the pages whose lines did not fit

A `stance` block whose own bound left lines out SHALL carry `omitted_pages`: the references of the pages that hold those lines, each once, in the stance's order, at most three. It SHALL name only pages that this caller may read, under the rule that admits the lines themselves. A block that left nothing out SHALL carry none.

#### Scenario: Another page fills the bound

- **WHEN** the lines of a first page fill the stance's bound, and three lines of the global profile do not fit
- **THEN** `omitted` is 3 and `omitted_pages` holds the global profile's reference, although the block holds no line of that page

#### Scenario: Every line fits

- **WHEN** the stance's bound holds every line
- **THEN** the block has no `omitted_pages`

### Requirement: The page list changes no token and may be absent

The stance's generation SHALL NOT depend on `omitted_pages`, so a caller's token from before the field stays valid. A read engine that does not write the field yet SHALL leave it out, and the reply then SHALL give the number and name no page. A comparison of two engines' replies SHALL NOT count this absence as a difference.

#### Scenario: An engine does not write the field yet

- **WHEN** a packet has `omitted` 3 and no `omitted_pages`
- **THEN** the reply says that three standing lines are missing and names no page, and the stance's generation is the one that an engine with the field gives

### Requirement: An owed block says what it lacks

A default reply that holds an owed stance SHALL carry `stance.omitted` when it is above zero, also a reply that fits: the number of stance lines that the reply lacks, those that the stance's own bound left out and those that the cut gave up. `omitted_pages` SHALL stand beside it when the bound left lines out. While a cut reply holds a part of the profiles block, `domain_profiles.omitted` SHALL name each entry that it gave up.

#### Scenario: The bound left lines out of a reply that fits

- **WHEN** a reply fits as released, and the stance's own bound left three lines out
- **THEN** `stance.omitted` is 3, and `omitted_pages` names where they are

#### Scenario: Both causes

- **WHEN** the stance's own bound left three lines out and the cut gave up two more
- **THEN** `stance.omitted` is 5

### Requirement: A reply counts the standing lines that it lacks

In a cut reply that lacks owed lines, or that owes a stance whose own bound left lines out, `limits` SHALL count the standing lines that are missing, for both causes, with those of whole entries. It SHALL say what to do for each cause: a new recall for what the cut gave up, `read_page` for what the bound left out. The sentence SHALL take a short form once the agenda gave up its rows for the day, and SHALL be absent in the shortest status, where `omitted` alone names the block.

#### Scenario: A profile entry was given up

- **WHEN** the reply holds the stance and one of two owed entries, gave up the entry Cooking with four lines, and the stance's bound left nothing out
- **THEN** `omitted` names `domain_profiles`, and the block's `omitted` names Cooking with its page
- **AND** `limits` says that 4 standing lines are missing, for Cooking, and names the recall that has more room

#### Scenario: Both causes in one sentence

- **WHEN** the cut gave up four lines, and the stance's own bound left three out
- **THEN** `limits` says that 7 standing lines are missing: 4 come with a new recall, 3 with `read_page` and the page that holds them

#### Scenario: Only the bound left lines out

- **WHEN** a cut reply holds every owed line, and the stance's own bound left three lines out
- **THEN** `limits` counts 3 and names `read_page`, not a new recall

#### Scenario: The largest size was not enough

- **WHEN** the reply that gave up an owed line already had the largest size
- **THEN** `limits` names `read_page` with the page of the first line that was given up

#### Scenario: The shortest status

- **WHEN** a small reply holds the first lead, the shortest status and one of three owed stance lines
- **THEN** `omitted` names `stance`, `stance.omitted` is 2, and `limits` has no sentence on standing lines

#### Scenario: Nothing is missing

- **WHEN** a cut reply holds every owed line and the stance's bound left nothing out, or the caller holds the stance
- **THEN** `limits` says nothing of standing lines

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
  21. the rows of `agenda` other than those for `today` and `overdue`, down to their counts;
  22. the owed stance lines beyond the first half;
  23. the owed profile entries;
  24. the first half of the owed stance;
  25. the third lead, then the second;
  26. a rules block that holds no rule;
  27. the owner's approaches for the task, then the first lead;
  28. the rules in force;
  29. `anchors`;
  30. `ambiguity`;
  31. `turn_slice`;
  32. in the shortest status, the first lead, which then does not go at 27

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
