## ADDED Requirements

### Requirement: A recording can qualify by the dense reading in recall

Recall SHALL rank the pages outside the context catalogue by a ready dense reading's scores, within its depth. It SHALL use the turn's reading, or the focus's when the turn is empty. An audio or video page that passes the caller's admission legs, except catalogue eligibility, SHALL qualify when its best row clears the reading's chance band. That row's segment SHALL hold a timed line. The band SHALL be computed over the admitted catalogue rows plus those recordings' rows.

#### Scenario: A recording that the turn paraphrases

- **WHEN** the caller may read a timed recording, and the turn paraphrases one of its segments
- **THEN** that segment's row clears the band, and the recording qualifies

#### Scenario: A recording that the caller may not read

- **WHEN** a recording's segment would clear the band, and the caller's view hides the recording
- **THEN** the recording does not qualify, and its rows do not enter the band

#### Scenario: A caller without a dense reading

- **WHEN** a restricted caller calls `recall_context`
- **THEN** no recording qualifies, and the outcome is `dense_unavailable`

### Requirement: A cited recording's passage rides the note that cites it

Recall SHALL serve a qualifying recording's passage only on a catalogue-eligible compiled note that lists it in `sources` by path. It SHALL take the first such recording by score. If a citing note is a lead, the passage SHALL ride the highest-ranked one. Otherwise the best-scoring citing note SHALL join the leads with it, in the last place of a full list. A call SHALL serve at most one passage, and a recording SHALL never be a lead.

#### Scenario: The citing note is a lead

- **WHEN** a recording qualifies, and a lead lists it in `sources`
- **THEN** that lead carries `recording_passage`, and the outcome is `attached`

#### Scenario: The citing note fused past the lead limit

- **WHEN** a recording qualifies, the lead list is full, and its citing note is not a lead
- **THEN** the citing note takes the last place and carries `recording_passage`
- **AND** the outcome is `brought_in`, `cited_recording.displaced` names the lead that it displaced, and the block reports `lane_truncated`

#### Scenario: No note cites the recording

- **WHEN** a recording qualifies, and no catalogue-eligible compiled note lists it by path
- **THEN** no lead carries a passage, and the outcome is `not_cited`

### Requirement: The recall passage keeps whole timed lines within the reply's room

The passage SHALL start at the matched line of the best row's whole-line window. It SHALL keep whole timed lines, each with its time and its speaker label when present. It SHALL leave out withheld spans. Its text SHALL count against the task-context allowance. The carrying lead and the matched line SHALL be seated after the selected methods, and later lines only in the room left before other links.

#### Scenario: The passage opens on the matched line

- **WHEN** a lead carries `recording_passage`
- **THEN** its text starts with the matched line's time, `at` equals that time, and `read_memory` at its `offset` starts with that line

#### Scenario: The matched line does not fit

- **WHEN** a passage qualifies, and the reply's room cannot hold its matched line
- **THEN** the lead is served without `recording_passage`, the outcome is `left_out`, and the block reports `budget`

### Requirement: The final guard rechecks the cited recording with its lead

A lead that carries a passage SHALL pass the final guard only when its recording also passes the same recheck. A failed recheck SHALL withhold the whole block, as a failed lead does. When the deadline cuts the rechecked prefix, a lead and its passage SHALL stay together. The reply's reach SHALL include the recording.

#### Scenario: The recording changes before the guard

- **WHEN** a recording's raw text changes between projection and the final guard
- **THEN** the task-context block is withheld, and it reports `lane_failed`

### Requirement: Recall reports the cited recording step

The task-context block SHALL carry `cited_recording.outcome`, which the compact reply SHALL place in its diagnostics part. The outcome SHALL be one of `attached`, `brought_in`, `left_out`, `none_qualified`, `not_cited`, `read_failed`, `dense_unavailable` and `skipped_deadline`. The step SHALL add no `limits` sentence: it SHALL report `budget`, `lane_truncated` or `lane_failed` when they apply.

#### Scenario: A read fails

- **WHEN** the graph cannot say which notes cite a qualifying recording
- **THEN** the outcome is `read_failed`, the block reports `lane_failed`, and the leads stay as discovery found them

#### Scenario: The deadline passes first

- **WHEN** the request deadline passes before the step's first read
- **THEN** the outcome is `skipped_deadline`, and `request_budget.skipped` names the step
