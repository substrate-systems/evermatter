## Purpose

Let an owner keep a transcript separately from its recording and confirm when the two belong together.

## ADDED Requirements

### Requirement: Standalone media transcripts are Sources

The system SHALL keep the exact original bytes of a SubRip, WebVTT or explicitly identified plain-text media transcript. Each original SHALL have an addressable Source and an extraction status. Readable cues SHALL retain their text and known times. The system SHALL leave unknown cue times unknown.

#### Scenario: A timed transcript arrives on its own

- **WHEN** a caller files a supported timed transcript
- **THEN** the Source retains its original bytes and makes its readable cues searchable

#### Scenario: A plain-text transcript has no cue times

- **WHEN** a caller identifies a plain-text file as a media transcript
- **THEN** the Source contains its readable text and reports cue times as unknown

#### Scenario: A malformed transcript is preserved

- **WHEN** the timed-text reader cannot read a transcript fully
- **THEN** the system preserves its original and reports the incomplete extraction
- **AND** the incomplete extraction does not supply a recording's transcript

### Requirement: Transcript match proposals are bounded and reviewable

When matching is enabled, arrival of either input SHALL allow a bounded search for a counterpart. The system SHALL consider known cue bounds, capture dates and evidence from a bounded speech sample. A proposal SHALL bind both input revisions and require both inputs to be visible to its reader. Only a governed confirmation MAY persist a relationship or attach a transcript.

#### Scenario: A matching recording arrives later

- **WHEN** a recording arrives after its standalone transcript and enabled comparison supports the match
- **THEN** the owner can review the matching pair
- **AND** the review item names the evidence used for the match

#### Scenario: Timing is similar but speech disagrees

- **WHEN** a candidate has a similar duration but the comparison finds different speech
- **THEN** the system offers no match for that pair

### Requirement: A likely match delays automatic speech for a bounded time

A likely match MAY delay automatic speech work for a recording only when the deployment configures a maximum wait. Only an unfinished comparison or a live proposal SHALL keep the delay. An explicit speech request SHALL NOT wait.

#### Scenario: A proposal expires or cannot be evaluated

- **WHEN** the comparison is unavailable or the configured wait expires
- **THEN** ordinary media processing can proceed
- **AND** automatic speech work for unrelated recordings remains eligible

#### Scenario: The comparison reaches no proposal

- **WHEN** the comparison disagrees or abstains, or the owner rejects the proposal
- **THEN** automatic speech work for that recording becomes eligible at once

#### Scenario: An explicit speech request arrives during the wait

- **WHEN** a caller explicitly requests speech extraction for a held recording
- **THEN** the extraction does not wait for the match

### Requirement: Confirmation uses the supplied transcript with current authority

Confirmation SHALL recheck both input revisions and disclosure, then add `transcript_of` if authorised. Repeating a committed decision SHALL return the existing result under current disclosure.

#### Scenario: An excerpt belongs to the recording

- **WHEN** an authorised caller confirms a match whose transcript covers only an excerpt
- **THEN** the relationship appears and automatic speech remains eligible

#### Scenario: The proposal or authority changed

- **WHEN** an input changes or its disclosure no longer permits confirmation
- **THEN** the decision reports that it cannot apply
- **AND** it publishes neither a relationship nor a replacement extraction

### Requirement: Supplied text can satisfy automatic speech extraction

The recording MAY use the supplied text when confirmation attests whole-recording coverage in the spoken language and its known times fit the recording. Every read of that text SHALL enforce both Sources' current disclosure rules. A completed extraction or an explicit speech request SHALL keep priority.

#### Scenario: Confirmation comes before automatic speech extraction

- **WHEN** an authorised caller confirms a current, whole-recording transcript for use before automatic speech extraction begins
- **THEN** the recording links to the transcript and uses its supplied text
- **AND** the original recording and transcript remain available

#### Scenario: Transcript disclosure changes after confirmation

- **WHEN** the recording is visible to a reader and the supplied transcript later becomes restricted to that reader
- **THEN** the recording serves none of the restricted text or reference to that reader
- **AND** the reader's access change leaves the speech job's eligibility unchanged

#### Scenario: The worker restarts after confirmation

- **WHEN** the worker reconciles a recording whose bound transcript revision and text remain available
- **THEN** the supplied transcript satisfies the recording's automatic speech job

#### Scenario: A bound transcript disappears

- **WHEN** reconciliation confirms that the bound revision or text is gone
- **THEN** ordinary automatic speech work becomes eligible again

#### Scenario: Confirmation comes after the wait ends

- **WHEN** the owner confirms a match after the configured wait ended and automatic speech extraction published
- **THEN** the relationship appears and the automatic transcript remains current

#### Scenario: The recording already has a transcript

- **WHEN** an authorised caller confirms a match after speech extraction published
- **THEN** the relationship appears and the completed extraction remains current
