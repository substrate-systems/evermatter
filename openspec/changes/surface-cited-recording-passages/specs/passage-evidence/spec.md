## ADDED Requirements

### Requirement: A timed recording passage keeps whole lines

This rule covers a passage from the timed text of an audio or video page. Search SHALL start the passage at the start of a timed line and end it at a line end. The passage SHALL hold the matched line, and each line SHALL keep its time and speaker. A matched line longer than the passage bound SHALL keep the usual cut. This rule narrows the context window of "A hit on a long Source is one hit with its matched passage".

#### Scenario: A segment in the middle of a recording

- **WHEN** a search matches a segment in the middle of a timed recording page
- **THEN** the hit's passage starts with the time and speaker of a timed line
- **AND** `read_memory` at `passage.offset` returns a window that starts with that line

#### Scenario: Text without times keeps its passage

- **WHEN** a search matches an audio page whose text holds no timed lines, or a page outside the audio and video types
- **THEN** its passage is cut as before

### Requirement: A timed recording passage shows the time of its match

On a hit with a timed recording passage, `transcript_match_at` SHALL be the time of a line inside the passage. For a vector match, that line SHALL be the first line of the matched segment. Otherwise it SHALL be the line that holds the query's match.

#### Scenario: The time is on a line of the passage

- **WHEN** a search returns a timed recording passage
- **THEN** `transcript_match_at` equals the time on a line of that passage

### Requirement: A note's cited recording appears beside it

Wherever search may lift a verified transcript, it SHALL also check the first three hits whose type ranks as compiled. "Ordinary search returns a verified transcript passage" sets where the lift may run. A page in such a note's `sources` SHALL qualify only when three conditions hold. It is an audio or video page with timed text. This call's vector lane retrieved it. It does not rank above the note. Search SHALL place the first qualifying recording directly after the first note that lists it.

#### Scenario: A recording holds what its note left out

- **GIVEN** a note lists a timed recording whose transcript is in another language than the note
- **WHEN** a default search paraphrases a moment that the note's summary omits
- **AND** the vector lane retrieves the recording's segment
- **THEN** the recording is the hit directly after the note
- **AND** its passage holds the matched lines with their times

#### Scenario: The vector lane did not retrieve the recording

- **WHEN** a note in the first three compiled hits lists a recording that the vector lane did not retrieve
- **THEN** the reply does not hold the recording

#### Scenario: The caller chooses the ranking

- **WHEN** a caller sets `prefer_compiled` or a search mode other than hybrid
- **THEN** search does not place a cited recording

### Requirement: Placing a cited recording stays bounded

Search SHALL place at most one cited recording in a call. A note in the last returned position SHALL NOT trigger a placement. The step SHALL add no score, threshold, encoding, candidate or index. It SHALL read at most four listed pages for each note, and SHALL NOT read a listed page that the vector lane did not retrieve.

#### Scenario: A note lists many recordings

- **WHEN** a note in the first three compiled hits lists twenty recordings and the vector lane retrieved two of them
- **THEN** search reads at most those two listed pages
- **AND** the reply holds at most one of them after the note

#### Scenario: The note is the last returned hit

- **WHEN** the only note that lists a qualifying recording is the last returned hit
- **THEN** search places no recording

### Requirement: A cited recording follows the caller's access

Search SHALL NOT place a page that the caller may not read, or a page whose segment it cannot verify at its published bytes. The reply SHALL then hold none of that page's text. The step's outcome SHALL NOT depend on a page that the caller may not read.

#### Scenario: The caller may not read the recording

- **WHEN** a note lists a recording that the caller may not read
- **THEN** the reply holds neither the recording nor any of its text
- **AND** the explanation names the same outcome as for a recording that the vector lane did not retrieve

#### Scenario: The recording changed after publication

- **WHEN** a qualifying recording's bytes no longer match its published segment
- **THEN** search does not place it and reports incomplete retrieval

### Requirement: The cited recording step names its outcome

When the step runs, the retrieval explanation SHALL name its outcome as `inserted`, `cited_not_retrieved` or `skipped_deadline`. A placed hit's ordering path SHALL name the step. When the request deadline skips the step, the reply's `budget.skipped` SHALL also name it.

#### Scenario: A recording is placed

- **WHEN** search places a cited recording after its note
- **THEN** the explanation names the outcome `inserted`

#### Scenario: No recording qualifies

- **WHEN** the step runs and no listed recording qualifies
- **THEN** the explanation names the outcome `cited_not_retrieved`

#### Scenario: The deadline is spent

- **WHEN** the request budget is spent before the step's first read
- **THEN** search places no recording
- **AND** the explanation names `skipped_deadline` and `budget.skipped` names the step

### Requirement: Projected search keeps its own ranking and passages

When a governed projection serves a search, search SHALL NOT run the cited recording step. Projected passages SHALL keep their current window, without the whole-line rule. The projected path keeps its own transcript lift.

#### Scenario: A governed projection serves the search

- **WHEN** a governed projection serves a search whose top note lists a timed recording
- **THEN** search places no cited recording
- **AND** each projected passage keeps the window that the projected path sets
