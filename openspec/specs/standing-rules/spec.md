# standing-rules Specification

## Purpose

Recall shows the rules that apply on the pages a turn reaches and tells the caller whether it checked for replacements.

## Requirements

### Requirement: Standing Units Are Selected By A Declared Trait
The system SHALL treat a semantic unit as a standing unit only when its resolved category, or its kind, carries the trait `standing` in the shipped pack or in a reviewed vault registry save. The shipped pack SHALL give the trait to the categories `decision` and `constraint` and to the kinds `decision` and `constraint`. The system SHALL NOT select standing units by a category name, a word list or the unit's text.

#### Scenario: A shipped decision is a standing unit
- **WHEN** a compiled page holds `- [decision] 2026-03-02: The team keeps nightly backups on the second tool only.`
- **THEN** recall treats that unit as a standing unit

#### Scenario: A vault category declared standing
- **WHEN** a reviewed save of the vault registry declares category `house_rule` with `traits: [standing]`
- **THEN** units of that category are standing units

### Requirement: Recall Serves The Standing Rules On The Turn Slice's Leads
Every served maps response SHALL carry a `standing_rules` block after `positions`, compiled after the turn slice and before task discovery. It SHALL hold the current standing units on the slice's lead pages that the caller may see, except stance and profile pages and `position` units, ranked by shared turn terms, then newest, then later line. Each item SHALL carry its text, unit and page references, page title, `shares_turn_terms`, `replaced` and any authored date.

#### Scenario: A settling decision reaches the agent
- **WHEN** a turn slice lead is a compiled page whose `[decision]` unit shares terms with the turn
- **THEN** the block's first item carries that unit's text, page title and reference, with `shares_turn_terms: true` and no `date` unless the unit has an authored date

#### Scenario: A cut discovery still serves the slice's rule
- **WHEN** the request deadline cuts task discovery and the turn slice's first lead holds a standing unit
- **THEN** the block carries that unit

#### Scenario: A unit that is both a position and a rule
- **WHEN** a unit's category carries `position` and its kind carries `standing`
- **THEN** the unit does not appear in `standing_rules`

#### Scenario: A hidden page contributes nothing
- **WHEN** a page the caller may not see holds a standing unit that shares terms with the turn
- **THEN** no unit of that page appears in the block and the block does not name the page

### Requirement: The Standing Rules Block Reports Every State
The block SHALL report `ready`, `empty`, `partial` or `unavailable`. It SHALL report `unavailable` with reason `budget`, `currency`, `disabled`, `failed`, `guard`, `slice_off` or `slice_unavailable`, and `partial` with reason `truncated` beyond its row cap. With replacement coverage unproven it SHALL stay `ready` with `supersession: unchecked` and reason `replacement_unproven`. A fault SHALL NOT change the slice or abstain the recall.

#### Scenario: An empty turn still carries the block
- **WHEN** a maps response has no turn slice lead, as the empty-turn session fetch does
- **THEN** it carries a `standing_rules` block with state `empty` and no items

#### Scenario: Load does not hide a rule
- **WHEN** an unrestricted caller's bounded replacement walk cannot prove coverage
- **THEN** the block serves its items with `supersession: unchecked` and reason `replacement_unproven`

#### Scenario: A fault is a state
- **WHEN** compiling the block raises an exception other than unavailable currency
- **THEN** the response carries the block as `unavailable` with reason `failed`, and the turn slice and the rest of the response are unchanged

#### Scenario: Currency that cannot be read
- **WHEN** a write lands while the block reads a page's units
- **THEN** the block is `unavailable` with reason `currency`

### Requirement: A Standing Rule Carries The Rule It Replaced
An item whose unit replaced a unit on the same page SHALL carry `replaced` with that predecessor's text, date and reference, counted against that page's text bound. With several predecessors it SHALL show the first standing one, else the first, and `more` SHALL count the others. Otherwise, and when the bound has no room, `replaced` SHALL be null. A cross-page predecessor SHALL NOT be read.

#### Scenario: A rule shows the rule it replaced
- **WHEN** an earlier `[constraint]` unit was replaced on its page through `supersede_observation`
- **THEN** the newer unit's item carries the earlier unit's text, date and reference in `replaced`

#### Scenario: A rule shows the unit of another kind it replaced
- **WHEN** a `[decision]` unit replaced a `[requirement]` unit on its page, and `requirement` does not carry `standing`
- **THEN** the decision's item carries the earlier unit's text, date and reference in `replaced`

#### Scenario: A rule replaced several units
- **WHEN** a `[decision]` unit replaced a `[finding]` unit and a `[constraint]` unit on its page
- **THEN** `replaced` carries the constraint's text and `more` is 1

