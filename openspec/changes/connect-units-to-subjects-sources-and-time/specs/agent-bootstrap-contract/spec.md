## ADDED Requirements

### Requirement: The capture skill teaches how to record a change

The capture skill in the shipped scaffold SHALL teach three outcomes. A change in the world SHALL close the old unit with `until` and add the new unit. A correction SHALL supersede the old unit and keep what was believed. A plan SHALL be recorded as planned. Recording a plan SHALL retire no unit. An uncertain case SHALL be saved as open. The skill text SHALL NOT name a fixed reply line.

#### Scenario: A change in the world closes the old unit

- **WHEN** a person says that a supplier moved its workshop to a new town, and memory holds a unit that gives the old town
- **THEN** the agent closes the old unit with `until` and adds a new unit for the new town
- **AND** the old unit reads as history once its `until` has passed

#### Scenario: A correction keeps what was believed

- **WHEN** a person says that the date recorded for a delivery was wrong
- **THEN** the agent supersedes the old unit with a new unit
- **AND** the old unit stays readable

#### Scenario: A plan retires nothing

- **WHEN** a person says that the workshop will move next spring
- **THEN** the agent records the move as planned
- **AND** the unit that gives the current town is not closed

#### Scenario: An uncertain case is saved as open

- **WHEN** a person says that a supplier may have moved, and the report is a rumour
- **THEN** the agent saves the report as open
- **AND** it closes and supersedes no unit
