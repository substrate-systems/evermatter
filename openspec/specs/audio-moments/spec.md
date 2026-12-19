# audio-moments Specification

## Purpose

An agent reads a bounded range of a recording's audio as measurements it can report, and hands the person a link that downloads that range as a lossless file, on a person's own service; a Cloud cell withholds the audio read.

## Requirements

### Requirement: An Audio Read Returns A Bounded Range

`read_media(media="audio", path, start_sec, end_sec)` SHALL read a range of an audio file or of a video's first audio track. A missing `start_sec` SHALL read from 0, and a missing `end_sec` SHALL read to 60 seconds after the start. A range longer than 60 seconds SHALL be cut to its first 60 seconds, and a range past the end SHALL be cut at the end. The reply SHALL report the requested and the effective range. Times SHALL count from the file's start.

#### Scenario: A passage under discussion

- **WHEN** a client asks for `start_sec` 600 and `end_sec` 630 of a recording
- **THEN** the effective range lies within one second of 600 to 630 seconds

#### Scenario: A range above the cap

- **WHEN** a client asks for `start_sec` 0 and `end_sec` 300
- **THEN** the read covers the first 60 seconds and reports the effective range

#### Scenario: A file with no audio

- **WHEN** a client asks for audio from a video without an audio track
- **THEN** the call fails with `NO_AUDIO_TRACK`

### Requirement: The Audio Read Is Withheld On Cloud

A Cloud cell SHALL withhold the audio read and its excerpt fetch, as it withholds other actions it cannot run. The audio read decodes in the serving process, and a Cloud cell has no audio engine to select.

#### Scenario: Audio on a Cloud cell

- **WHEN** a client asks a Cloud cell for an audio read
- **THEN** the call is withheld with the reason the cell gives for other withheld actions

### Requirement: The Audio Read Applies The Video Read's Checks

The audio read and its mint SHALL apply the vault confinement and access checks of the video read and the frame release gate, which needs full release. A file the gate withholds SHALL refuse as `NOT_FOUND`. A file whose extraction kind is not `audio` or `video` SHALL fail with `NOT_AUDIO`. Invalid ranges SHALL fail with `BAD_RANGE`. A caller who cannot read the file's original SHALL get no audio.

#### Scenario: A page instead of a recording

- **WHEN** a client asks for audio from a Markdown page
- **THEN** the call fails with `NOT_AUDIO`

#### Scenario: A withheld original

- **WHEN** a caller whose access does not cover a file's original asks for its audio
- **THEN** the call refuses as `NOT_FOUND`, and returns no audio or measurement

### Requirement: An Audio Read Never Restores An Evicted Original Inside The Request

The audio read and the fetch of its excerpt SHALL restore an evicted original as the local video read does: the checks that need no transfer first, then the background restore in the serving process and `MEDIA_RESTORING` in 2 seconds or less. A second read during the restore SHALL never get `STORE_BUSY`.

If a restore would register a new canonical Source copy on a read-only vault, the read SHALL instead answer `MEDIA_RESTORE_READ_ONLY` without starting a restore.

#### Scenario: A read needs a new canonical Source copy

- **WHEN** the caller can read the original but its restore needs new custody on a read-only vault
- **THEN** the read reports the read-only restriction and starts no transfer

#### Scenario: An evicted recording

- **WHEN** a client asks for audio from a recording whose original is evicted and eligible for restore
- **THEN** the call answers `MEDIA_RESTORING` in 2 seconds or less, names the call to retry, and carries the estimate

### Requirement: The Audio Read Returns A Spectrogram

The audio read SHALL return one PNG spectrogram of the effective range. It SHALL have a linear frequency axis from 0 to the Nyquist frequency, time across, level in dBFS on a fixed scale, and labelled axes in kHz and seconds. Its longest edge SHALL be at most 1,024 pixels.

#### Scenario: An agent that cannot hear

- **WHEN** an agent in a chat app asks for the high-frequency content of a passage
- **THEN** the reply carries a spectrogram image whose frequency axis reaches the file's Nyquist frequency

### Requirement: The Audio Read Returns Band Energies And Levels

The audio read SHALL return the RMS level in dBFS of each one-third-octave band, for each channel, over the effective range. The bands SHALL use the base-10 nominal centres of IEC 61260-1 from 20 Hz to 20 kHz, cut at the Nyquist frequency. The read SHALL also return each channel's peak and RMS level. It SHALL name no instrument, genre or quality grade.

#### Scenario: A file sampled at 32 kHz

- **WHEN** a client reads a range of a file sampled at 32 kHz
- **THEN** the band energies stop at the last band below 16 kHz

### Requirement: The Audio Read States Whether Its Codec Is Lossy

The audio read SHALL name the codec, the sample rate and the channel count. It SHALL report `lossy` as `true`, `false` or `unknown` from the decoder's codec descriptor. When `lossy` is `true`, the reply SHALL state that the measurement cannot settle what the recording held near its band edge. When it is `false`, the reply SHALL state that a lossless file can still hold audio that was lossy earlier.

#### Scenario: A video's compressed soundtrack

- **WHEN** a client reads the audio of a video whose soundtrack uses a lossy codec
- **THEN** the reply reports `lossy: true` and states that the measurement cannot settle content near the band edge

### Requirement: The Excerpt Uses The Existing Download Handle

