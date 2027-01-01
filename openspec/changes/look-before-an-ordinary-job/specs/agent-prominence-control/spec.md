## ADDED Requirements

### Requirement: Recall is asked for before an ordinary job
The server instructions, and the recall text of the `balanced` and `maximal` contracts, SHALL ask the agent to recall before it does a job for the person, however ordinary, because the person may have said how they want it done. At `light` and `off` no job SHALL need a recall that the level does not already ask for. The instructions and the `balanced` text SHALL ask for none before a general question.

#### Scenario: An ordinary job
- **WHEN** a person asks for a job that names nothing from their life or work, such as labels for six jars, in a client without hooks
- **THEN** the server instructions tell the agent to recall before it does the job

#### Scenario: A general question
- **WHEN** a person asks what a word means
- **THEN** the server instructions ask for no recall
