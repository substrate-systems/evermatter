## MODIFIED Requirements

### Requirement: The publisher's caption track becomes the transcript

When the resolver reports the publisher's caption track (`subtitles`), the command SHALL convert it to timed lines. The format SHALL be the one that the media worker writes for speech output. It SHALL NOT use automatic captions. It SHALL supply the lines as a transcription of at most 2,000,000 characters and SHALL NOT truncate them. A Source with no supplied transcript SHALL keep `extracted_by: pending`.

#### Scenario: The publisher supplied captions
- **WHEN** the resolver reports a caption track within the limit
- **THEN** the Source holds the timed lines as its transcript with `extracted_by: client-transcription`

#### Scenario: The captions of a long video
- **WHEN** the converted caption text is longer than one page holds and within the limit
- **THEN** the Source page and its part pages hold every line, and a search finds the last one

#### Scenario: Captions are over the limit
- **WHEN** the converted caption text exceeds 2,000,000 characters
- **THEN** the command supplies no transcript, the Source stays `pending`, and the media worker transcribes it
- **AND** the command's diagnostics name the limit and say that the service transcribes the recording

#### Scenario: The service does not take the captions
- **WHEN** the service refuses the text of the captions, as an earlier release does above 100,000 characters, or the text is larger than one request may be
- **THEN** the command saves the file without the captions, and the Source stays `pending`
- **AND** the command says in one sentence that the service did not take the captions and transcribes the recording itself

#### Scenario: Only automatic captions exist
- **WHEN** the resolver reports only automatic captions
- **THEN** the command supplies no transcript and the outcome says that transcription is still running

### Requirement: A file Source takes a supplied transcript

`save_source` SHALL accept supplied transcriptions for file Sources and validate them as Evidence does. It SHALL store an accepted transcription with `extracted_by: client-transcription`. Each save SHALL keep a transcription whole: text that is longer than one page SHALL continue on part pages.

#### Scenario: A supplied transcript is stored
- **WHEN** `save_source` receives a file and a valid transcription for it
- **THEN** the Source holds the text with `extracted_by: client-transcription`

#### Scenario: A supplied transcript is longer than one page
- **WHEN** a save receives a file and a transcription that is longer than one page holds
- **THEN** the file's page and its part pages hold the text character for character
- **AND** a search for its last line finds the file's page

## ADDED Requirements

### Requirement: A supplied transcript has one limit

A transcription above 2,000,000 characters SHALL be refused before anything is stored, and the refusal SHALL name the limit and how to keep the text. The tool surface SHALL state no other limit for the text. A call that is larger than one request may be SHALL get an answer that says that nothing was saved, names the size, and says how to send the text.

#### Scenario: A transcription is above the limit
- **WHEN** a save receives a transcription above 2,000,000 characters
- **THEN** it stores nothing, names the limit, and says to save the file without it and the text as a file of its own

#### Scenario: A call is larger than one request may be
- **WHEN** an app sends a transcription within the limit in characters whose call is larger than one request
- **THEN** the answer says that nothing ran and nothing was saved, names the size of one request, and says to send the text as a file
