## MODIFIED Requirements

### Requirement: Named-Speaker Attribution via Voice Profiles

When diarization runs and a profile is enrolled, the system SHALL embed a recording's clusters and turns in one model load and score each profile by its best centroid's cosine. A cluster SHALL take a name only when it clears the speaker policy's floor, margin and standout rules. A turn of a cluster left anonymous SHALL be matched by the turn rules only while the policy holds their values. Rendering SHALL follow `EVERMATTER_SEMANTIC_SEGMENTS`; `speakers` SHALL keep the merged-turn shape.

#### Scenario: Enrolled speaker is named in the transcript

- **WHEN** a media file is diarized for a vault with an enrolled profile "Fixture Speaker" and a cluster's
  ECAPA centroid matches one of the profile's centroids above threshold and margin
- **THEN** that cluster's turns are rendered as `[Fixture Speaker]: …` in the transcript text (prefixed
  `[m:ss]` per segment when `EVERMATTER_SEMANTIC_SEGMENTS` is set)
- **AND** the structured `speakers` field carries `speaker: "Fixture Speaker"` for those turns

#### Scenario: Unknown voice stays anonymous

- **WHEN** a cluster's centroid and each of its turns fail every profile's rules
- **THEN** the cluster is labeled with a stable anonymous label (`Speaker A`, `Speaker B`, … by
  first-onset order)
- **AND** no profile name is applied to it

#### Scenario: Over-split single speaker is merged before attribution

- **WHEN** pyannote splits one speaker into two clusters whose centroids are within the merge
  threshold
- **THEN** the two clusters are merged via average-linkage before attribution
- **AND** a single profile can label the merged group

#### Scenario: Timed rendering keeps merged-turn structure

- **WHEN** a diarized transcript is rendered with `EVERMATTER_SEMANTIC_SEGMENTS` set
- **THEN** the text is per-segment timed lines while the structured `speakers` list remains
  the merged-turn shape, so the `speakers:` frontmatter and speaker filters are unaffected

#### Scenario: A far-field turn is named

- **WHEN** a cluster's mean misses the floor, and one of its turns clears the turn threshold and the margin for "Fixture Speaker"
- **THEN** that turn renders as `[Fixture Speaker]: …`
- **AND** the cluster's other turns keep its anonymous label

#### Scenario: Turn rules without values

- **WHEN** the speaker policy holds no `turn_threshold` or no `min_turn_seconds`
- **THEN** no turn is matched, and today's cluster rule alone names speakers

#### Scenario: One load per recording

- **WHEN** a recording has several clusters and anonymous turns to embed
- **THEN** the audio is decoded once and the voice-embedding model is loaded once for that recording

### Requirement: Default-Off and Anonymous Fallback

The capability SHALL change no behavior unless `EVERMATTER_DIARIZE` is set truthy or a request sets `diarize`. The values `""`, `0`, `false`, `no`, and `off` (case-insensitive, after trimming whitespace) SHALL be treated as unset. With diarization disabled, the system SHALL produce the plain transcript. Enabled with zero enrolled profiles and voice prints off, it SHALL produce today's anonymous diarization, with lines split at speaker changes, and load no voice-embedding model.

#### Scenario: No profiles enrolled

- **WHEN** `EVERMATTER_DIARIZE` is set, no voice profile is enrolled and voice prints are off
- **THEN** diarization runs as today, emitting anonymous `[Speaker A]: …` turns, with lines split at speaker changes
- **AND** no voice-embedding model is loaded

#### Scenario: Diarization disabled

- **WHEN** `EVERMATTER_DIARIZE` is unset and the request does not set `diarize`
- **THEN** extraction emits the plain transcript with no diarization and no profile lookup

#### Scenario: Falsy value counts as unset

- **WHEN** `EVERMATTER_DIARIZE` is set to `0`, `false`, `no`, `off`, or `""` (any case)
- **THEN** extraction behaves exactly as if the variable were unset

