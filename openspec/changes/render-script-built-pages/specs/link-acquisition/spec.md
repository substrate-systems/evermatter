## MODIFIED Requirements

### Requirement: Every fetch ends in one closed outcome

The service SHALL report each fetch as one of `saved`, `saved_text_only`, `saved_rendered`, `saved_link_only`, `already_saved`, `still_working`, `refused`, `failed` or `unclassified`. `saved_text_only` SHALL mean that the Source holds the work's text and not its media. The call SHALL wait at most 10 seconds. A fetch that has not finished SHALL return `still_working` with an acquisition ref. `read_page` on that ref SHALL return the current outcome without waiting. `saved_link_only`, `refused` and `failed` SHALL state the reason and the next step.

#### Scenario: A long fetch is followed with one read
- **WHEN** a podcast episode takes longer than 10 seconds to fetch
- **THEN** the call returns `still_working` with an acquisition ref
- **AND** `read_page` on the ref later returns `saved` with the Source ref

#### Scenario: A page without main text
- **WHEN** a fetched page yields no main text and the server does not file a rendering of it
- **THEN** the service files a link-only Source, keeps no HTML and reports `saved_link_only` with that reason

#### Scenario: A captioned video
- **WHEN** a personal server saves a link to a public video with captions
- **THEN** the call reports `saved_text_only` with the Source ref
- **AND** the summary says that the video file was not kept
