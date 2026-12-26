## ADDED Requirements

### Requirement: A Source correction keeps what the Source belongs to

A correction of a Source SHALL take `belongs_to` from the call when the call sets it, and from the predecessor when the call omits it. An empty list SHALL clear it. When the call names pages and links none of them, the predecessor's links SHALL stay. This SHALL hold for a correction with a new file, with new text and with details only. The inbound read of a named page SHALL list the last successor and no replaced Source.

#### Scenario: A correction omits the pages

- **WHEN** a Source belongs to two pages, and a new title, then new text and then a new file correct it without `belongs_to`
- **THEN** each successor holds both links
- **AND** the inbound links of the two pages list the last successor and no replaced Source

#### Scenario: A correction changes the pages

- **WHEN** one correction gives another page in `belongs_to`, and a later one gives an empty list
- **THEN** the first successor links only the other page, and the second links none

#### Scenario: A correction names an unknown page

- **WHEN** a correction gives one known page and one value that names no page
- **THEN** the successor links the known page only
- **AND** the reply holds the sentence for the other value in `not_linked`

#### Scenario: A correction names only an unknown page

- **WHEN** a Source belongs to one page, and a correction gives one value that names no page
- **THEN** the successor keeps the link of its predecessor
- **AND** the reply holds the sentence for the value in `not_linked`

#### Scenario: A correction arrives as an upload

- **WHEN** a Source belongs to two pages, and a new file corrects it through `upload` without `belongs_to`
- **THEN** the successor holds both links after the file arrives

#### Scenario: A carried link that the caller may not see

- **WHEN** a restricted caller corrects a Source that belongs to a hidden page, and omits `belongs_to`
- **THEN** the successor keeps the link, and the reply does not mention it
