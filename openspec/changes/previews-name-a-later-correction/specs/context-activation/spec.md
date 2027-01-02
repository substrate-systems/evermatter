## ADDED Requirements

### Requirement: A preview names a later correction

A preview of a page is a short text that a reply shows in its place: its catalogue description, the reason of a connection that quotes it, its identity line, or its authored summary in the recent context. A preview SHALL NOT state a claim that the page itself has corrected without saying that a correction exists.

- A correction is a unit of the page whose relation has the registry behaviour `replaces` and that names another unit of the same page, as the page writes it or as the store holds it. The text that holds now is the last successor in such a chain. Units that replace each other in a ring give no correction.
- No date, category, word or position on the page SHALL make a text a correction. A later paragraph or observation that names nothing it replaces adds no notice.

#### Scenario: The first paragraph states a corrected claim
- **WHEN** the first paragraph of a page says that a winch lifts 400 kg, and a later observation that replaces this one says 250 kg
- **THEN** the turn slice, the map and a connection that quotes the page state the 250 kg beside the older words

#### Scenario: The authored summary is older than the correction
- **WHEN** the page's `summary` still states the claim that a later observation of the page replaces
- **THEN** the description is the summary with the notice after it, and its origin is `authored`

#### Scenario: A correction is corrected again
- **WHEN** a third observation replaces the one that replaced the first
- **THEN** the notice states the text of the third

#### Scenario: A later paragraph replaces nothing
- **WHEN** a later paragraph states another value and names no observation that it replaces
- **THEN** the preview carries no notice

### Requirement: The notice of a correction

A preview with a correction SHALL keep its own words and add a notice: a fixed lead-in and the text that holds now.

- The correction of a claim that the preview states comes first, then the newest. The notice SHALL count the corrections that it does not show. A notice whose text the preview already states MAY be left out.
- This holds for an authored summary as for a first paragraph. The origin of the description SHALL stay that of the words before the notice.
- The preview SHALL stay within the limit that its field has without a notice. Where both do not fit, the preview's own words give way first, down to a third of the room.
- The description of a skill SHALL carry no notice.

#### Scenario: The words and the notice do not both fit
- **WHEN** a first paragraph fills the whole description and the page corrected a claim
- **THEN** the paragraph is cut after a whole word, the notice follows it, and the description keeps its limit

### Requirement: Corrections in the catalogue and the engines

The Python and the native engine SHALL give the same previews.

- A page whose units cannot be read SHALL keep its preview without a notice, SHALL NOT stop the previews of other pages, and SHALL be logged.

- A catalogue built before the corrections were noted SHALL keep serving its rows, marked stale, until one background fold has noted them, and the native engine SHALL leave such a catalogue to Python.

#### Scenario: An upgrade
- **WHEN** a catalogue from before the corrections is first read
- **THEN** its rows are served as stale, and after one background fold they carry the notices