### Requirement: Local Voice-Profile Store

Voice profiles SHALL be persisted in a single local JSON store beside the embedding sidecar, NOT under the vault's note trees, NOT a queryable markdown sidecar, and never indexed by `find`. Each profile SHALL record its name, one or more 192-dim ECAPA centroids each with its sample count, `centroid` and `samples` from the one with most samples, an optional threshold override, an `is_self` flag and an optional `entity`. A write after a failed read of an existing store file SHALL be refused.

#### Scenario: Profile persisted outside vault content

- **WHEN** a speaker is enrolled
- **THEN** the profile is written to the JSON store in the operational sidecar directory
- **AND** no file under the vault's `Knowledge Base/` note trees is created or modified

#### Scenario: Multi-sample enrollment averages the centroid

- **WHEN** the same name is enrolled from an additional sample that clears `print_join` and `print_margin` against one of its centroids
- **THEN** that centroid becomes the running average over its samples
- **AND** that centroid's `samples` count reflects the number of samples it holds

#### Scenario: Join values absent

- **WHEN** the speaker policy holds no `print_join` or no `print_margin`, and a profile gets another sample
- **THEN** the sample folds into the primary centroid as today, and the profile keeps one centroid

#### Scenario: A sample from another microphone

- **WHEN** an additional sample of a profile clears none of its centroids
- **THEN** the sample is stored as a new centroid of the profile
- **AND** matching scores the profile by its best centroid

#### Scenario: A failed read refuses a write

- **WHEN** an existing store file cannot be read and an enrolment tries to write a profile
- **THEN** the write is refused with a reason, and the store file is unchanged

#### Scenario: No store file yet

- **WHEN** no store file exists and the owner enrols a profile
- **THEN** the store is created with that profile

#### Scenario: A rollback to an older release

- **WHEN** a retained older release reads a profile that holds several centroids
- **THEN** it matches the profile by `centroid`
- **AND** it folds a new sample into `centroid` weighted by `samples`, the primary centroid's count
- **AND** an enrolment that it writes drops the extra centroids and the `entity` link

### Requirement: Speaker-Scoped Search

The system SHALL support filtering `find` results by speaker: a `speakers` filter restricts results to pages whose `speakers:` frontmatter includes any of the requested names (case-insensitive), or the title or an alias of a person page that a profile links to. The filter SHALL combine with the query and other filters by AND, and within the speaker list by OR. An unset filter SHALL NOT scope by speaker; a page without a `speakers:` list SHALL NOT match a non-empty filter.

#### Scenario: Find what a speaker said

- **WHEN** `find` is called with `speakers=["Alice"]`
- **THEN** only pages whose `speakers:` frontmatter includes "Alice" (case-insensitive) are returned
- **AND** the filter is AND'd with the query and any other filters

#### Scenario: Find by a linked person's alias

- **WHEN** a profile named "Alice" links to a person page with the alias "Al", and `find` is called with `speakers=["Al"]`
- **THEN** the pages whose `speakers:` include "Alice" are returned

#### Scenario: Unset speaker filter changes nothing

- **WHEN** `find` is called without a `speakers` filter
- **THEN** results are unchanged — no page is hidden on the basis of its speakers

## ADDED Requirements

### Requirement: Speaker Thresholds Are One Policy Record

Every speaker threshold SHALL be read from the speaker policy in `media_models.json`, which carries a source line for its values, and none SHALL be a constant in code. An `EVERMATTER_VOICE_*` override SHALL win over the record, and a profile's stored threshold for that profile. A naming rule whose values the record lacks SHALL stay off. The turn and join values SHALL enter the record only after a calibration passes its held-out confirmation.

#### Scenario: A threshold from the policy record

- **WHEN** no override is set and the speaker policy changes its floor
- **THEN** matching uses the new floor for every profile without a stored threshold

#### Scenario: A calibration that fails its confirmation

