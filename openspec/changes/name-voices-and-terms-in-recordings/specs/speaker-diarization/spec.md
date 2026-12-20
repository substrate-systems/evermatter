## MODIFIED Requirements

### Requirement: Default-Off and Anonymous Fallback

Diarization SHALL run on every recording on a host where the diarization sidecar is installed, unless `EVERMATTER_DIARIZE` holds a falsy value or the request sets `diarize: false`. The falsy values are `""`, `0`, `false`, `no`, and `off`, in any case, after trimming whitespace. A host without the sidecar SHALL produce the plain transcript. With zero enrolled profiles, diarization SHALL emit anonymous labels.

#### Scenario: Sidecar installed and variable unset

- **WHEN** `EVERMATTER_DIARIZE` is unset and the diarization sidecar is installed
- **THEN** the recording is diarized and its clusters are matched against enrolled profiles

#### Scenario: No profiles enrolled

- **WHEN** diarization runs and no voice profiles are enrolled
- **THEN** it emits anonymous `[Speaker A]: …` turns
- **AND** no voice-embedding model is loaded for profile matching

#### Scenario: Diarization disabled

- **WHEN** the request sets `diarize: false`
- **THEN** extraction emits the plain transcript with no diarization and no profile lookup

#### Scenario: Falsy value counts as unset

- **WHEN** `EVERMATTER_DIARIZE` is set to `0`, `false`, `no`, `off`, or `""` (any case)
- **THEN** extraction emits the plain transcript with no diarization and no profile lookup

#### Scenario: No sidecar

- **WHEN** the diarization sidecar is not installed
- **THEN** extraction emits the plain transcript, and the sidecar facts say that speaker attribution is unavailable

### Requirement: Local Voice-Profile Store

Voice profiles SHALL be persisted in a single local JSON store beside the embedding sidecar, NOT under the vault's note trees, NOT a queryable markdown sidecar, and never indexed by `find`. Each profile SHALL record its name, a 192-dim ECAPA centroid, a per-profile threshold, a sample count, an `is_self` flag, and an optional `entity`: the ref of a page whose type has the `person` trait.

#### Scenario: Profile persisted outside vault content

- **WHEN** a speaker is enrolled
- **THEN** the profile is written to the JSON store in the operational sidecar directory
- **AND** no file under the vault's `Knowledge Base/` note trees is created or modified

#### Scenario: Multi-sample enrollment averages the centroid

- **WHEN** the same name is enrolled from an additional audio sample
- **THEN** the stored centroid is the running average over all samples
- **AND** the `samples` count reflects the number of samples enrolled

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

### Requirement: A Speaker-Scoped Search Returns The Speaker's Lines

For each page that a speaker-scoped `find` returns, the result SHALL carry the requested speaker's lines, each with its start and end time. With a query, these SHALL be the speaker's lines that match it. Without a query, they SHALL be the speaker's first lines up to the reply's line limit, with the count of the rest.

#### Scenario: A speaker and a query

- **WHEN** `find` is called with `speakers=["Alice"]` and a query
- **THEN** each returned page carries Alice's lines that match the query, with their times

#### Scenario: A speaker and no query

- **WHEN** `find` is called with `speakers=["Alice"]` and no query
- **THEN** each returned page carries Alice's first lines up to the line limit and the count of her other lines

### Requirement: A Profile Link Follows Its Person Page

The store SHALL check that a linked page's type has the `person` trait. When the linked page is renamed, the profile SHALL follow the ref. When the page is removed, the profile SHALL drop the link and keep its name and centroid.

#### Scenario: A link to a page without the trait

- **WHEN** the owner links a profile to a page whose type lacks the `person` trait
- **THEN** the link is refused with a reason that names the trait

#### Scenario: The linked page is removed

- **WHEN** the page that a profile links to is removed
- **THEN** the profile drops the link and keeps its name and centroid

### Requirement: Unmatched Voices Are Kept As Local Voice Prints

After profile matching, each cluster that no profile claims and that holds at least the speaker policy's `min_print_seconds` of speech SHALL be stored as a voice print with its centroid, Source ref, label, speech seconds and up to three sample line spans. The print store SHALL be a state file beside the profile store, never under the note trees and never indexed. A new print SHALL join an earlier unknown voice under the profile matching rules. A Cloud cell SHALL store no print.

#### Scenario: A voice heard in one recording

- **WHEN** an unknown voice is heard in one recording only
- **THEN** its print is stored and no finding is raised

#### Scenario: A short cluster

- **WHEN** an unmatched cluster holds less speech than `min_print_seconds`
- **THEN** no print is stored for it

#### Scenario: The last recording of a voice is removed

- **WHEN** the Source of the only recording that holds an unknown voice is removed
- **THEN** the voice's prints are deleted with it

### Requirement: A Recurring Unknown Voice Is Offered For Naming

When an unknown voice is heard in at least the speaker policy's `recurring_after` recordings, the audit SHALL raise one `recurring_unknown_voice` finding that names the recordings and quotes sample lines with their times. Only the owner's answer SHALL decide it: a name, "not now", or "forget this voice". No agent SHALL answer it on the owner's behalf.

#### Scenario: A voice that recurs

- **WHEN** the same unknown voice is heard in a second recording and `recurring_after` is 2
- **THEN** one `recurring_unknown_voice` finding names both recordings with sample lines and times

#### Scenario: The owner names the voice

- **WHEN** the owner answers the finding with a name
- **THEN** a profile with that name is enrolled from the voice's prints
- **AND** each recording that holds the voice shows the name in its turns and its `speakers:` list, with page history
- **AND** the prints leave the print store

#### Scenario: The owner says not now

- **WHEN** the owner answers "not now"
- **THEN** the finding stays dismissed until the voice is heard in one more recording

#### Scenario: The owner forgets the voice

- **WHEN** the owner answers "forget this voice"
- **THEN** the voice's prints are deleted and no later finding names that voice
