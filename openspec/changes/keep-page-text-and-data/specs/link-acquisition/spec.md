## MODIFIED Requirements

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_text_only`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. `saved_text_only` SHALL mean that the Source holds the work's text and not its media. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text and holds no JSON data block other than JSON-LD
- **THEN** the service files a link-only Source, keeps no HTML and reports `saved_link_only` with that reason

#### Scenario: A captioned video
- **WHEN** a personal server saves a link to a public video with captions
- **THEN** the call reports `saved_text_only` with the Source ref
- **AND** the summary says that the video file was not kept

### Requirement: Each route keeps a defined original

A `page-capture` route SHALL keep the raw HTML as the original and file the extractor's result in its recall mode as the supplied text. A page without main text that holds a JSON data block other than JSON-LD SHALL keep its HTML with the text state the install's engines give. An install without the page-text extractor SHALL still file the HTML original, with `text: none` where no stage can extract it — never `unclassified`. A `direct-http` route SHALL keep the file when its MIME type and magic bytes agree. The general HTML extractor SHALL stay unchanged.

#### Scenario: A PDF address that serves HTML
- **WHEN** a document link answers 200 with an HTML page
- **THEN** the service reports `failed` because the content is not the expected document

#### Scenario: A page on an install without the page-text extractor
- **WHEN** a personal server without trafilatura fetches a page
- **THEN** the service files the HTML original and reports `saved` with `text: none`

#### Scenario: Existing HTML Sources keep their text
- **WHEN** this change is installed on a vault that holds HTML Sources
- **THEN** each existing HTML Source keeps its derived text unchanged

#### Scenario: A page of many short sections
- **WHEN** a saved page has a list of figures, a list of months and a list of questions
- **THEN** the supplied text holds all three

#### Scenario: A page with data and no text
- **WHEN** a fetched page yields no main text and holds a JSON data block other than JSON-LD
- **THEN** the service files the HTML original and reports `saved` with the text state the install's engines give