- **WHEN** the held-out meetings name more wrong speakers than today's cluster rule
- **THEN** the record holds no turn or join values, its other values stay as today, and today's cluster rule alone names speakers

#### Scenario: An environment override

- **WHEN** `EVERMATTER_VOICE_MARGIN` is set
- **THEN** matching uses its value instead of the record's margin

### Requirement: A Line That Spans A Speaker Change Is Split At The Turn

When a transcript line overlaps another speaker's turn for at least the speaker policy's `min_split_seconds`, the stage SHALL split the line at the turn boundary: by word timing where the engine returns it, else by decoding each part again as a clip in the line's language. Each part SHALL take its turn's label. A part without text, or parts that together lack a word of the line, SHALL leave the line whole under the speaker with the larger overlap. The sidecar SHALL count the lines split and the lines left whole.

#### Scenario: An interjection inside a long line

- **WHEN** a long line of one speaker holds a turn of another speaker longer than `min_split_seconds`
- **THEN** the transcript holds the interjection as its own line under the other speaker's label, at its time

#### Scenario: A short overlap

- **WHEN** a line overlaps another speaker's turn for less than `min_split_seconds`
- **THEN** the line stays whole under the speaker with the larger overlap

#### Scenario: A sliver beside a turn boundary

- **WHEN** a piece between two turn boundaries lasts less than `min_split_seconds`
- **THEN** it joins its longer neighbour, and no part shorter than `min_split_seconds` is decoded alone
- **AND** what the engine says of a rest of a part shorter than `min_split_seconds` is left out

#### Scenario: A second decode misses a word

- **WHEN** the parts of a line together say less than the line at some place, without regard to case and punctuation
- **THEN** the line stays whole with every word that it had, and the sidecar counts it as left whole
- **AND** a word that a part gives as another word does not keep the line whole

#### Scenario: A part gives no text

- **WHEN** a part of a split line decodes to no text
- **THEN** the line stays whole under the speaker with the larger overlap, and the sidecar counts it as left whole

### Requirement: Voice Prints Are The Owner's Opt-In

Voice prints of unknown voices SHALL stay off until the owner runs `evermatter voice-prints on` at a terminal, reads the disclosure and types the confirmation, which records `consent_at`. The command SHALL refuse without a terminal, and no flag or agent-reachable call SHALL turn prints on. `evermatter voice-prints off` SHALL stop new prints and delete every stored print, reporting the counts. A Cloud cell SHALL store no print.

#### Scenario: Prints are off by default

- **WHEN** a recording with an unmatched voice is diarized and the owner has not opted in
- **THEN** no voice print is stored, and no recurring-voice item can arise

#### Scenario: An agent's shell call

- **WHEN** `evermatter voice-prints on` runs without a terminal
- **THEN** it prints the disclosure and the instruction to run it at a terminal, and prints stay off

#### Scenario: The owner turns prints off

- **WHEN** the owner runs `evermatter voice-prints off`
- **THEN** no new print is stored, every stored print is deleted, and the reply gives the counts

### Requirement: Unmatched Voices Are Kept As Local Voice Prints

While prints are on, each unclaimed cluster, with named turns below `named_share` of its speech and unnamed turns of at least `min_print_seconds`, SHALL be stored as a print of those turns with Source ref, turn spans and at most three sample lines. A print SHALL join the most similar voice centroid when it clears `print_join` and beats the runner-up by `print_margin`, never one holding a print of its recording. Otherwise it SHALL start a voice. Without those values, no print SHALL be stored.

#### Scenario: A voice heard in one recording

- **WHEN** an unknown voice is heard in one recording only
- **THEN** its print is stored and no item is raised

#### Scenario: A short cluster

- **WHEN** the unnamed turns of an unmatched cluster hold less speech than `min_print_seconds`, whatever the cluster's total
- **THEN** no print is stored for it

#### Scenario: A cluster with a named turn

