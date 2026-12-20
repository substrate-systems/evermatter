## MODIFIED Requirements

### Requirement: A timed transcript of the whole recording supplies its text

The system SHALL publish a matching transcript's text as the recording's text when its times fit the recording from start to end without a long gap, no finished text exists, and the request does not set `diarize: true`. Neither the diarization default nor the operator's switch SHALL override it. It SHALL then not transcribe the recording. In every other case the recording SHALL be transcribed. The recording's page SHALL state that its text came from subtitles.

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

#### Scenario: Diarization is on by default or by the operator

- **WHEN** a recording matches timed subtitles that reach both of its ends, and diarization is on by the default or by `EVERMATTER_DIARIZE`
- **THEN** the recording uses the subtitles' text, and no speech recognition or diarization runs

#### Scenario: A request asks for speaker labels

- **WHEN** a recording matches timed subtitles that reach both of its ends, and its request sets `diarize: true`
- **THEN** the recording is transcribed and diarized
