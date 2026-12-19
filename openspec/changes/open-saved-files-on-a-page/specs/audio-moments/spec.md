## MODIFIED Requirements

### Requirement: The Excerpt Uses The Existing Download Handle

The audio read SHALL give the agent the excerpt through the authenticated download handle of `download_files`: an https link, never inline bytes or a second route. It SHALL mint the claim only for its effective range and file nothing in the vault. Without a handle, the reply SHALL keep the measurement and state the reason. When the recording has a saved-file page, the person's link SHALL be that page at the range. The reply SHALL then say that it opens the whole recording.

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
