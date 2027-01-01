## ADDED Requirements

### Requirement: A correction that the person states is its own confirmation

The person's statement that a saved claim, decision or rule no longer holds, together with what holds now, SHALL count as the in-conversation confirmation that `restructure_execution` requires for superseding it. The agent SHALL then supersede it without asking again and SHALL say so. The ceiling of the class SHALL stay confirm-required at every level. The envelope, the skill and its references, and the capture check SHALL say this in the same sense.

#### Scenario: The person corrects a saved claim

- **GIVEN** a saved line says that the studio opens at nine
- **WHEN** the person says "no, the studio opens at ten now"
- **THEN** the agent replaces the line without asking for a second yes
- **AND** its reply says in one line what was replaced

### Requirement: A stated correction covers only the claim that it names

A replacement that the agent concludes from a source or from its own comparison, a merge of two pages or entities, and a deletion SHALL still need a confirmation of their own. When the statement fits more than one saved claim, the agent SHALL ask which one is meant. When the statement gives no new claim, the agent SHALL NOT supersede.

#### Scenario: The agent finds a contradiction

- **GIVEN** a saved line and a source that the person shared for another reason disagree
- **WHEN** the agent notices it
- **THEN** it names the contradiction and asks before it replaces the line

#### Scenario: The statement gives no new claim

- **WHEN** the person says that a saved line is out of date and does not say what holds now
- **THEN** the agent records that the line no longer holds
- **AND** it supersedes nothing

#### Scenario: The statement fits two lines

- **GIVEN** two saved lines fit what the person corrects
- **WHEN** the agent looks for the line to replace
- **THEN** it asks which one is meant
