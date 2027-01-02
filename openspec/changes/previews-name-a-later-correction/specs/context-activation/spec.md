## ADDED Requirements

### Requirement: A preview names a later correction

A preview of a page is a short text that a reply shows in its place: its catalogue description, the reason of a connection that quotes it, its identity line, or its authored summary in the recent context. A preview SHALL NOT state a claim that the page itself has corrected without saying that a correction exists.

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

#### Scenario: A later paragraph replaces nothing
- **WHEN** a later paragraph states another value and names no observation that it replaces
- **THEN** the preview carries no notice

#### Scenario: Units replace each other in a ring
- **WHEN** two observations of a page each replace the other
- **THEN** the preview carries no notice of them

### Requirement: The notice of a correction

A preview with a correction SHALL keep its own words and add a notice: a fixed lead-in and the text that holds now. The correction of a claim that the preview states SHALL come first, then the newest, and the notice SHALL count those it does not show. A notice whose text the preview already states MAY be left out. A skill's description SHALL carry no notice.

#### Scenario: Two claims were corrected
- **WHEN** a page corrected two claims and the preview states one of them
- **THEN** the notice shows the correction of that one and counts the other

### Requirement: A notice keeps the preview's limit

A preview with a notice SHALL stay within the limit that its field has without one. Where the words and the notice do not both fit, the preview's own words SHALL give way first, down to a third of the room.

#### Scenario: The words and the notice do not both fit
- **WHEN** a first paragraph fills the whole description and the page corrected a claim
- **THEN** the paragraph is cut after a whole word, the notice follows it, and the description keeps its limit

### Requirement: Corrections in the catalogue and the engines

The Python and the native engine SHALL give the same previews. A page whose units cannot be read SHALL keep its preview without a notice, SHALL NOT stop the previews of other pages, and SHALL be logged. A catalogue built before the corrections were noted SHALL keep serving its rows, marked stale, until one background fold has noted them.

#### Scenario: An upgrade
- **WHEN** a catalogue from before the corrections is first read
- **THEN** its rows are served as stale, the native engine leaves recall to Python, and after one background fold the rows carry the notices
