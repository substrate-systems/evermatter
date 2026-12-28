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

### Requirement: A report on something that memory does not hold leaves older lines alone
The texts on correcting a line SHALL say that `replaces` names only a line that says what the person is talking about. When no stored line does, the agent SHALL save the report in the person's words with no `replaces`, or ask what they mean.

#### Scenario: The suggestion was never stored
- **WHEN** the memory holds an older choice and not a later suggestion, and the person says that the suggestion worked
- **THEN** the older line stands, and no line says that the person tried the older choice

## MODIFIED Requirements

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
