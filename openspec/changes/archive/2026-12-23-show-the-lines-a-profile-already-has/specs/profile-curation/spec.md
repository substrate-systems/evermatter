## MODIFIED Requirements

### Requirement: Profile writes need a reviewed preview

A governed write that creates a profile page or changes the content of one SHALL commit only with the proof returned by a preview of the same resulting content.
A preview of a profile page SHALL return that proof beside the resulting lines as one opaque `review_token`. For an in-place change it carries the preview's transition token; for a creation it carries the draft's id, hash and token. The typed tools `create_note`, `edit_note` and `add_observation` SHALL take it unchanged in an optional `review` string, and SHALL refuse a value that is not such a token.
The preview SHALL also return a `next_action`: commit with the proof only after the owner confirms the resulting lines, or when the owner's latest message asked for that change.
A page supersession whose predecessor or successor is a profile SHALL be refused at its first call, preview included, with the code `PROFILE_SUPERSESSION_REFUSED`. The refusal SHALL name `edit_note` for a change in place and `create_note` for a new profile.
A commit with no proof, or with a proof that does not match the content it would write, SHALL be refused and change nothing. The refusal for missing proof SHALL carry the code `PROFILE_PREVIEW_REQUIRED` and name the preview as the remedy.
A removal of a profile line SHALL preview and commit in the same way, through `remove_observation` with `preview=true` and then with `review`.
Writes to other page types SHALL be unaffected.
Editing a profile file directly in the vault SHALL need no preview. The next activation serves the edited lines.

#### Scenario: An unreviewed profile edit is refused

- **WHEN** an agent commits a change to the games profile without first previewing it
- **THEN** the write is refused, the page is unchanged, and the refusal tells the agent to preview the change first

#### Scenario: A reviewed profile edit commits

- **WHEN** an agent previews a change to the games profile, shows the resulting lines, and commits with the returned proof after the owner confirms
- **THEN** the page holds exactly the previewed lines

#### Scenario: A profile preview says when its proof may be used

- **WHEN** an agent previews a change to the games profile
- **THEN** the preview returns its proof together with a `next_action` to commit only on the owner's confirmation of those lines or the owner's request for that change

#### Scenario: Superseding a profile page is refused

- **WHEN** an agent asks to supersede the games profile with a new page, or to supersede an ordinary note with a profile
- **THEN** the call is refused before any preview, nothing changes, and the refusal names `edit_note` and `create_note`

#### Scenario: A stale review is refused

- **WHEN** an agent previews one change to the games profile and commits different content with that preview's proof
- **THEN** the write is refused and the page is unchanged

#### Scenario: A profile line is removed from its preview

- **WHEN** an agent previews `remove_observation` on a line of the games profile and commits it with the returned proof after the owner confirms
- **THEN** the preview changes nothing, and the commit removes that line only

## ADDED Requirements

### Requirement: A profile preview names the lines that already stand

The preview of a write that adds a line to a profile page SHALL list, in `existing_lines`, the live lines that the page keeps in a category of that line, each with the id that `edit_note` takes. Its `next_action` SHALL ask to change a listed line that already says the same. It SHALL compute no similarity and refuse nothing. A line that the write rewords SHALL NOT be listed, and a line that the caller may not read SHALL NOT be counted. The preview SHALL say how many lines its bound leaves out.

#### Scenario: A new line is shown beside the lines of its category

- **WHEN** an agent previews a new `goal` line for the games profile, which holds two `goal` lines and one `preference` line
- **THEN** the preview lists the two `goal` lines with their ids, and its `next_action` asks the agent to change one of them if it already says the same

#### Scenario: An edited line is not listed beside itself

- **WHEN** an agent previews new words for one of the two `goal` lines
- **THEN** the preview lists only the other one

#### Scenario: A replaced body counts only its new lines

- **WHEN** an agent previews a new body that keeps every line of the games profile and adds one `preference` line
- **THEN** the preview lists the kept `preference` lines and no `goal` line

#### Scenario: A withheld line leaves no trace

- **WHEN** a caller who may not read one `goal` line previews another `goal` line
- **THEN** the preview neither lists nor counts the withheld line

#### Scenario: A long profile is cut and says so

- **WHEN** a profile holds more lines of the category than the bound
- **THEN** the preview lists whole lines in page order up to the bound and says how many it leaves out

### Requirement: A second profile page for a domain is steered to the first

The preview of a new profile page SHALL name the profile page that its domain already has, list that page's lines in the draft's categories, and ask the agent to add or change the line there. It SHALL refuse nothing on this ground.

#### Scenario: A second profile page is steered to the first

- **WHEN** an agent previews a new profile page for a domain that has one
- **THEN** the preview names that page with its lines of the same categories, and refuses nothing
