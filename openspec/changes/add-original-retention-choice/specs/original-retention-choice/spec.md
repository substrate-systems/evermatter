## ADDED Requirements

### Requirement: Originals are kept unless the owner chooses otherwise

The system SHALL keep every captured original by default. It SHALL discard one only on the owner's request for that original, or when the owner's setting for its kind or the capture's override says so for an original that a capture call admitted after the setting and that no opted-in protection policy covers. Only an image, audio or video held as a pool object or a digest-addressed Cloud filing SHALL be eligible.

#### Scenario: A vault has no retention setting
- **WHEN** a video is captured and processed in a vault with no retention setting
- **THEN** the original stays kept

#### Scenario: A file arrives by sync
- **WHEN** the owner's video setting is discard and a video arrives through file sync
- **THEN** the video is kept

#### Scenario: An ordinary file
- **WHEN** the owner asks to discard a video held as an ordinary file, even in a pooled vault
- **THEN** the request refuses and names the reason

### Requirement: Only the owner can request a discard

Validation SHALL refuse a change to the retention setting, a discard override, `originals.discard` or `originals.keep` from any caller other than the owner principal with unrestricted content authority. The refusal SHALL use `RETENTION_OWNER_ONLY` and SHALL be identical at preview and at commit. A discard override on bytes that deduplicate onto a kept Source SHALL be ignored, and the reply SHALL say so.

#### Scenario: A non-owner asks to discard
- **WHEN** a connector without unrestricted content authority passes `original: discard_after_processing`
- **THEN** the capture refuses with `RETENTION_OWNER_ONLY` at preview and at commit

### Requirement: Evidence and protected originals are never discarded

Validation SHALL refuse a discard of an Evidence original, a RAW-protected original, a document or a text original, and SHALL name the reason at preview and at commit alike.

#### Scenario: Evidence asks to discard
- **WHEN** a capture on the Evidence lane passes `original: discard_after_processing`
- **THEN** validation refuses it and names the reason

### Requirement: Release waits for the outputs of the enabled features

The system SHALL release an original only when the outputs of the enabled features are readable: a transcript for audio and video, OCR text for an image when OCR is on, a preview for an image or video when preview generation is on, CLIP rows when CLIP is on, persisted scene frames when that setting is on, and faces when the owner has consented. Otherwise the original SHALL stay kept with the reason recorded.

#### Scenario: Audio on a default install
- **WHEN** an audio original set to discard has a readable transcript on an install with default engines
- **THEN** release proceeds without waiting for a preview

#### Scenario: Transcription fails
- **WHEN** a video set to discard fails transcription
- **THEN** the original stays kept and the Source names the failed stage

### Requirement: Pending discard changes nothing for readers

Release SHALL write `discard_pending`, with the date and the actor, into a discard marker on the binding. For the undo window, the original SHALL stay present, and every reader SHALL treat it as kept. `originals.keep`, a trash of the Source, or a capture that keeps the same digest SHALL cancel the discard.

#### Scenario: The Source is trashed during the window
- **WHEN** the owner trashes a Source whose original is pending discard
- **THEN** the discard is cancelled and a restore gets the original back

### Requirement: The purge removes only the bytes

After the window, the purge SHALL run inside the media ledger's write exclusion. It SHALL recheck the pins, and SHALL skip a digest that another filing's live binding or a Trash page references. It SHALL set the marker to `discarded` and remove the pool object; on Cloud it SHALL also release the stored version. The binding, the Source and every output SHALL stay unchanged.

#### Scenario: After the purge, with the watcher running
- **WHEN** a pooled video's purge completes while the file watcher runs on an install with no media store, and a full reconcile pass follows
- **THEN** its transcript, CLIP rows, face rows and scene frames are intact, a preview read serves, and its pool object is gone

#### Scenario: A capture holds a pin
- **WHEN** the purge finds a capture pin on the digest
- **THEN** it waits until the pin ends

### Requirement: A read of discarded bytes says so

A read that needs the bytes of a discarded original SHALL return an outcome that leads with the fact that the owner discarded it. The outcome SHALL give the date and list the outputs and replicas that remain. It SHALL state what backups hold, computed from the backup configuration. This outcome SHALL be distinct from `ORIGINAL_UNAVAILABLE`. Export SHALL carry the Source with its `discarded` state and complete. Hydration SHALL refuse.

#### Scenario: An agent asks for the original video
- **WHEN** an agent requests a download of a discarded video
- **THEN** the reply says the owner discarded it on that date and offers the transcript and the preview

### Requirement: A discarded original reads as evicted

A binding whose marker says `discarded` SHALL read as `evicted` whether or not a media store is configured, so that every reader keeps its outputs and fixity never reports it. Hydration SHALL refuse it, and duplicate detection, the store drain, status and the replica workers SHALL treat it as absent. A preview read SHALL serve the held preview without hydration after the usual checks. A capture of the same digest SHALL store the bytes and clear the marker.

#### Scenario: Fixity after a purge
- **WHEN** fixity passes over a discarded original
- **THEN** it records `evicted` and raises no finding

#### Scenario: The same bytes are captured again
- **WHEN** a capture brings the bytes of a discarded original
- **THEN** the capture stores them, the marker clears and the original reads as kept, with no `already_stored` reply

### Requirement: An older release cannot serve a vault with discarded originals

Before the first purge, the system SHALL record a compatibility ID, and a launcher without support for it SHALL refuse to serve the vault.

#### Scenario: A downgrade
- **WHEN** a release that predates this change starts on a vault with a discarded original
- **THEN** the launcher refuses to serve the vault, and no output is deleted

### Requirement: The outputs of a discarded original survive a rebuild

Before the purge, the system SHALL write the original's CLIP vectors, with their vector space, and held preview into a record that backups and exports carry. A rebuild, restore or import SHALL load the vectors when their space matches the index, and re-embed from the kept preview and scene frames only when it differs. Face rows SHALL stay only in the face store and SHALL be re-detected from the kept preview after a restore or import.

#### Scenario: An export restored elsewhere
- **WHEN** a vault holding a discarded photo is exported and restored on another install
- **THEN** image search finds the photo with every carried CLIP row, its preview serves, and its faces are re-detected from the kept preview

### Requirement: The kept-outputs record follows its Source

The record SHALL be an erasure owner. It SHALL stay while its Source is in Trash, and SHALL be deleted when that Trash entry is emptied, on erasure and when the marker clears.

#### Scenario: Erasure
- **WHEN** the owner erases a Source whose original was discarded
- **THEN** erasure deletes its kept-outputs record before it reports complete
