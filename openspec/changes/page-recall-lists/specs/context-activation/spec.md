## ADDED Requirements

### Requirement: Each list of a recall shows a first page and says what is left

A connector recall SHALL show at most one page of whole items of each paged list, in the order of the packet. A list read to its end SHALL then carry `total` and `remaining`; the leads, the matching lines and the pages the message reached SHALL carry `more_may_match`. Each such list SHALL carry `more`. A list shown in full SHALL carry none of them. Counts SHALL cover only items that the caller may see.

#### Scenario: More rules than a page
- **WHEN** a turn reaches 34 rules in force and the page holds 20
- **THEN** the reply shows the first 20, `total` 34, `remaining` 14 and `more`

#### Scenario: Leads
- **WHEN** the caller or the owner sets a page smaller than the leads that a turn reaches
- **THEN** the leads carry `more_may_match` and `more`, and no total

### Requirement: A shipped first page leaves out nothing that has room

The shipped first pages SHALL hold twenty items, six for the matching lines, and for the map and the skills all that the recall chose, up to 100.

#### Scenario: Nothing is held back while there is room
- **WHEN** a default reply has room for every lead, map entry and skill that the recall chose
- **THEN** it shows all of them

### Requirement: The other doors carry the values beside whole lists

The API, the command line and full detail SHALL carry the `more` value of each list in `paging`. They SHALL show first pages only where the caller sends `limit`.

#### Scenario: A local recall
- **WHEN** the command line recalls without `limit`
- **THEN** its lists are those of the packet, and `paging` holds a value for each that the connector accepts

### Requirement: A more value reads the next page of one list

`recall_context` SHALL accept `more` and return the next page of that list alone, whichever door printed the value. It SHALL need no other argument, unless the words of the recall are too long to travel in it: the call SHALL then ask for the same turn and conversation. A value that no recall returned SHALL be refused with what to send instead. A page SHALL show only what a recall would show the caller now.

#### Scenario: To the end
- **WHEN** a caller passes each `more` back until a page carries none
- **THEN** it has read every item once, and `remaining` is 0

#### Scenario: The list changed
- **WHEN** an item left or joined the list after its last page
- **THEN** the reply carries `list_changed` and says how to read the list from its start

#### Scenario: One item longer than the reply
- **WHEN** the next item alone is longer than the reply may be
- **THEN** it is cut, says so, and names the call that reads it whole

### Requirement: The caller and the owner set the size of a page

`limit` SHALL set the most items of a page, from 1 to 100: of the next page with `more`, and otherwise of the first page of every list but the agenda. The vault's conventions SHALL set the most items of each first page with `<list>_page`. A reply with a list that goes on SHALL say once that both can and how to read on, unless that text would take more than a twentieth of the size. A character bound of 0 SHALL keep its list off on every page.

#### Scenario: The owner wants more rules
- **WHEN** the vault sets `standing_rules_page` to 40
- **THEN** a recall shows up to 40 rules on its first page

### Requirement: The other lists shorten before the rows and the skills yield

A reply that has to shrink SHALL first cut each list but the skills, the rows and the agenda to three items, and drop a list only after that. The skills SHALL then shorten to those of the turn, and the rows later. Freed room SHALL go back to what was cut. A shortened list SHALL carry its counts and `more`; the smallest form of a reply SHALL name it in `omitted` instead. A small size MAY so show fewer leads at once.

#### Scenario: A smaller reply
- **WHEN** a caller asks for 11,000 characters and the first pages are longer
- **THEN** rules, matching lines, leads and map each keep at least three items, and each that lacks some carries `more`

### Requirement: The prompt hook names the next page of what it printed in part

The hook SHALL name the next page of each list that it printed only in part, from the last item it printed, while its output has room under the client's cut. The value SHALL work through the connector.

#### Scenario: From the hook to the connector
- **WHEN** the hook prints the first rules of a longer list and an agent passes the value it printed
- **THEN** the page starts behind the last rule that the hook printed

## MODIFIED Requirements

### Requirement: What the turn reached outlives what rides on every call

A reply that is too long SHALL first shorten its lists to a short page. Then it SHALL drop the skills, the map and the standing preferences, and shorten the saving policy, before the rows, the positions, the matching lines and the leads, and those before the rules in force, the choices of an ambiguous message and the pages that it names. A list SHALL shorten from its end, never inside an item, and rows by whole collections. Freed room SHALL go back to dropped blocks, the most wanted first.

#### Scenario: A short reply holds the turn's material

- **WHEN** a reply of 2,500 characters cannot hold everything
- **THEN** the skills list, the map and the preferences are cut and the policy is shortened, and the named pages and the rules in force stay

#### Scenario: A large block leaves room

- **WHEN** the reply shortens the saving policy and the preferences that were dropped before it now fit
- **THEN** the reply holds the preferences

#### Scenario: No rule is in force

- **WHEN** the rules block holds no rule and the reply is too long
- **THEN** the text that explains the block goes before any other block, and every other field stays, an empty list too

#### Scenario: The rules could not be read

- **WHEN** the rules block says that the rules could not be read and the reply is too long
- **THEN** the text that says that rules may exist goes only after the skills list, the map and the preferences

#### Scenario: A block with rules does not fit whole

- **WHEN** the text that explains the rules block takes the room of a rule
- **THEN** one sentence on how to use a rule replaces that text before any rule is cut
- **AND** where later changes to the rules were not checked, the short text tells the agent to say that one may not be shown

#### Scenario: A block without a rule costs the only lead

- **WHEN** a rules block that holds no rule and the first lead do not both fit, also without the block's text
- **THEN** the whole block goes and `omitted` names it

### Requirement: A reply never hides that a rule may exist

A cut reply that lacks a rule in force of its packet SHALL count it in the block's `remaining` beside `more`, or say in `limits` that rules may exist that it does not show, and how to look. It SHALL say the latter too where it cut the block or its text of rules that were not read in full, in every form of the status. A block that was checked and holds no rule SHALL NOT cause it. A held rule SHALL count for the choice of the status form as the first lead does; the lead SHALL win a tie.

#### Scenario: A rule was cut

- **WHEN** the packet holds two rules and the reply holds one or none, at any size
- **THEN** the block counts the missing rule in `remaining` and carries `more`, or `limits` says that rules in force may exist that this reply does not show

#### Scenario: The rules could not be read and the text went

- **WHEN** the rules block is unavailable and the reply holds it without its text, or not at all
- **THEN** `limits` says the same

#### Scenario: Checked and none

- **WHEN** the rules block was checked, holds no rule, and is cut
- **THEN** `limits` says nothing of rules

#### Scenario: Only the short status leaves room for a rule

- **WHEN** a lead fits beside the whole status, and a lead and a rule fit beside a shorter one
- **THEN** the status takes the shorter form