- **WHEN** a cluster stays anonymous and its named turns hold at least `named_share` of its speech
- **THEN** no print is stored for that cluster

#### Scenario: A cluster with a few named turns

- **WHEN** a cluster stays anonymous and its named turns hold less than `named_share` of its speech
- **THEN** its print is computed from its unnamed turns only

#### Scenario: Print join values absent

- **WHEN** the speaker policy holds no `print_join` or no `print_margin`
- **THEN** no print is stored, even with prints on, and no recurring-voice item is raised
- **AND** `evermatter voice-prints on` says that recurring voices wait for calibrated values

#### Scenario: Two clusters of one recording

- **WHEN** two unmatched clusters of one recording are both near the same voice
- **THEN** at most one of them joins that voice

### Requirement: The Voice-Print Store Is Private And Short-Lived

The print store SHALL be a SQLite database in the private state directory with `secure_delete` on, rebuildable so backups leave it out, never in pages or the index. Where the removal of a Source has a state-file registry, the store's entry SHALL be `clear` by Source ref, so the removal deletes the prints; elsewhere the next sweep SHALL delete them. A sweep at each print write and worker start SHALL delete one-recording voices older than `single_recording_days` and prints whose recording was removed. Diarizing again SHALL replace a recording's prints, keeping voices by turn overlap.

#### Scenario: The recording of a voice is removed

- **WHEN** the Source of a recording that holds prints is removed
- **THEN** that recording's prints are deleted, by the removal or by the next sweep, and a voice left without prints is deleted

#### Scenario: A recording deleted outside the removal path

- **WHEN** no page of the vault holds a recording's Source any more, whatever removed it
- **THEN** the next sweep deletes that recording's prints

#### Scenario: The vault cannot be read whole

- **WHEN** a sweep runs while a folder or page cannot be read, or the disk of the vault is not mounted
- **THEN** no print and no profile link is deleted

#### Scenario: A recording is read but never published

- **WHEN** a process measured prints and its result was never published
- **THEN** the prints wait in the print store only, and the first sweep after one day deletes them

#### Scenario: A one-recording voice expires

- **WHEN** a voice has held prints of one recording only for longer than `single_recording_days`
- **THEN** the voice and its prints are deleted

#### Scenario: A backup runs

- **WHEN** the personal backup stages the account's state
- **THEN** it stages no file of the print store

#### Scenario: A recording is diarized again

- **WHEN** a recording with prints is diarized again
- **THEN** its old prints are replaced, and a new print whose turns cover more than half of an old print's speech keeps that print's voice

### Requirement: A Recurring Unknown Voice Is Offered For Naming

When a voice holds prints of at least the speaker policy's `recurring_after` recordings, the audit SHALL raise one `recurring_unknown_voice` item with the voice id and sample lines with their times. A caller SHALL see a recording in the item only when it can see that recording's page; one it cannot see reads as absent, and the item is not raised for a caller who sees too few. The item SHALL point to the owner's "Keep a voice" action.

#### Scenario: A voice that recurs

- **WHEN** the same unknown voice is heard in a second recording and `recurring_after` is 2
- **THEN** one `recurring_unknown_voice` item names both recordings with sample lines and times
- **AND** it names "Keep a voice" as the way to name the voice

#### Scenario: A recording the caller cannot see

- **WHEN** a caller cannot see one of the two recordings that hold a voice and `recurring_after` is 2
- **THEN** the caller's review queue holds no item for that voice

### Requirement: Keeping A Voice Takes A Recurring Voice

The owner's "Keep a voice" action SHALL also take a voice id, through `enroll-speaker` and the terminal Home, and SHALL show the voice's sample lines before the owner confirms. A new name SHALL enrol a profile from the voice's prints; an existing profile's name SHALL add the voice's centroid to that profile. Each recording that holds the voice SHALL show the name, with page history, and the prints SHALL leave the store. No MCP tool SHALL take this action.

#### Scenario: The owner names the voice

