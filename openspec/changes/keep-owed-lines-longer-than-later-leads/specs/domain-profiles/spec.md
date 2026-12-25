# Domain Profiles Specification

## ADDED Requirements

### Requirement: A cut reply frames the profiles shortly

In a default connector reply that does not fit as released, the `about` of a profiles block that holds lines SHALL take a short form of at most 240 characters. The short form SHALL say the four things that every framing says, and that a new line is saved only after the person's yes, and nothing else. The packet, full detail and a default reply that fits SHALL carry the long form.

#### Scenario: A cut reply carries the short framing

- **WHEN** a default reply is too long and holds the `atlas` profile with lines
- **THEN** `domain_profiles.about` holds the short form, ahead of the profiles
- **AND** the profile's lines, label and references are as released

#### Scenario: The hook gets the long framing

- **WHEN** a hook receives a packet whose connector reply would be cut
- **THEN** the block's `about` is the long form
