## ADDED Requirements

### Requirement: A correction of one line needs no tool that overwrites
The tool that replaces one claim SHALL be `add_observation`, and it SHALL carry no destructive mark. `edit_note` SHALL NOT list the action `supersede_observation`, and SHALL still accept it. No action that overwrites, removes or reverts text SHALL move to a tool without the mark.

#### Scenario: A client refuses marked tools
- **WHEN** a client refuses each tool with a destructive mark, and the person says that a stored claim is out of date
- **THEN** the agent stores the new claim with `add_observation`, and the old line stays readable

#### Scenario: A client holds the earlier tool list
- **WHEN** a caller sends `edit_note` with the action `supersede_observation`
- **THEN** the claim is replaced as before

#### Scenario: A reason without an old line
- **WHEN** a caller sends `why` and no `replaces`
- **THEN** the call refuses, names `replaces`, and writes nothing

#### Scenario: A field that a correction does not write
- **WHEN** a caller sends `replaces` with `until`, `check_by`, `verdict` or `anchor`
- **THEN** the call refuses, names each of them, and writes nothing

### Requirement: The exact text names any line of the note
`replaces` SHALL find a line by its exact text, whether or not that line is itself a correction or holds a space. A line that says exactly the text SHALL come before one that holds it among other words. A text that fits two lines SHALL be refused, whether or not a later line replaced one of them. A refusal SHALL write nothing, SHALL say what to send instead and SHALL name no input field that the called tool lacks.

#### Scenario: A line is corrected twice
- **WHEN** a line was replaced, and the person corrects it again, and the agent sends the text of the current line
- **THEN** the current line is replaced

#### Scenario: A line without a space
- **WHEN** the old line is one word, or a sentence in a script that writes no spaces
- **THEN** its text finds it

### Requirement: The reply names the replaced line
The reply to a correction SHALL quote the line that stopped being current, shortened when it is long, and say that it stays readable. When the caller named only a part of the line, the reply SHALL quote the line whole.

#### Scenario: The wrong line was named
- **WHEN** an agent replaces a line that the person did not mean
- **THEN** the reply quotes that line

#### Scenario: Only a part of a long line was named
- **GIVEN** a stored line makes two statements
- **WHEN** an agent replaces it by quoting the first statement alone
- **THEN** the reply quotes both

### Requirement: A report on something that memory does not hold leaves older lines alone
The texts on correcting a line SHALL say that `replaces` names only a line that says what the person is talking about. When no stored line does, the agent SHALL save the report in the person's words with no `replaces`, or ask what they mean.

#### Scenario: The suggestion was never stored
- **WHEN** the memory holds an older choice and not a later suggestion, and the person says that the suggestion worked
- **THEN** the older line stands, and no line says that the person tried the older choice

## MODIFIED Requirements

### Requirement: Supersede Targets Resolve Exactly

A text target SHALL be all that one claim says, or a part of exactly one top-level list item, never a part of a rich
unit. A non-unit item SHALL first become a compact unit, with its text unchanged and the category of its nearest `##`
heading. An unresolvable target SHALL refuse without writing, with `SUPERSEDE_TARGET_NOT_FOUND`,
`SUPERSEDE_TARGET_AMBIGUOUS`, `SUPERSEDE_TARGET_NOT_A_CLAIM` or `SUPERSEDE_TARGET_ALREADY_SUPERSEDED`, and name the next
step.

#### Scenario: A facet prose item is superseded by span
- **WHEN** the target is a span inside a facet list item that is not a unit
- **THEN** that item becomes a compact unit under its own heading, with its text unchanged and a new
  anchor
- **AND** the replacement supersedes that anchor
- **AND** no other list item changes

#### Scenario: An ambiguous span refuses
- **WHEN** two claims say the text, or it is a part of two claims and all of neither
- **THEN** the operation refuses with `SUPERSEDE_TARGET_AMBIGUOUS`, names the match count and asks
  for a longer text or a unit id, and the page is unchanged

