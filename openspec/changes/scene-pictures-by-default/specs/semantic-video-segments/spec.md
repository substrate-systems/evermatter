## ADDED Requirements

### Requirement: Recordings Are Cut By Topic At Home

Semantic segments SHALL be on for a personal server unless `EVERMATTER_SEMANTIC_SEGMENTS`, or the config key `semantic_segments`, turns them off. A Cloud cell SHALL use them only when the setting is on. The environment SHALL win over the config file, and an empty variable SHALL count as not set. A change of the setting SHALL NOT by itself embed a recording again.

#### Scenario: A person saves a recording at home

- **WHEN** a personal server with no setting processes a newly saved recording with a timed transcript
- **THEN** a search finds the part that speaks about a topic, with the time at which that part starts

#### Scenario: A recording that was saved earlier

- **WHEN** a server starts with the new default, and a recording was transcribed without times before
- **THEN** its stored parts stay as they are, also after an edit of its page
- **AND** `evermatter backfill-media --retime` transcribes it again and cuts it by topic

## MODIFIED Requirements

### Requirement: Timed Transcript Rendering

The system SHALL, when semantic segments are enabled (`EVERMATTER_SEMANTIC_SEGMENTS`), render
audio/video extracted text as one line per ASR segment prefixed with a human-readable
timestamp — `[m:ss] …` (or `[h:mm:ss] …` at an hour and beyond), and
`[m:ss] [Speaker]: …` when diarization is active, repeating the speaker label per segment.
Rendering SHALL happen at the extraction source so every writer (worker, backfill, upload)
inherits it. The extraction engine marker SHALL gain `+timed`, ordered before `+diarized`.
The structured merged-turn `speakers` data and frontmatter SHALL be unchanged. With segments
off, extraction output SHALL be byte-identical to today for both plain and diarized paths.

#### Scenario: Plain transcript gains per-segment timestamps

- **WHEN** an audio/video file is transcribed with semantic segments on and
  diarization off
- **THEN** the extracted text is one `[m:ss] <segment text>` line per ASR segment and the
  engine carries `+timed`

#### Scenario: Diarized transcript keeps per-segment granularity

- **WHEN** the same file is transcribed with diarization active under the gate
- **THEN** each line is `[m:ss] [<speaker>]: <segment text>` with the label repeated per
  segment, the engine ends `+timed+diarized`, and the structured merged-turn `speakers` list
  is identical to the ungated shape

#### Scenario: Segments off is byte-identical

- **WHEN** extraction runs with `EVERMATTER_SEMANTIC_SEGMENTS` set to `0`
- **THEN** transcript text and engine strings are exactly today's output
