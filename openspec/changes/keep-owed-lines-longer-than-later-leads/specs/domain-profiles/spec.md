# Domain Profiles Specification

## ADDED Requirements

### Requirement: A cut reply frames the profiles shortly

In a default connector reply that does not fit as released, the `about` of a profiles block that holds lines SHALL take a short form of at most 240 characters. It SHALL say the four things that every framing says, and that an offered line is saved only in a later turn and never when declined. It MAY say less than the long form and SHALL NOT contradict it. The packet, full detail and a default reply that fits SHALL carry the long form. In them each line stays an admitted `{ref, text}`.

#### Scenario: A cut reply carries the short framing

- **WHEN** a default reply is too long and holds the `atlas` profile with lines
- **THEN** `domain_profiles.about` holds the short form, ahead of the profiles
- **AND** the profile's label is as released, and its lines have the short form of "A cut reply words the owed lines shortly"

#### Scenario: The hook gets the long framing

- **WHEN** a hook receives a packet whose connector reply would be cut
- **THEN** the block's `about` is the long form, and each line keeps its own `ref` and `text`
