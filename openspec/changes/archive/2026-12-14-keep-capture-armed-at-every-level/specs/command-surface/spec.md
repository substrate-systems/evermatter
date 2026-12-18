## ADDED Requirements

### Requirement: The settings view shows what follows involvement

`memory_settings` SHALL show, for each setting that the involvement level can derive, whether it follows involvement or was set by the person. It SHALL list what each involvement choice changes for the settings that follow it, read from the per-level contract and the envelope rather than restated.

#### Scenario: The cascade is visible
- **WHEN** an agent calls `memory_settings` with no arguments and the person never set saving without asking
- **THEN** saving without asking reports that it follows involvement
- **AND** each involvement choice lists what it changes for capture, suggestions and narration

#### Scenario: A setting the person set is not claimed by involvement
- **WHEN** the person set link suggestions to a value of their own
- **THEN** link suggestions reports that it is the person's own setting
- **AND** the involvement choices no longer list an effect on link suggestions

#### Scenario: Reset returns a setting to following involvement
- **WHEN** an agent resets saving without asking after the person had set it
- **THEN** the next show reports that it follows involvement again
