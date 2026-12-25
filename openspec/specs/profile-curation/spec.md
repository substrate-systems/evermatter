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

The preview of an observation, edit or file write that puts a new line on an active profile page SHALL list, in `existing_lines`, the live lines that the page keeps in its category, whole as recall serves them and each with its id, count those of other categories, and ask to change one that says the same. When a category gains its first line, it SHALL say so and list the others. It SHALL compute no similarity and refuse nothing. A line that the write rewords or replaces SHALL NOT be listed.

#### Scenario: A new line is shown beside the lines of its category

- **WHEN** an agent previews a new `goal` line for the games profile, which holds one `requirement` line and two `goal` lines
- **THEN** the preview lists the two `goal` lines with their ids, and its `next_action` asks the agent to change one of them if it already says the same

#### Scenario: A first line of its category is shown beside the others

- **WHEN** an agent previews a new `goal` line, and the page has `requirement` lines and no `goal` line
- **THEN** the preview says that it found no line of this category, lists the `requirement` lines, and asks the agent to change one of them if it already says the same

#### Scenario: A line is shown with its exception

- **WHEN** an agent previews a new `requirement` line, and the page holds `- [requirement] No long games on weekdays (except with friends)`
- **THEN** the preview lists that line with the words in brackets

#### Scenario: An edit that gives a category its first line lists the others

- **WHEN** one edit replaces a `requirement` line by a `goal` line, or only changes the category of that line to `goal`, and the page keeps a `constraint` line and has no other `goal` line
- **THEN** the preview says that it found no line of this category, and lists the `constraint` line

#### Scenario: A correction into a new category lists the others

- **WHEN** an agent previews `supersede_observation` that replaces a `requirement` line by a `goal` line, and the page has a `constraint` line and no `goal` line
- **THEN** the preview says that it found no line of this category, and lists the `constraint` line and not the line that is replaced

#### Scenario: Each of several new lines counts by its own category

- **WHEN** one edit adds a `constraint` line and a `goal` line, and the page has a `constraint` and a `requirement` line but no `goal` line
- **THEN** the preview says that it found no line of the category of one new line, and lists the `constraint` and the `requirement` line

#### Scenario: Lines of other categories are only counted beside one of the same

- **WHEN** an agent previews a new `goal` line, and the page has a `goal` line and `requirement` lines
- **THEN** the preview lists the `goal` line and says how many lines of other categories stand there, without listing them, because a longer preview makes agents miss the line that matters

#### Scenario: An edited line is not listed beside itself

- **WHEN** an agent previews new words for one of the two `goal` lines
- **THEN** the preview lists only the other one

#### Scenario: A correction lists the other lines of its category

- **WHEN** an agent previews `supersede_observation` for one of the two `goal` lines
- **THEN** the preview lists the other `goal` line and not the line that is replaced

#### Scenario: A replaced body lists the lines that it keeps

- **WHEN** an agent previews a new body that keeps every line of the games profile and adds one `preference` line
- **THEN** the preview lists the kept `preference` lines, and neither a `goal` line nor the new line

### Requirement: A profile preview says what its list does not show

The preview SHALL say how many live lines of these categories its bound leaves out, and how many it could not check because another page may have replaced them or their text has an error. For a page that is not active it SHALL say that the lines are not listed, unless the write only gives a line new words. A line that the caller may not read SHALL be neither listed nor counted.

#### Scenario: A withheld line leaves no trace

- **WHEN** a caller who may not read one `goal` line previews another `goal` line
- **THEN** the preview neither lists nor counts the withheld line

#### Scenario: A long profile is cut and says so

- **WHEN** a profile holds more lines of the category than the bound
- **THEN** the preview lists whole lines up to the bound and says how many it leaves out

#### Scenario: A line that could not be checked is counted

- **WHEN** a line of the profile has a category that cannot be read
- **THEN** the preview does not list that line and says that one line could not be checked

#### Scenario: A preview right after a save calls no checked line unchecked

- **WHEN** an agent adds one line to a profile and then previews another line, one line of the page is replaced on another page, and the lookup of replaced lines succeeds
- **THEN** the preview lists every other line of the category, leaves the replaced line out, and does not say that lines could not be checked; when the lookup fails, it counts every listed line as not checked

#### Scenario: New words on a draft profile get no message about its state

- **WHEN** an agent previews new words for a line of a profile page whose status is `draft`
- **THEN** the preview does not say that the page is not active

#### Scenario: The lines of a draft profile are not listed

- **WHEN** an agent previews a new line for a profile page whose status is `draft`
- **THEN** the preview says that the page is not active and asks the agent to read it first

### Requirement: A profile preview has stated limits

A caller with limited access SHALL get the `ref` of a listed line and not its id, and SHALL NOT be told how many lines have an error. Without access to the domain registry it SHALL hear nothing about a page that the domain already has. The preview SHALL list no lines beside a move or an embed. It SHALL give no warning about a second profile without topics, or about an edit that turns a page into the second profile of its domain.

#### Scenario: A caller with limited access gets references

- **WHEN** a caller with limited access previews a new `goal` line, and the page has a `goal` line that it may read and one with an error
- **THEN** the preview lists the readable line with its `ref` and without an id, and does not say that a line has an error

#### Scenario: A second profile without topics gets no warning

- **WHEN** an agent previews a new profile page without topics, and an active one without topics exists
- **THEN** the preview does not name the first page

### Requirement: A second profile page for a domain is steered to the first

The preview of a new profile page SHALL name the active profile page that its domain already has, list that page's live lines in the draft's categories, and ask the agent to add or change the line there. It SHALL refuse nothing on this ground, and SHALL NOT name an archived or draft page. It SHALL read a page itself that was saved after the last catalogue update. When it cannot look the page up, it SHALL say so. A page in an excluded folder SHALL change nothing in the preview.

#### Scenario: A second profile page is steered to the first

- **WHEN** an agent previews a new profile page for a domain that has one
- **THEN** the preview names that page with its lines of the same categories, and refuses nothing

#### Scenario: An archived profile is not named

- **WHEN** an agent previews a new profile page for a domain whose only profile page is archived
- **THEN** the preview names no page

#### Scenario: A profile that was saved a moment ago is named

- **WHEN** an agent previews a new profile page for a domain whose first profile page was saved after the last catalogue update
- **THEN** the preview names that first page with its lines of the same categories

#### Scenario: Changed pages that cannot all be read are said

- **WHEN** an agent previews a new profile page while more pages have changed than one preview reads, or the changed pages cannot be named, and it knows no active profile page for that domain
- **THEN** the preview says that it could not check whether the domain already has a profile page

#### Scenario: A lookup that was not possible is said

- **WHEN** an agent previews a new profile page before the catalogue of pages is built
- **THEN** the preview says that it could not check whether the domain already has a profile page
