## ADDED Requirements

### Requirement: A large backlog is findable by its openings first

While more pages that were never encoded wait than one turn of the vector drain takes, the drain SHALL encode the openings of those pages before their remaining passages. The full pass SHALL replace an opening. New saves SHALL go before both, and the full passes SHALL keep a bounded share of the encoding time.

#### Scenario: A question in other words, soon after an import

- **WHEN** the openings of an import are encoded and its full pass still runs
- **THEN** a search by meaning finds an imported chat by the subject that it opens with

#### Scenario: Chats are filed or tagged while they wait

- **WHEN** an agent moves or edits the pages of an import before their full pass
- **THEN** the drain gives them openings of their present text at their present place

#### Scenario: A note is saved during the import's encoding

- **WHEN** a person saves a note while openings wait, and no more notes than one turn puts first were saved since the last turn
- **THEN** the drain encodes the note in full before the next openings, also when the pages that wait were saved by the same kind of command

#### Scenario: An import of photos without text

- **WHEN** an import holds files with no extracted text and no caption
- **THEN** the drain writes no opening for their pages

### Requirement: An opening holds the title and the page's own first words

An opening SHALL be one passage of the page's title and the first words of its own text, without the lines that an import's reader put before a mail or a note. The caption of a saved file SHALL count as its own text.

#### Scenario: A mail with many receivers

- **WHEN** the opening of an imported mail is cut
- **THEN** it holds the title, the subject where the title is another, and the first words of the mail's body, and none of its addresses

### Requirement: An opening replaces nothing and describes only its own rows

The drain SHALL write an opening only for a page that has no stamp and no stored passages, or only an opening of earlier bytes. The opening SHALL be recorded apart from the stamps, with the same proof of the page's state as a stamp holds. Any other write of the page's passages SHALL end that record, also by an earlier release. A search SHALL withhold an opening when the page's bytes have changed.

#### Scenario: Many known pages are changed at once

- **WHEN** a bulk edit changes more pages than one turn takes
- **THEN** no opening is written for them, and unchanged passages keep their vectors

#### Scenario: The full pass fails on a page

- **WHEN** the full pass of a page with an encoded opening fails
- **THEN** its opening stays findable, and the page is retried, parked and reported as any page that failed

### Requirement: A page with only its opening encoded still waits

A page whose opening alone is encoded SHALL count as waiting wherever a search tells the number of waiting pages, until its full pass has failed for good. It SHALL take the better of its rank by meaning and the rank that its words give a waiting page. A search by statements SHALL treat it as not encoded. Both search engines SHALL answer alike.

#### Scenario: The search tells what is missing

- **WHEN** a search returns a page of which only the opening is encoded, its full pass still waits, and the first pass over the vault is complete
- **THEN** its answer counts that page among those that are still being indexed, and says that such pages may be missing in whole or in part

#### Scenario: A weak opening

- **WHEN** a page matches the words of a query and its opening is far from the query's meaning
- **THEN** its rank by meaning and by words together is no worse than its words alone would give it