The audio read SHALL hand the excerpt back through the authenticated download handle that `download_files` returns, as an https link, never as inline bytes, with no new handle shape and no second download route. The read SHALL mint the handle's claim only for its effective range. The read SHALL file nothing in the vault. When the deployment cannot mint a handle, the reply SHALL keep the measurement and state why the excerpt is unavailable, with the reason that `download_files` gives.

#### Scenario: A person wants to hear the passage

- **WHEN** an agent asks for audio from 600 to 630 seconds
- **THEN** the reply carries a download handle whose fetch returns FLAC of the effective range
- **AND** no new page or file appears in the vault

#### Scenario: A grant cannot reach past the cap

- **WHEN** the audio read mints a grant for an excerpt
- **THEN** the grant's range is the read's effective range, at most 60 seconds

#### Scenario: A deployment that cannot mint a handle

- **WHEN** an agent reads audio on a deployment without a signing root
- **THEN** the reply carries the spectrogram and the band energies, and states that the excerpt is unavailable here and why

### Requirement: The Excerpt Grant Comes From The Recorded Identity

The audio read SHALL mint the excerpt claim from the original's recorded SHA-256 and size in its sidecar. Minting SHALL NOT stage, hold or re-hash the original. The fetch SHALL verify the held original against that recorded identity before it decodes, as the whole-file download verifies what it serves.

#### Scenario: A mint without a re-hash

- **WHEN** the audio read mints a handle for a large local original
- **THEN** the claim names the sidecar's recorded SHA-256 and size, and the mint reads no bytes of the original

#### Scenario: A changed original

- **WHEN** an excerpt fetch holds an original whose bytes no longer match the recorded identity
- **THEN** the fetch refuses before decoding, as the whole-file download refuses

### Requirement: An Excerpt Fetch Takes The Download Slot Without Waiting

A fetch of an excerpt handle SHALL take the download route's slot without blocking. A busy slot SHALL answer HTTP 503 with the code `EXCERPT_BUSY` and a `Retry-After` header. A restoring original SHALL answer HTTP 503 with the code `MEDIA_RESTORING`, its estimate and a `Retry-After` header. Neither SHALL become `ORIGINAL_UNAVAILABLE`.

If a read-only vault must defer a restore to avoid creating a canonical Source copy, an authorised fetch SHALL answer HTTP 409 with `MEDIA_RESTORE_READ_ONLY`.

#### Scenario: The vault cannot restore the excerpt in read-only mode

- **WHEN** an authorised fetch needs a new canonical Source copy on a read-only vault
- **THEN** the response gives the read-only reason without a retry timer

#### Scenario: Two excerpt fetches at once

- **WHEN** a second excerpt fetch arrives while the download slots are taken
- **THEN** it answers HTTP 503 with `EXCERPT_BUSY` and a `Retry-After` header at once

#### Scenario: A link opened while the original is restoring

- **WHEN** a person opens an excerpt link while its original is being restored
- **THEN** the fetch answers HTTP 503 with `MEDIA_RESTORING` and a `Retry-After` header, not `ORIGINAL_UNAVAILABLE`

### Requirement: The Download Claim Takes An Optional Time Range

The download handle's signed claim SHALL gain one optional key beside `artifact`: `range`, a time range of the named original. The `artifact` descriptor SHALL keep its fixed key set. A fetch of a claim with a range SHALL decode that range and stream it as FLAC. A claim with no range names the whole original. The claim check SHALL accept `range` and SHALL keep refusing any other key that it does not expect.

#### Scenario: A whole-original download after this change

- **WHEN** a client calls `download_files` for a stored original
- **THEN** the handle's claim holds no range, and its fetch returns the whole original as before

#### Scenario: A claim with an unexpected key

- **WHEN** a fetch presents a validly signed claim that holds a key the check does not expect
- **THEN** the service refuses the claim, as it does today

### Requirement: A Ranged Claim Fails Closed Everywhere

The claim check SHALL refuse a `range` that is not two finite numbers with the start at or above 0, the end after the start, and a length at or below the excerpt cap. A route that consumes the claim and does not serve ranges SHALL refuse a ranged claim, never serve the whole original. The range fetch SHALL answer with type `audio/flac` and a file name made of the original's stem and the effective range.

#### Scenario: A ranged claim at the whole-file route

- **WHEN** a ranged claim reaches a transfer route that serves whole originals only
- **THEN** the route refuses the claim, and no bytes of the original are sent

#### Scenario: A range above the cap

- **WHEN** a validly signed claim holds a range longer than the excerpt cap
- **THEN** the claim check refuses it

### Requirement: An Audio Hit Opens At Its Moment

An audio search hit SHALL get a `read_media` audio move. When the hit carries `transcript_match_at`, the move SHALL hold a window of 15 seconds each side of that time, starting no earlier than 0, by the same rule as a video hit. A hit without a matched time SHALL keep the call without a range.

#### Scenario: A matched line in a podcast episode

- **WHEN** a search returns an audio hit with `transcript_match_at` 12:30
- **THEN** the next action calls `read_media` for audio with `start_sec` 735 and `end_sec` 765

### Requirement: Audio Reads Soft-Fail Without Media Dependencies

Without the media extra, the audio read SHALL fail with `AUDIO_DEPS_MISSING` and name the missing package. The video and image reads SHALL be unchanged.

#### Scenario: A lean install

- **WHEN** a client asks for audio on a server installed without the media extra
- **THEN** the call fails with `AUDIO_DEPS_MISSING` naming the missing package
