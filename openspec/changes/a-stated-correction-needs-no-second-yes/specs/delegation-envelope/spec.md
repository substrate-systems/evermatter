## ADDED Requirements

### Requirement: A correction that the person states is its own confirmation

The person's statement that a saved claim, decision or rule is wrong or no longer holds, together with what holds now, SHALL count as the in-conversation confirmation that `restructure_execution` requires for superseding it. The served texts SHALL then tell the agent to replace it without asking again, and to say so, when the effective `proactive_capture` disposition is `silent`; to offer it in one line at `advisory`; and to wait for a request at `off`.

#### Scenario: The person corrects a saved claim

- **GIVEN** `proactive_capture` is `silent`, and a saved line says that the studio opens at nine
- **WHEN** the person says "no, the studio opens at ten now"
- **THEN** the agent replaces the line without asking for a second yes
- **AND** its reply says in one line what was replaced

#### Scenario: A new decision replaces a saved one

- **GIVEN** `proactive_capture` is `silent`, and a saved decision says "we use A for the labels"
- **WHEN** the person says "we use B for the labels now"
- **THEN** the agent replaces the saved decision without asking for a second yes

### Requirement: The served texts agree on a stated correction

The envelope, the skill and its references SHALL say in the same sense when a stated correction replaces a line, and the capture check SHALL name it for a saved line. The ceiling of the class SHALL stay confirm-required at every level.

#### Scenario: Two texts are read side by side

- **WHEN** an agent reads the envelope and a reference on corrections
- **THEN** neither asks for a second yes where the other asks for none

### Requirement: A stated correction covers only the claim that it names

A replacement that the agent concludes from a source or from its own comparison, a merge of two pages or entities, and a deletion SHALL still need a confirmation of their own. When the statement fits more than one saved claim, or reports what another person says, the texts SHALL tell the agent to ask. They SHALL tell it to supersede nothing when the statement gives no new claim, or is a doubt or a supposition. A hypothesis or finding that a test refuted keeps its verdict and active standing.

#### Scenario: A doubt or a supposition

- **WHEN** the person says "I am not sure that is still right", or "what if it opened at ten"
- **THEN** the agent replaces nothing

#### Scenario: A hypothesis that a test refuted

- **WHEN** the person says that a test showed a saved hypothesis to be false, and what the cause was
- **THEN** the hypothesis keeps its place with the verdict, and the cause is saved beside it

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
