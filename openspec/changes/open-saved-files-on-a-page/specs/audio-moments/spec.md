## MODIFIED Requirements

### Requirement: The Excerpt Uses The Existing Download Handle

The audio read SHALL give the agent the excerpt through the authenticated download handle that `download_files` returns. It SHALL be an https link, never inline bytes or a second route. It SHALL mint the claim only for its effective range and file nothing in the vault. Without a handle, the reply SHALL keep the measurement and state the reason that `download_files` gives. The person's link SHALL be the saved-file page at that range. The reply SHALL say that it opens the whole recording.

#### Scenario: A person wants to hear the passage

- **WHEN** an agent asks for audio from 600 to 630 seconds
- **THEN** the reply carries a download handle whose fetch returns FLAC of the effective range
- **AND** the link that the reply offers to the person opens the saved-file page at `10:00 – 10:30`
- **AND** no new page or file appears in the vault

#### Scenario: A grant cannot reach past the cap

- **WHEN** the audio read mints a grant for an excerpt
- **THEN** the grant's range is the read's effective range, at most 60 seconds

#### Scenario: A deployment that cannot mint a handle

- **WHEN** an agent reads audio on a deployment without a signing root
- **THEN** the reply carries the spectrogram and the band energies, and states that the excerpt is unavailable here and why

### Requirement: The Excerpt Grant Comes From The Recorded Identity

The audio read SHALL mint the excerpt claim from the original's recorded SHA-256 and size in its sidecar. Before it mints, it SHALL open the original, compare its size with that record, and decide release from the open file. Minting SHALL NOT stage, copy or re-hash the original. The fetch SHALL verify the held original against that recorded identity before it decodes, as the whole-file download verifies what it serves.

#### Scenario: A mint without a re-hash

- **WHEN** the audio read mints a handle for a large local original, also under a rule by tag
- **THEN** the claim names the sidecar's recorded SHA-256 and size, and the mint reads no bytes of the original

#### Scenario: A changed original

- **WHEN** an excerpt fetch holds an original whose bytes no longer match the recorded identity
- **THEN** the fetch refuses before decoding, as the whole-file download refuses