#### Scenario: One of two lines that fit the text was replaced
- **WHEN** a text fits a line that a later line replaced and another line that stands
- **THEN** the operation refuses with `SUPERSEDE_TARGET_AMBIGUOUS`, and the page is unchanged

#### Scenario: One sentence of a rich unit
- **WHEN** the text is one bullet or one sentence of a rich unit that says more
- **THEN** the operation refuses with `SUPERSEDE_TARGET_NOT_A_CLAIM`, says how to replace the whole and how to change the
  part, and the page is unchanged

#### Scenario: A missing target refuses
- **WHEN** the unit id or span matches nothing on the page
- **THEN** the operation refuses with `SUPERSEDE_TARGET_NOT_FOUND`, says how to read unit ids, and
  the page is unchanged

#### Scenario: A text that is no line of its own
- **WHEN** a caller that reads the whole note names a text that stands only in a paragraph, a heading or a list inside another list item
- **THEN** the operation refuses with `SUPERSEDE_TARGET_NOT_A_CLAIM`, says where such a text stands and how to correct it, and the page is unchanged

#### Scenario: A word that names one line and is another
- **WHEN** the word is the anchor of one line and all that another line says
- **THEN** the operation refuses with `SUPERSEDE_TARGET_AMBIGUOUS`, says how to name each of the two, and the page is unchanged

#### Scenario: An already superseded target points to its successor
- **WHEN** a unit on the page already supersedes the target
- **THEN** the operation refuses with `SUPERSEDE_TARGET_ALREADY_SUPERSEDED` and names that
  successor's id as the unit to supersede instead

### Requirement: One Claim Inside A Note Is Superseded In Place

`observe_memory` SHALL offer a `supersede` operation, exposed as `add_observation` with
`replaces`, which names the target by its unit id, its anchor or its exact text. In one governed write it SHALL append the replacement as a rich unit with
`supersedes` to the target's same-page fragment, plus any links and `as_of`, and record `why` in
revision history. It SHALL NOT change any other unit's text or metadata, and SHALL NOT require
`expected_hash`.

#### Scenario: A compact claim on an entity page is superseded
- **WHEN** `add_observation` with `replaces` names a compact unit on an entity page, with
  replacement text, `as_of`, `why` and a link `owns` to another page
- **THEN** the page gains one rich unit with relations `supersedes` to the target's anchor and
  `owns`, and with `as_of`
- **AND** the target unit's text is unchanged
- **AND** `read_page(part="history")` shows the entry with `why` as its reason and both units among
  the affected units

#### Scenario: The replacement kind follows the target
- **WHEN** the caller passes no `kind` and the target is rich
- **THEN** the replacement uses the target's kind

#### Scenario: A compact correction uses the shipped default
- **WHEN** the caller passes no `kind` for a compact target
- **THEN** the replacement uses the sole shipped kind with the `replacement` trait, even when an
  admitted custom kind has the trait
- **AND** an explicit request for the admitted custom kind still uses it

#### Scenario: An unanchored target gains only an anchor
- **WHEN** the target has no authored anchor
- **THEN** the write adds an anchor to the target and changes none of its other bytes

#### Scenario: A stale fingerprint refuses
- **WHEN** the target is named by a fingerprint that no longer matches
- **THEN** the operation refuses with `STALE_UNIT_REFERENCE` and the page is unchanged

#### Scenario: Recall treats the target as superseded
- **WHEN** a supersede write commits
- **THEN** recall marks the target unit `superseded` and the replacement `active`

### Requirement: A Profile Page Claim Is Corrected After A Preview

On a page that requires a profile preview, `add_observation` with `replaces` and `assess_observation` SHALL
accept `preview`. The review that the preview returns SHALL commit the same call.

#### Scenario: A profile page claim is corrected after a preview
- **WHEN** `add_observation` with `replaces` targets a claim on a profile page without
  `review`
- **THEN** it refuses with `PROFILE_PREVIEW_REQUIRED` and the page is unchanged
- **AND** the same call with `preview` returns a review and writes nothing
- **AND** the same call with that review commits the replacement unit
