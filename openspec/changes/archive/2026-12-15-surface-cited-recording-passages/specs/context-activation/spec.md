## ADDED Requirements

### Requirement: A lead's own recording can qualify in recall

Recall SHALL first score the pages that compiled leads outside the turn slice list by path in a source field, whatever their rank. A listed audio or video page that the caller's admission legs pass SHALL qualify when its best row beats chance for the rows of the lead's own recordings. The first such lead SHALL carry its best qualifying recording's passage, and the outcome SHALL be `attached`. The next requirement's test SHALL apply only when no lead's recording qualifies.

#### Scenario: Many pages outrank the recording's line

- **GIVEN** a compiled lead lists a timed recording whose transcript is in another language than the turn
- **WHEN** more admitted pages than the lead limit score above the recording's best row
- **AND** that row beats chance for the rows of the lead's own recordings
- **THEN** the lead carries `recording_passage`, and the outcome is `attached`

#### Scenario: The lead's recording matches only by chance

- **WHEN** a compiled lead lists a timed recording, and no row of it beats chance for the turn
- **THEN** the lead carries no passage from it

#### Scenario: The turn slice serves the lead

- **WHEN** the turn slice serves a compiled page that lists a recording
- **THEN** that page carries no passage

### Requirement: A recording can qualify by the dense reading in recall

When no lead's own recording qualifies, recall SHALL test the rows of pages outside the context catalogue against the dense reading's own chance threshold. An audio or video page that passes the caller's admission legs, except catalogue eligibility, SHALL qualify when its best row clears that threshold. That row SHALL also rank within the lead limit among the admitted catalogue pages and admitted recordings.

#### Scenario: A recording within the lead limit

- **WHEN** a readable recording's best row clears the threshold, and fewer admitted pages and recordings than the lead limit score higher
- **THEN** the recording qualifies

#### Scenario: A recording past the lead limit

- **WHEN** as many admitted catalogue pages as the lead limit score above a recording's best row
- **THEN** the recording does not qualify

#### Scenario: A recording behind the read cap

- **WHEN** more admitted outside pages than the lexical lane's candidate depth clear the threshold above a recording's best row
- **THEN** the step reads no further, and the recording does not qualify

#### Scenario: A recording that the caller may not read

- **WHEN** a recording's best row clears the threshold, and the caller's view hides the recording
- **THEN** the recording does not qualify, and it takes no rank

#### Scenario: A reading without a threshold

- **WHEN** the dense reading produced no scores, or too few admitted rows to calibrate its threshold
- **THEN** no recording qualifies, and the outcome is `dense_unavailable`

### Requirement: A cited recording's passage rides the page that cites it

Recall SHALL serve a qualifying recording's passage only on a catalogue-eligible compiled page that lists it by path in a source field, as search reads one. It SHALL take the best-scoring such recording. A citing lead SHALL carry the passage, or the selected method that serves that lead in its place. Otherwise the best-scoring citing page SHALL join the leads with it, in the last place of a full list. A call SHALL serve at most one passage, and a recording SHALL never be a lead.

#### Scenario: The citing page is a lead

- **WHEN** a recording qualifies, and a lead lists it in a source field
- **THEN** that lead carries `recording_passage`, and the outcome is `attached`

#### Scenario: The citing page fused past the lead limit

- **WHEN** a recording qualifies, the lead list is full, and no citing page is a lead
- **THEN** the best-scoring citing page takes the last place and carries `recording_passage`
- **AND** the outcome is `brought_in`, `cited_recording.displaced` names the displaced lead, and the block reports `lane_truncated`

#### Scenario: A brought-in page loses its passage

- **WHEN** a citing page joined the leads, and the room or the projection's deadline then leaves its passage out
- **THEN** the page keeps its place, the outcome is `left_out`, and `cited_recording.displaced` still names the displaced lead

#### Scenario: No page cites the recording

- **WHEN** a recording qualifies, and no catalogue-eligible compiled page lists it by path
- **THEN** no item carries a passage, and the outcome is `not_cited`

#### Scenario: Only the turn slice serves the citing page

- **WHEN** a recording qualifies, and the turn slice serves its only citing page
- **THEN** no item carries a passage, and the outcome is `left_out`

### Requirement: The recall passage keeps whole timed lines within the reply's room

Recall SHALL cut the passage once from the projected recording, from the matched timed line on. It SHALL keep whole timed lines with their times and speaker labels, and leave out withheld spans. The passage SHALL count against the task-context allowance. Its matched line SHALL be seated after the selected methods and their contracts, cut to the size of its carrying item when longer and marked incomplete. Later lines SHALL take only room that the leads leave.

#### Scenario: The passage opens on the matched line

- **WHEN** an item carries `recording_passage`
- **THEN** its text starts with the matched line's time, `at` equals that time, and `read_memory` at its `offset` starts with that line

#### Scenario: The passage takes room from leads

- **WHEN** the room cannot hold every lead once the matched line is seated
- **THEN** `cited_recording.evicted` names each lead that the room did not hold, and the block reports `budget`

#### Scenario: The matched line does not fit

- **WHEN** the room cannot hold even the cut matched line
- **THEN** no item carries `recording_passage`, the outcome is `left_out`, and the block reports `budget`

### Requirement: A recall passage names its transcript

`recording_passage` SHALL carry the recording's `extracted_by`, `speaker_verification` and `asr_language` front-matter values when the page has them, unchanged. It SHALL also say that its lines come from the cited recording's machine transcript.

#### Scenario: A transcript with a recorded engine

- **WHEN** a recording's front matter names `extracted_by` and `asr_language`
- **THEN** `recording_passage` carries both values as the page holds them

### Requirement: The final guard rechecks the cited recording with its carrier

An item that carries a passage SHALL pass the final guard only when its recording also passes the same recheck. A failed recheck SHALL withhold the whole block, as a failed lead does. Under the deadline, the guard SHALL keep the item and its passage only when both rechecks passed, and drop both otherwise. The served context SHALL record the recording, so that a later read of it counts as a read of served context.

#### Scenario: The recording changes before the guard

- **WHEN** a recording's raw text changes between projection and the final guard
- **THEN** the task-context block is withheld, and it reports `lane_failed`

### Requirement: Recall reports the cited recording step

The task-context block SHALL carry `cited_recording.outcome`, which the compact reply SHALL place in its diagnostics part. The outcome SHALL be one of `attached`, `brought_in`, `left_out`, `none_qualified`, `not_cited`, `read_failed`, `dense_unavailable` and `skipped_deadline`. The step SHALL add no `limits` sentence: it SHALL report `budget`, `lane_truncated` or `lane_failed` when they apply.

#### Scenario: A read fails

- **WHEN** the graph cannot say which pages cite a qualifying recording
- **THEN** the outcome is `read_failed`, the block reports `lane_failed`, and the leads stay as discovery found them

#### Scenario: The deadline passes first

- **WHEN** the request deadline stops the step before it chooses a recording, or stopped the dense reading
- **THEN** the outcome is `skipped_deadline`, and `request_budget.skipped` names the step

### Requirement: Recall serves a cited recording only to full source access

Recall SHALL run the cited recording step only for a caller with full source access. Another caller's task-context block SHALL carry no `cited_recording` field and no passage.

#### Scenario: A caller without full source access

- **WHEN** a caller without full source access recalls a turn that a cited recording would answer
- **THEN** no item carries `recording_passage`, and the block carries no `cited_recording` field