#### Scenario: An answering relation is not a replacement
- **WHEN** a `[decision]` unit names an open question through an `answers` relation
- **THEN** the decision's item carries `replaced: null`

### Requirement: The Terminal Guard Is The Positions Guard
The terminal guard SHALL decide the block by the rules that decide `positions`. It SHALL re-decide every served unit, predecessor, ref and counted unit against its verdict and its page's current text bound, predecessors counting as prose. Any failure SHALL make the block `unavailable` with reason `guard`, keeping `about` and `supersession`. Every outcome SHALL be pinned and keep its own reason.

#### Scenario: A page hidden after compile
- **WHEN** a page's units were compiled into the block and the caller may no longer see that page at the terminal guard
- **THEN** the block is `unavailable` with reason `guard` and names no unit of that page

#### Scenario: A predecessor that no longer fits
- **WHEN** a page's bound tightens after compile so that an item fits but the item and its predecessor do not
- **THEN** the block is `unavailable` with reason `guard`

#### Scenario: A restricted caller keeps a trail within the bound
- **WHEN** a restricted caller's page bound holds an item and its predecessor
- **THEN** the block serves both and the guard passes

#### Scenario: A page bound tightened after compile
- **WHEN** a page had no text bound at compile and has a small bound at the terminal guard
- **THEN** the block is `unavailable` with reason `guard`

### Requirement: A Page Released Without Its Sources Serves No Lines
Unit admission SHALL refuse every unit of a page that the caller may read only with its sources' names removed. This covers every block that admission feeds: `standing_rules`, `positions`, the stance and the domain profiles. The terminal guard of each block SHALL decide the same again. The refused units SHALL NOT be counted or named. The caller's read of the page itself is unchanged.

#### Scenario: A guest reaches an approved page whose source is withheld
- **WHEN** a caller's turn reaches a page that an approval releases to that caller without naming its withheld source
- **THEN** the blocks serve, count and name no unit of that page, also when the page's title names the source

#### Scenario: The owner reaches the same page
- **WHEN** a caller who may read the source recalls the same turn
- **THEN** the blocks serve the page's units

### Requirement: The Standing Rules Block States Whether Replacement Was Checked
The block SHALL carry `supersession: checked` when recall retired cross-page replaced units for the caller, and `supersession: unchecked` otherwise.

#### Scenario: A restricted caller
- **WHEN** a caller without unrestricted source access recalls a turn whose slice lead holds a standing unit
- **THEN** the block carries `supersession: unchecked`

### Requirement: The Standing Rules Block Frames Rules By Their Pages
The block's first field SHALL be `about` in every state except an empty turn. It SHALL say the items are rules recorded on the turn's leads, each page saying whose rule it is. It SHALL tell the agent to apply a rule that settles the turn, naming its title and date; to ask when the person revisits it or none settles the turn; and never to apply a rule that does not settle the question.

#### Scenario: The framing leads the block
- **WHEN** a maps response serves the block with items
- **THEN** `about` is the block's first field

### Requirement: The Standing Rules Framing Keeps Unknowns Visible
The framing SHALL tell the agent to say that a later change may not be shown when `supersession` is `unchecked`, and that rules may exist that are not shown when the block is `partial` or `unavailable`.

#### Scenario: An unavailable block is not read as no rule
- **WHEN** the block is `unavailable`
- **THEN** its `about` tells the agent that rules may exist that are not shown

### Requirement: The Default Reply Carries Every State Of The Block
The default compact reply SHALL carry the block in every state with its `state`, `reason` and `supersession`, and, when present, its `about`, `items` with each item's fields, `overflow_refs` and `omitted`. `limits` SHALL name an `unavailable` block as rules in force that could not be read, except with reason `slice_off` or `disabled`, which it SHALL name as turned off.

#### Scenario: A connector client sees "could not check"
- **WHEN** a client receives the default compact reply and the block is `unavailable`
- **THEN** the reply carries the block with its reason and `limits` names it

#### Scenario: A connector client sees an unchecked rule as unchecked
- **WHEN** a restricted caller receives the default compact reply for a turn whose slice lead holds a standing unit
- **THEN** the reply carries the block with `supersession: unchecked` and the item's `replaced`

### Requirement: The Standing Rules Block Proves Its Cost
The block SHALL issue one batched semantic-unit query per recall over the turn slice's lead pages, under its time cap and row cap. On the recall latency instrument, at the 6 s hook door and the connector door, its 90th-percentile stage time SHALL stay within `standing_rules_seconds()`, whether or not the slice's leads hold a standing unit, counting an `unavailable` round as over it. At the 6 s hook door, no turn's median task-lead count SHALL fall below its median without the block.

#### Scenario: One query for the block
- **WHEN** a turn slice serves five leads
- **THEN** the block issues one semantic-unit query over at most those five parent pages
