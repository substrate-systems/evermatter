## ADDED Requirements

### Requirement: A preview names a later correction

A preview of a page is a short text that a reply shows in its place: its catalogue description, the reason of a connection that quotes it, its identity line, or its authored summary in the recent context. A preview that states a claim that the page itself has corrected SHALL say so beside its words.

#### Scenario: The first paragraph states a corrected claim
- **WHEN** the first paragraph of a page says that a winch lifts 400 kg, and a later observation that replaces this one says 250 kg
- **THEN** the turn slice, the map and a connection that quotes the page state the 250 kg beside the older words

#### Scenario: The authored summary is older than the correction
- **WHEN** the page's `summary` still states the claim that a later observation of the page replaces
- **THEN** the description is the summary with the notice after it, and its origin is `authored`

### Requirement: Only a recorded replacement is a correction

A correction SHALL be a unit of the page whose relation has the registry behaviour `replaces` and that names another unit of the same page, as the page writes it or as the store holds it. The text that holds now SHALL be the last successor in such a chain. No date, category, word or position on the page SHALL make a text a correction.

#### Scenario: A correction is corrected again
- **WHEN** a third observation replaces the one that replaced the first
- **THEN** the notice states the text of the third

#### Scenario: The correction is a relation in the store alone
- **WHEN** a claim of a page is recorded as the replacement of another by a relation that the store holds, and the page's text stays as it was
- **THEN** the next fold of the catalogue adds the notice, and a fold after that relation was retired takes it away

#### Scenario: A later paragraph replaces nothing
- **WHEN** a later paragraph states another value and names no observation that it replaces
- **THEN** the preview carries no notice

#### Scenario: Units replace each other in a ring
- **WHEN** two observations of a page each replace the other
- **THEN** the preview carries no notice of them

### Requirement: The notice of a correction

A preview whose words state a replaced text SHALL keep them and add a notice: a fixed lead-in and the text that holds now, the newest correction first, with a count of the corrections that it leaves out. Words state a text when the summary, paragraph or line that they are cut from holds it whole, apart from letter case, spaces, links and a full stop at its end, and not as a part of a longer word or number, and when it starts inside the words that the preview shows.

#### Scenario: Two claims were corrected
- **WHEN** a page corrected two claims and its description states one of them
- **THEN** the notice shows the correction of that one and counts the other

#### Scenario: A later sentence was corrected
- **WHEN** the words that a preview shows still hold, and a sentence behind its cut was corrected
- **THEN** a preview of the whole page ends with the number of corrected lines, a connection's reason is what it was before the correction, and neither quotes it

#### Scenario: A hidden claim was corrected after the one in view
- **WHEN** the claim that a preview shows was corrected, and later also a claim behind its cut
- **THEN** the notice quotes the correction of the claim in view

#### Scenario: A longer number is not the corrected one
- **WHEN** a page corrected "Room 1" and its first paragraph says "room 12"
- **THEN** no preview calls that paragraph corrected

### Requirement: Words that state no replaced text

A preview that stands for the whole page and states none of its replaced texts SHALL add only the number of the corrected lines of the page, with no value and nothing about which is later. A claim in other words SHALL count as not stated, so such a preview keeps the older value beside the number. A skill's description SHALL carry neither a notice nor a count.

#### Scenario: The summary was written again after the correction
- **WHEN** a page corrected 400 kg to 250 kg and its summary was later changed to say 300 kg
- **THEN** the description is the summary and "(1 corrected line on this page)", and it states neither of the other two values

#### Scenario: The summary states the corrected claim in other words
- **WHEN** a page corrected "The winch lifts 400 kg." and its summary says "a 400 kg winch"
- **THEN** the description is the summary and "(1 corrected line on this page)"

### Requirement: The number of corrected lines

The number of corrected lines SHALL count each replaced text of the page once, also where one correction replaced several. It SHALL leave out a correction whose current text the preview states.

#### Scenario: One correction replaced two lines
- **WHEN** one observation replaces two others of its page, and the summary states none of them
- **THEN** the description is the summary and "(2 corrected lines on this page)"

### Requirement: A reason answers for its line

A connection's reason SHALL be judged on the line or the first paragraph that it quotes. Where the words that it shows without a notice state no replaced text, the reason SHALL be what it is without the correction.

#### Scenario: A connection quotes another line
- **WHEN** the line that links two pages states no corrected text, and another line of its page was corrected
- **THEN** the reason of the connection is the same as before that correction

### Requirement: A text that cannot be quoted

Where the text that holds now has a link, or has an end date, a preview SHALL count the correction and SHALL NOT quote it. What the catalogue keeps of a correction SHALL name no link's target.

#### Scenario: The text that holds now is a link
- **WHEN** a page says who runs a winch by a link, and a later observation that replaces this one names another page by a link
- **THEN** the preview adds "(1 corrected line on this page)", and neither a broken sentence nor the other page's name

### Requirement: A notice keeps the preview's limit

A preview with a notice SHALL stay within the limit that its field has without one. Where the words and the notice do not both fit, the preview SHALL show the longest start of its words that has room for its own notice. Words of a third of the limit SHALL always stay, and only a quoted text that does not fit beside them SHALL be cut. The notice SHALL have no smaller limit of its own.

#### Scenario: The words and the notice do not both fit
- **WHEN** a first paragraph fills the whole description and the page corrected a claim
- **THEN** the paragraph is cut after a whole word, the notice follows it, and the description keeps its limit

#### Scenario: The corrected claim is longer than the preview
- **WHEN** the first paragraph of a page is a corrected claim of more than 240 characters
- **THEN** the map, the turn slice, the identity line and the reason of a connection that quotes it all give the text that holds now

#### Scenario: The correction is long
- **WHEN** a short description states a replaced text, and the text that holds now has 110 characters
- **THEN** the description gives that text whole

#### Scenario: The cut falls inside the corrected claim
- **WHEN** a summary is longer than the description, and a corrected claim starts in the words that stay beside its notice
- **THEN** the description shows the start of the claim and gives the text that holds now

#### Scenario: The claim has no room for its correction
- **WHEN** a corrected claim starts in the last words of a full description, and its correction does not fit beside it
- **THEN** the words end before the claim, and the number of corrected lines follows them

### Requirement: Corrections in the catalogue and the engines

The Python and the native engine SHALL give the same previews. A page whose units cannot be read SHALL keep its preview without a notice, SHALL NOT stop the previews of other pages, and SHALL be logged. A catalogue built before the corrections were noted SHALL keep serving its rows, marked stale, until one fold has noted them, and SHALL be folded also when no page moved. Replacements that a fold could not read SHALL be read by a later one.

#### Scenario: An upgrade
- **WHEN** a server first reads a catalogue from before the corrections, and no page changed since it was folded
- **THEN** its rows are served as stale, the native engine leaves recall to Python, one background fold is scheduled, and after it the rows carry the notices

#### Scenario: Back to an older release and forward again
- **WHEN** an older release folded the catalogue after this one
- **THEN** this release marks it stale and folds it once more
