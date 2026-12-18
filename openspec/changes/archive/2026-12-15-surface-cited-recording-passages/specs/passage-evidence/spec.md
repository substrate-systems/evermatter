## ADDED Requirements

### Requirement: A timed passage keeps whole lines

This rule covers the ordinary search path, where a hit's passage is cut from the page's stored text. When the match falls in a line that the timed-line parser reads, search SHALL start the passage at the start of a timed line and end it at a line end. The passage SHALL hold the matched line. Each line SHALL keep its time, and its speaker label when present. A matched line longer than the passage bound SHALL keep the usual cut.

#### Scenario: A segment in the middle of a recording

- **WHEN** a search matches a segment in the middle of a timed recording page
- **THEN** the hit's passage starts with the time of a timed line
- **AND** `read_memory` at `passage.offset` returns a window that starts with that line

#### Scenario: A timed Source without a verified turn

- **WHEN** a search matches a timed text Source in the Sources tree, and the transcript turn match does not verify
- **THEN** the hit's passage starts with the time of a timed line

### Requirement: A timed recording passage shows the time of its match

On an audio or video hit whose passage keeps whole timed lines, `transcript_match_at` SHALL be the time of the matched line. For a vector match, that line SHALL be the first line of the matched segment, unless the passage bound cuts the window around the query's match. Otherwise it SHALL be the line that holds the query's match.

#### Scenario: The time is on a line of the passage

- **WHEN** a search returns an audio or video hit whose passage keeps whole timed lines
- **THEN** `transcript_match_at` equals the time on a line of that passage

### Requirement: A note's cited recording appears beside it

Wherever search may lift a verified transcript, it SHALL check the first three compiled hits before the last returned position. A page such a note lists in a source field, timed with whole lines, SHALL qualify when its best row beats chance for the note's own recordings' rows, whatever its vector-lane rank; where chance cannot be measured, when the lane ranks it within the limit. Search SHALL place the best qualifying recording right after the note.

#### Scenario: A recording holds what its note left out

- **GIVEN** a note lists a timed recording whose transcript is in another language than the note
- **WHEN** a default search paraphrases a moment that the note's summary omits
- **AND** pages in the query's language outrank the recording's segment in the vector lane, beyond the call's `limit`
- **THEN** the recording is the hit directly after the note
- **AND** its passage holds the matched lines with their times

#### Scenario: A listed recording matches only by chance

- **WHEN** a note lists a timed recording, and no row of the recording beats chance for the query
- **THEN** search does not place the recording

#### Scenario: Chance cannot be calibrated

- **WHEN** a candidate note lists a recording and the vector lane scored no resident matrix for the query, as on the disk-scoring profile or during an index build
- **THEN** search places the recording only when the vector lane ranks it within the call's limit
- **AND** a failed read is not reported, because nothing failed

#### Scenario: The caller chooses the ranking

- **WHEN** a caller sets `prefer_compiled` or a search mode other than hybrid
- **THEN** search does not place a cited recording

### Requirement: Placing a cited recording stays bounded

Search SHALL place at most one cited recording per call, never after a note in the last returned position. The step SHALL add no encoding, matrix scan, lane candidate or index, and SHALL score only the listed audio and video pages' rows under the lane's admission. It SHALL build at most one recording per note, or, where chance cannot be measured, only listed recordings within the limit.

#### Scenario: A note lists many recordings

- **WHEN** a note in the first three compiled hits lists twenty recordings and chance can be measured
- **THEN** search scores only their rows and builds a hit for at most one of them
- **AND** the reply holds at most one of them after the note

#### Scenario: The note is the last returned hit

- **WHEN** the only note that lists a qualifying recording is the last returned hit
- **THEN** search places no recording

### Requirement: A cited recording follows the caller's access

Search SHALL NOT place a page that the caller may not read, or a page whose indexed segment it cannot read. The reply SHALL then hold none of that page's text. The step's outcome SHALL NOT depend on a page that the caller may not read.

#### Scenario: The caller may not read the recording

- **WHEN** a note lists a recording that the caller may not read
- **THEN** the reply holds neither the recording nor any of its text
- **AND** the explanation names the same outcome as for a listed recording that matches only by chance

#### Scenario: The indexed segment cannot be read

- **WHEN** search cannot read a qualifying recording's indexed segment
- **THEN** search does not place it and reports incomplete retrieval

### Requirement: The cited recording step names its outcome

When the step may run, the final ordering of the retrieval explanation SHALL name one outcome: `inserted`, `already_shown`, `cited_not_retrieved`, `none_listed`, `skipped_deadline` or `read_failed`. `none_listed` SHALL depend only on the candidate notes' source fields. A placed hit's ordering path SHALL name the step. When the request deadline skips the step, the reply's `budget.skipped` SHALL name it.

#### Scenario: A recording is placed

- **WHEN** search places a cited recording after its note
- **THEN** the explanation names the outcome `inserted`

#### Scenario: The recording already shows

- **WHEN** a qualifying recording already ranks above its note or directly after it
- **THEN** search leaves the order as it is
- **AND** the explanation names the outcome `already_shown`

#### Scenario: No candidate note lists a page

- **WHEN** no candidate note lists a page in a source field
- **THEN** the explanation names the outcome `none_listed`

#### Scenario: No listed recording qualifies

- **WHEN** a candidate note lists pages and none of them qualifies
- **THEN** the explanation names the outcome `cited_not_retrieved`

#### Scenario: The listed pages cannot be read

- **WHEN** reading the listed pages' stored rows or scoring their rows raises an error
- **THEN** search places a listed recording only when the vector lane ranks it within the call's limit
- **AND** when that rule finds no qualifying recording, the explanation names the outcome `read_failed`, not `cited_not_retrieved`

#### Scenario: The deadline is spent

- **WHEN** the request deadline has passed before the step's first read
- **THEN** search places no recording
- **AND** the explanation names `skipped_deadline` and `budget.skipped` names the step