- **WHEN** the owner keeps a recurring voice under a new name
- **THEN** a profile with that name is enrolled from the voice's prints
- **AND** each recording that holds the voice shows the name in its turns and its `speakers:` list, with page history
- **AND** the prints leave the print store

#### Scenario: The voice is an existing profile

- **WHEN** the owner keeps a recurring voice under the name of an existing profile
- **THEN** the voice's centroid joins that profile, as a new centroid unless it clears one of the profile's centroids
- **AND** later recordings in the same conditions match that profile

#### Scenario: An agent cannot name the voice

- **WHEN** an agent tries to name a recurring voice through MCP
- **THEN** no MCP tool takes a name for it, and the answer names the owner's "Keep a voice" action

### Requirement: An Agent Relays Only Not Now, Ignore Or Forget

The owner operation `voice_prints.answer` SHALL take a voice id and one of `not_now`, `ignore` or `forget`, and SHALL refuse a name. `not_now` SHALL record the review queue's dismissal with reason `deferred`, and the item SHALL return when the voice reaches one more recording. `ignore` SHALL mark the voice ignored and raise no item for it again; it SHALL keep at most `ignored_prints_max` prints, dropping the oldest. `forget` SHALL delete the voice's prints.

#### Scenario: The owner says not now

- **WHEN** the answer is `not_now`
- **THEN** the item leaves the review queue until the voice is heard in one more recording

#### Scenario: The owner ignores the voice

- **WHEN** the answer is `ignore` and the voice is later heard in more recordings
- **THEN** the later prints join the ignored voice, and no item is raised for it
- **AND** beyond `ignored_prints_max` prints the oldest is dropped, and the voice's centroid is computed again from the prints it keeps

#### Scenario: The owner forgets the voice

- **WHEN** the answer is `forget`
- **THEN** the voice's prints are deleted, and a later recording of the same person starts a new voice

#### Scenario: An answer with a name

- **WHEN** the call carries a name for the voice
- **THEN** it is refused with a reason that names the owner's "Keep a voice" action

### Requirement: A Speaker-Scoped Search Returns The Speaker's Lines

When a speaker-scoped `find` has a query, each hit's matched passage SHALL be filtered to the requested speaker's lines, each with its start and its end. A line's end SHALL be the next line's start, and SHALL read `unknown` for the last line and for merged turns, which carry no times. A hit whose passage holds none of the speaker's lines SHALL say so. Without a query, the results SHALL be unchanged.

#### Scenario: A speaker and a query

- **WHEN** `find` is called with `speakers=["Alice"]` and a query
- **THEN** each hit's passage holds only Alice's lines, each with its start and its end

#### Scenario: The passage holds no line of the speaker

- **WHEN** the query matches another speaker's line on a page where Alice speaks
- **THEN** the hit says that its passage holds no line of Alice

#### Scenario: Merged turns carry no times

- **WHEN** the matched passage comes from a transcript of merged turns
- **THEN** each of Alice's lines reads its start and its end as `unknown`

#### Scenario: A speaker and no query

- **WHEN** `find` is called with `speakers=["Alice"]` and no query
- **THEN** the results are those of the speaker filter alone, with no lines added

### Requirement: A Profile Link Follows Its Person Page

The store SHALL check that a linked page's type has the `person` trait. When the linked page is renamed, the profile SHALL keep the link through the page's ref. When the page is removed, the profile SHALL drop the link and keep its name and centroids.

#### Scenario: A link to a page without the trait

- **WHEN** the owner links a profile to a page whose type lacks the `person` trait
- **THEN** the link is refused with a reason that names the trait

#### Scenario: The linked page is renamed

- **WHEN** the page that a profile links to is renamed
- **THEN** the profile still links to it, and a speaker filter matches the new title

#### Scenario: The linked page is removed

- **WHEN** the page that a profile links to is removed
- **THEN** the profile drops the link and keeps its name and centroids
