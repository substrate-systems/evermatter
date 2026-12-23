# profile-curation Specification

## Purpose

Keep profiles accurate without asking the person to maintain them by hand.

## Requirements

### Requirement: Curation needs are detected structurally

The background upkeep pass SHALL raise one `upkeep_profile_curation` item for a domain profile when either condition holds:

- live units exist on an evidence page, not known to precede the profile page's last update, whose categories belong to the registry roles `preferences` or `constraints`;
- a profile line is superseded, is contradicted by a typed relation, has expired, or is past its `check_by` date.

The evidence pages of a domain profile SHALL be the pages in its domain or a descendant domain, together with the pages that the profile page links to.
The evidence pages of a global profile SHALL be the pages that it links to.
A profile page SHALL NOT be an evidence page of any profile, because its lines are already curated.
A unit without its own date SHALL take its page's date. A unit dated on the profile's update day, on a page not known to precede that update, SHALL count as newer unless both dates carry a time and the unit's time is not later.
Links SHALL be resolved through the product's link resolution and followed one step only.
Detection SHALL resolve roles to categories through the context-role registry. It SHALL use registered domains and typed relations only, SHALL run no model, and SHALL write nothing to the vault.
The product SHALL hold no list of categories, roles or domains in code.

#### Scenario: A new gaming preference raises curation

- **WHEN** a note in the games domain gains a unit of a preference category after the games profile was last updated
- **THEN** the upkeep pass raises one `upkeep_profile_curation` item for the games profile that names the new unit

#### Scenario: A new preference on the linked detail note raises curation

- **WHEN** the games profile links its long detail note, the note is not a member of the games domain, and the note gains a unit of a preference category after the profile was last updated
- **THEN** the upkeep pass raises one `upkeep_profile_curation` item for the games profile that names the new unit

#### Scenario: A preference saved on the profile's day without a time raises curation

- **WHEN** the games profile was updated at 09:00 on a day, and a games note dated only by that day gains a preference unit
- **THEN** the upkeep pass raises one `upkeep_profile_curation` item for the games profile that names the unit

#### Scenario: A narrower profile does not flag its ancestor

- **WHEN** the board-games profile, whose domain is below games, gains a preference line after the games profile was last updated
- **THEN** the upkeep pass raises no `upkeep_profile_curation` item for the games profile

#### Scenario: A vault's own preference category is detected

- **WHEN** a vault maps its own category, such as `interface_preference`, to the `preferences` role, and a games note gains a unit of that category
- **THEN** the upkeep pass raises the curation item

#### Scenario: A contradicted profile line raises curation

- **WHEN** a later page contradicts a games profile line through a typed relation
- **THEN** the upkeep pass raises one item for the games profile that names the line and the contradicting page

### Requirement: Dismissal holds until the evidence changes

Each item's dismissal fingerprint SHALL be computed over its sorted evidence references.
A dismissed item SHALL stay quiet while its evidence is unchanged.
New evidence SHALL raise the item again.

#### Scenario: A dismissed proposal stays quiet

- **WHEN** the owner dismisses the games curation item, and no new games evidence appears
- **THEN** the item is not raised again; a later new games preference unit raises it again

### Requirement: The connected agent proposes and the owner confirms

An activation response MAY surface a due `upkeep_profile_curation` item to the connected agent through the existing upkeep delivery route, within its existing caps.
The item SHALL name the profile, its evidence references and the governed edit route.
The agent SHALL judge the candidate units with its own model, and SHALL propose the exact lines that would result.
A profile edit SHALL commit only with the owner's confirmation of those exact lines. An explicit owner request for that exact edit supplies it.

#### Scenario: A proposal waits for the owner

- **WHEN** the agent proposes adding a line to the games profile
- **THEN** the page is unchanged until the owner confirms that line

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
