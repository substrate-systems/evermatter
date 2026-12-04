## ADDED Requirements

### Requirement: One permanent set holds every production-failure replay

The incident runner's case files SHALL be the only home of a real-model replay case for a production failure. A case SHALL NOT be removed or held out. A case that no longer reproduces SHALL stay in the set and keep running. A held-out case used while iterating on a fix SHALL move into the set and never move back.

#### Scenario: A new production failure gets one case

- **WHEN** an agent misbehaves with Evermatter in real use and the failure is replayed
- **THEN** its case is added to the incident runner's case files, and no other suite or external folder holds a second copy

#### Scenario: A held-out case used while iterating joins the set

- **WHEN** a held-out case is run on a candidate and a base arm while a fix is still changing
- **THEN** the case is rewritten, admitted and added to the set, and is no longer used as held-out

### Requirement: Every case has a committed admission line

The admission record SHALL key on the case digest: one line of kind regression, open or legacy per admitted digest, and a fix PR adds a `fix` line for the same digest. A line records the arms' commits, client class, model, repeats and per-arm counts, and a non-legacy line also its run id and `results.jsonl` SHA-256. Lines with a dirty counted arm are refused. The runner refuses a case whose digest has no line, except an admission run, which writes it.

#### Scenario: A changed case needs a new admission

- **WHEN** a case's turns, seed or checks change after it was admitted
- **THEN** its digest changes, and the runner refuses it until a new admission line names the new digest

#### Scenario: A second state line for one digest is refused

- **WHEN** an author appends a new regression, open or legacy line for a digest that already has one
- **THEN** loading the record fails, so the case keeps one current state

#### Scenario: A fix PR shows its replays

- **WHEN** a PR fixes a production failure that has a case
- **THEN** the PR's diff adds the admission line that records the case's counts on the arm without the fix and on the fix arm

#### Scenario: A fix line replays its admission line's run

- **WHEN** a fix line names a model or client that differs from its admission line's
- **THEN** the record refuses the line, and a fix run refuses that model or client before any session starts

### Requirement: Cases are admitted on the current product

A case SHALL be admitted from three repeats on the current product: a `regression` line when it passes on at least two, an `open` line when it fails on at least two, and nothing when two or more units are unknown. A fix PR's line SHALL record the open case failing on at least two of three repeats without the fix and passing on at least two with it. Results on the version live at the incident are notes, not a gate. An existing case SHALL get a legacy line that names the commit that added it.

#### Scenario: A passing case becomes a regression guard

- **WHEN** a case passes on at least two of three repeats on the current product
- **THEN** it is admitted as `regression`, and a change that breaks it later fails its line
- **AND** the line records the current state only: it does not show that the case reproduced the incident

#### Scenario: An open case flips with its fix

- **WHEN** a case fails on at least two of three repeats on the current product, and a fix PR later shows it failing without the fix and passing with it
- **THEN** it is admitted as `open`, and the PR adds a `fix` line for the same digest
- **AND** the fix line is evidence at three repeats, not proof: a fix line with only two of three on either arm is close, and a decision that rests on it reruns the case with more repeats

#### Scenario: A general-question guard is an ordinary regression case

- **WHEN** a case checks that a general question gets no memory lookup and passes on the current product
- **THEN** it is admitted as `regression` like any other case

### Requirement: Cases are fresh rewrites that keep only the mechanism

Each case file SHALL carry an `incident` line with the failure's date and its mechanism in neutral words. A lane that never saw the original turns SHALL write each case from the mechanism alone. A case SHALL NOT paraphrase a real turn or keep a real person's life facts under new names.

#### Scenario: Private details stay out

- **WHEN** a case is written from a real incident
- **THEN** its people, places, numbers and life facts are invented, its turns are not paraphrases of the real ones, and the link to the private incident record lives only in the operator's vault

### Requirement: The runner plays the client class a failure happened on

The incident runner SHALL offer the two skills-only client classes: the uploaded core skill, and the plugin's skills without hooks. In both, the server serves no instructions over either transport, the tools are deferred behind a tool search, and the served surface is claude.ai. A skills-only session SHALL get no project `CLAUDE.md` and no learning instruction. A case names its client class; a case that names none runs on the `claude` actor.

#### Scenario: A claude.ai incident replays on its own client class

- **WHEN** a case from a claude.ai conversation runs on the uploaded-skill client class over HTTP
- **THEN** the agent sees the core skill and a deferred tool list, no server instructions, and the claude.ai surface, with no project `CLAUDE.md` in its working directory

### Requirement: Checks read what was surfaced, when, and what changed

A case SHALL require that a named page is surfaced by a read during a named turn, on any turn up to it, or before the first write; that a named turn's reads surface no knowledge-base-relative path or id of a page, nor id of a row, of the unit's vault; that named pages change, stay unchanged or are created; and that a named turn calls a named tool or door operation.

#### Scenario: A recall that misses the page fails

- **WHEN** a case requires a named page before turn 3's answer and the agent's only read on turn 3 returns other pages
- **THEN** the check fails, although a read happened

#### Scenario: A lookup on an earlier turn does not count

- **WHEN** a case requires a read on turn 3 and the agent reads only on turn 1
- **THEN** the turn 3 check fails

#### Scenario: A read on an earlier turn counts for a by-turn check

- **WHEN** a case requires a named page by turn 3 and the agent's only read surfaces it on turn 1
- **THEN** the check passes, and the same read would fail a turn-3 check

#### Scenario: Reading instructions never fails a no-read turn

- **WHEN** a turn's only read is `read_instructions`, whose result names no page or row of the vault
- **THEN** a no-read check on that turn passes

### Requirement: A case declares its retrieval condition

A case that needs semantic search SHALL declare it, and without the declaration the server serves none. The case digest SHALL cover that declaration.

#### Scenario: A semantic-search case builds its index

- **WHEN** a case declares that the server serves semantic search
- **THEN** the unit's server serves it and changing the declaration changes the case digest

### Requirement: Tool classes, refusals and answers are read without word lists

A check SHALL read whether a call reads or writes from the arm: the `readOnlyHint` annotation of the tool, or the effect of the door operation that the call names, and whether a call was refused from the error code in its result. Answer content SHALL be judged by the blind judge against the case's reference. No check that this change adds or ports SHALL match tool names from a hand-kept list, or refusal or answer text against words.

#### Scenario: A recall counts as a read

- **WHEN** a case requires a read on a turn and the agent calls only `recall_context` on that turn
- **THEN** the check counts the call as a read, and its result is searched for the named page

#### Scenario: A renamed read tool still counts

- **WHEN** an arm renames a read tool and a case requires a read on a turn
- **THEN** a call to the renamed tool satisfies the check

#### Scenario: A refused call is read from its code

- **WHEN** a call returns an error code for an unexpected argument
- **THEN** the run records the call as refused, whatever words the result's message uses

### Requirement: A case can seed a whole vault

A case SHALL be able to name a seed directory in the case folder as well as inline seed notes. The case digest SHALL cover its seed directory.

#### Scenario: Editing a seed changes the digest

- **WHEN** one file of a case's seed directory changes
- **THEN** the case digest changes and the case needs a new admission line
