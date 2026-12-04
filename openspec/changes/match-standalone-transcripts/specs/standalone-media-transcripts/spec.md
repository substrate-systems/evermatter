## Purpose

Link a recording to a transcript that arrived as its own file, and use that transcript's text when it fits the whole recording.

## ADDED Requirements

### Requirement: Matching wording links a recording and its transcript

The system SHALL compare the speech of a recording with the transcripts in its vault, whichever arrives first. It SHALL link the two only when two separate parts of the recording fit the same transcript in the same order. For a timed transcript, both parts SHALL also fit at the same time offset. The comparison SHALL read a bounded number of candidates and SHALL NOT delay a request.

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

The system SHALL publish a linked transcript's text as the recording's text when its times fit the recording from start to end and no finished text exists. It SHALL then not transcribe the recording. In every other case the recording SHALL be transcribed. The recording's page SHALL state that its text came from subtitles.

#### Scenario: Subtitles cover the whole recording

- **WHEN** a recording matches timed subtitles that reach both of its ends
- **THEN** the recording's page holds the subtitles' lines with their times
- **AND** no speech recognition runs for the whole recording

#### Scenario: The transcript has no times or covers a part

- **WHEN** a recording matches a transcript without times or an excerpt
- **THEN** the recording links to it and is transcribed

### Requirement: A person's choice about a recording stands

The system SHALL NOT compare a recording when a person explicitly asks to transcribe it again. A person SHALL be able to remove or add a link by editing the recording's page.

#### Scenario: A person replaces supplied text

- **WHEN** a person removes a recording's link and asks to transcribe it again
- **THEN** the recording gets its own transcription and no link returns

### Requirement: Matching does not widen who can read a transcript

The system SHALL use or link a transcript only when every reader of the recording may also read the transcript. It SHALL NOT change the sensitivity classes of either page.

#### Scenario: The transcript is more restricted

- **WHEN** a recording matches a transcript that some of the recording's readers may not read
- **THEN** the recording is transcribed, and its page neither holds the transcript's text nor names it
