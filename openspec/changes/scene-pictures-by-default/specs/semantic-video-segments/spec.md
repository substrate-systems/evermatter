## ADDED Requirements

### Requirement: Recordings Are Cut By Topic At Home

Semantic segments SHALL be on for a personal server unless `EVERMATTER_SEMANTIC_SEGMENTS`, or the config key `semantic_segments`, turns them off. A Cloud or hosted cell SHALL use them only when the setting is on. The environment SHALL win over the config file, and an empty variable SHALL count as not set. A change of the setting SHALL NOT by itself embed a recording again.

#### Scenario: A person saves a recording at home

- **WHEN** a personal server with no setting processes a newly saved recording with a timed transcript
- **THEN** a search finds the part that speaks about a topic, with the time at which that part starts

#### Scenario: A timed recording that was saved earlier

- **WHEN** a server starts with the new default, and a recording with a timed transcript was embedded before
- **THEN** its stored parts stay as they are until its page is embedded again, and it is then cut by topic

#### Scenario: A recording without times

- **WHEN** a recording was transcribed without times
- **THEN** it is cut by paragraph, also after an edit of its page, until it is transcribed again

#### Scenario: A pass that embeds nothing

- **WHEN** an index run, a background build or a freshness check meets a recording whose stored parts are current
- **THEN** it runs no model for that recording

#### Scenario: A change of a recording's page does not wait

- **WHEN** a call edits, moves or recovers the page of a timed recording, and a background pass runs in the service
- **THEN** the call answers without the topic cut, and the background pass makes it
- **AND** a recovery in a restricted folder makes the cut in the call, because the page stays hidden until its index work is finished

#### Scenario: A vault moves into the store

- **WHEN** the store embeds an unchanged recording for the first time
- **THEN** the recording keeps its stored parts, and no topic cut runs

#### Scenario: The config file cannot be read

- **WHEN** the setting is not in the environment, and the config file cannot be read
- **THEN** the setting is off

## MODIFIED Requirements

### Requirement: Timed Transcript Rendering

With semantic segments on, each ASR segment SHALL become one line, `[m:ss] …`, or `[h:mm:ss] …` from one hour. With diarization, each line SHALL repeat its label, `[m:ss] [Speaker]: …`. The extraction source SHALL render it, so every writer (worker, backfill, upload) inherits it. The engine marker SHALL gain `+timed` before `+diarized`. The merged-turn `speakers` data SHALL be unchanged. With segments off, output SHALL be byte-identical to the flat form.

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

#### Scenario: Gate unset is byte-identical

- **WHEN** extraction runs with `EVERMATTER_SEMANTIC_SEGMENTS` set to `0`
- **THEN** transcript text and engine strings are exactly today's output

### Requirement: Opt-In Re-Timing Backfill

`backfill-media` SHALL support an explicit opt-in re-ASR pass (`--retime`) that upgrades
completed flat-text audio/video sidecars to timed transcripts, keyed idempotent on the
`+timed` engine marker. One re-extraction SHALL serve `--retime` and `--rediarize` together
when both are requested. The pass SHALL warn and disable itself when semantic segments are off.

#### Scenario: Legacy recording upgraded once

- **WHEN** `backfill-media --retime` runs twice over a video whose engine lacks `+timed`
- **THEN** the first run re-transcribes and writes timed lines (engine gains `+timed`) and
  the second run skips it

### Requirement: Canonical Automatic Jobs Request Timed Rendering
The media worker SHALL explicitly request timed rendering for canonical automatic audio/video jobs, independently of the semantic-segmentation feature gate. The low-level extraction API default SHALL remain byte-compatible for callers that do not request timestamps, and semantic boundary fusion SHALL remain controlled by its existing gate.

#### Scenario: Automatic job is timed with gate unset
- **WHEN** the media worker transcribes an automatic audio/video job while semantic segments are off
- **THEN** the transcript is rendered as timed ASR segment lines and the engine includes `+timed`

#### Scenario: Direct low-level caller remains compatible
- **WHEN** a caller invokes the low-level extraction API without requesting timestamps while semantic segments are off
- **THEN** transcript rendering remains byte-identical to the pre-change flat output

#### Scenario: Semantic segmentation gate still controls chunk fusion
- **WHEN** a timed automatic sidecar is indexed while semantic segmentation is disabled
- **THEN** the existing non-semantic chunking policy applies despite the transcript carrying timestamps
