## ADDED Requirements

### Requirement: A recall cut by the budget keeps the context it already checked

When the call deadline stops the final egress guard's recheck of task context, recall SHALL serve the items whose check already passed, checking selected methods before leads in rank order, and SHALL withhold only the rest with a budget reason. A deadline SHALL NOT set a method reset on any path. A version change, missing record or failed admission SHALL still withhold the whole block.

#### Scenario: The deadline arrives during the guard

- **WHEN** the guard has checked the selected method and two of four leads when the call deadline arrives
- **THEN** the reply serves the method and those two leads, reports the rest as cut by the budget, and does not reset held methods

#### Scenario: A source changed under the guard

- **WHEN** the guard finds a lead's source version changed
- **THEN** the whole task-context block is withheld as before

### Requirement: A cut recall names its follow-up call

When the request budget cut task context, positions or topic profiles, `next_action` SHALL be `task_refresh` unless a warming index or a method reset outranks it, or the recall found no lead and kept nothing earlier: then it SHALL point at `search_memory`. A `task_refresh` SHALL name the cut blocks and up to three resolved subjects and give a `trigger: task_refresh` call focused on them. A cut refresh SHALL point at `search_memory`, and a character-allowance cut SHALL NOT give `task_refresh`.

#### Scenario: Task context was cut

- **WHEN** the budget skipped task context on a turn that resolved one person
- **THEN** `next_action.state` is `task_refresh`, it names task context and that person, and its arguments repeat the turn with that person as the focus

#### Scenario: A refresh is cut again

- **WHEN** a `trigger: task_refresh` call is itself cut by the budget
- **THEN** `next_action` points at `search_memory`, not at another refresh

#### Scenario: A reset outranks the refresh

- **WHEN** the budget cut task context and a held method changed
- **THEN** `next_action.state` is `method_reset`

### Requirement: Positions follow task context

Recall SHALL build positions directly after task context and before topic profiles and the skills catalogue.

#### Scenario: Profiles run out of time

- **WHEN** topic profiles exhaust the request budget
- **THEN** positions were already built and are served
