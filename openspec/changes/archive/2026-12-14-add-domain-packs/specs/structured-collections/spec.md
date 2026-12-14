## ADDED Requirements

### Requirement: A switched-off skill is no capture method

When a collection's declared `capture.method` resolves to a skill page whose status switches it off, the system SHALL treat the method as resolving to nothing. One resolution SHALL hold this check for every caller: the Records write advisory, subject records and inspection. The task context SHALL serve no method item for it. Setting a live status SHALL restore the method on the next route.

#### Scenario: A disabled pack's skill leaves capture routing
- **WHEN** a collection's capture method names a skill page whose status class is `retired`, and a write routes to that collection
- **THEN** the write advisory names the collection and no method

#### Scenario: Subject records name no switched-off method
- **WHEN** a subject's records come from that collection
- **THEN** the subject records answer names no capture method for it

#### Scenario: A live status restores the method
- **WHEN** the skill page's status returns to one whose class is `live`
- **THEN** the next write routed to the collection names the skill as its method

### Requirement: Inspection says when a capture method is switched off

Inspection SHALL report `CAPTURE_METHOD_UNAVAILABLE` for a collection whose declared method is a switched-off skill. For a caller who may read the page, the finding's reason SHALL say that the skill is switched off. A missing page and a page withheld from the caller SHALL keep one shared reason, so no answer shows that a withheld page exists.

#### Scenario: The owner learns why the method is missing
- **WHEN** the owner inspects a collection whose capture method is a switched-off skill
- **THEN** inspection reports `CAPTURE_METHOD_UNAVAILABLE` with a reason that says the skill is switched off

#### Scenario: A withheld method stays indistinguishable from a missing one
- **WHEN** a caller who may not read the switched-off skill page inspects the collection
- **THEN** the finding's reason is the one shared by a missing page and a withheld page
