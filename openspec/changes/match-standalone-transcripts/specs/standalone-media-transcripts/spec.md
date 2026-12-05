## Purpose

Link a recording to a transcript that arrived as its own file, and use that transcript's text when it fits the whole recording.

## ADDED Requirements

### Requirement: Matching wording links a recording and its transcript

The system SHALL compare the speech of a recording with the transcripts that its vault holds as files, whichever arrives first. It SHALL link the two only when two separate parts of the recording fit the same transcript in the same order. For a timed transcript, both parts SHALL also fit at the same time offset. The comparison SHALL read a bounded number of candidates and SHALL NOT delay a request.

#### Scenario: The transcript arrives first

- **WHEN** a recording arrives after its transcript
- **THEN** the recording's page links to the transcript

#### Scenario: The recording arrives first

- **WHEN** a transcript arrives after its recording was transcribed
- **THEN** the recording's page links to the transcript and keeps its own text

#### Scenario: Only an introduction is shared

- **WHEN** a recording shares its opening words with a transcript of another recording
- **THEN** the system adds no link

#### Scenario: The comparison fails

- **WHEN** the recording cannot be sampled or the search fails
- **THEN** the recording is transcribed as if no transcript existed

### Requirement: A timed transcript of the whole recording supplies its text

The system SHALL publish a matching transcript's text as the recording's text when its times fit the recording from start to end without a long gap, no finished text exists, and nothing asks for speaker labels. It SHALL then not transcribe the recording. In every other case the recording SHALL be transcribed. The recording's page SHALL state that its text came from subtitles.

#### Scenario: Subtitles cover the whole recording

- **WHEN** a recording matches timed subtitles that reach both of its ends
- **THEN** the recording's page holds the subtitles' lines with their times
- **AND** no speech recognition runs for the whole recording

#### Scenario: The transcript has no times or leaves a long gap

- **WHEN** a recording matches a transcript without times or one with a long gap between its cues
- **THEN** the recording links to it and is transcribed

#### Scenario: Both files arrive together

- **WHEN** one request files a recording and its subtitles, in either order
- **THEN** the recording uses the subtitles' text

### Requirement: A person's choice about a recording stands

The system SHALL NOT compare a recording when a person asks to transcribe it again. A person SHALL be able to add or remove a link on the recording's page. A link that a person removed SHALL NOT return while the recording keeps its bytes. New bytes SHALL keep only the links that a person added. When a person removes the link whose transcript supplied the recording's text, the system SHALL transcribe the recording without a further request.

#### Scenario: A person replaces supplied text

- **WHEN** a person removes the link to the transcript that supplied a recording's text
- **THEN** the recording gets its own transcription and the link does not return
- **AND** the supplied text stays readable until then

#### Scenario: The transcript is read again after its link was removed

- **WHEN** a person removed one of a recording's two links and that transcript's text is published again
- **THEN** the recording keeps only the other link

#### Scenario: The recording's file is replaced

- **WHEN** a recording that the system linked to a transcript gets new bytes
- **THEN** its page keeps only the links that a person added
- **AND** a page left without links is compared again

### Requirement: A match that nobody confirmed is visible

The recording's page SHALL show each linked transcript, the time at which the system matched it by itself, and whether the recording's text came from it.

#### Scenario: A person looks at a matched recording

- **WHEN** a person or their agent reads a recording that the system matched
- **THEN** the page names the transcript and states that the match was automatic and when it was made

### Requirement: Matching does not widen who can read a transcript

The system SHALL use or link a transcript only when the same disclosure rules apply to it and to the recording. It SHALL NOT change the sensitivity classes of either page. It SHALL NOT name a linked transcript to a reader who may not read it.

#### Scenario: Other rules apply to the transcript

- **WHEN** a recording matches a transcript to which other disclosure rules apply
- **THEN** the recording is transcribed, and its page neither holds the transcript's text nor names it

#### Scenario: The transcript is restricted later

- **WHEN** a linked transcript becomes restricted for a reader of the recording
- **THEN** that reader sees the recording without the link
