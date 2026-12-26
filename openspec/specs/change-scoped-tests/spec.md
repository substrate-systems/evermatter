# change-scoped-tests Specification

## Purpose

Run the tests that a source change is likely to break before the change merges, on a pull request and on a contributor's machine, within a fixed cost, and choose them with the test times that CI measured.

## Requirements

### Requirement: One local command runs the tests that a change is likely to break

The repository SHALL provide one command that compares the working tree with the merge base of `main`, chooses tests for that change within a time budget, and runs them. The choice SHALL depend only on the commit, the change, the budget and its copy of CI's test times. It SHALL NOT depend on times measured on the machine, on free memory or on the result of an earlier run.

#### Scenario: The same change gives the same choice
- **WHEN** the command runs twice for the same commit, change, budget and copy of CI's test times, on machines with different free memory
- **THEN** it chooses the same tests both times

#### Scenario: A test that turned slow stays in the choice
- **WHEN** a chosen test fails and takes far longer than its recorded time
- **THEN** the next run for the same change chooses it again

#### Scenario: CI's test times cannot be fetched
- **WHEN** the machine has no network or no signed-in `gh`, or CI has published no times
- **THEN** the command uses the last copy that it fetched, or else counts each test as one without a recorded time
- **AND** it says so in one line and runs the chosen tests

### Requirement: The budget never drops an edited test or a short guard test

A local run without named tests SHALL include at least one case of each test under `tests/`, except in a module that needs an extra, whose function the change adds or edits, and every short test of the declared guard modules, whatever the budget says. It SHALL decide which tests are edited from the changed lines and the syntax tree of the test file.

#### Scenario: An edited test costs more than the budget
- **WHEN** a change edits one test whose recorded time is over the module's share of the budget
- **THEN** the command runs one case of that test

#### Scenario: Only a decorator changes
- **WHEN** a change edits only the parameter list above a test
- **THEN** the command treats that test as edited, and not the function above it

### Requirement: The command says what it left out

The command SHALL state that CI and the merge queue run the remaining tests, and SHALL name the changed test modules that it chose, with the command that runs them in full. It SHALL NOT choose a module that needs an extra outside the default environment, SHALL refuse such a module when it is named, and SHALL print the command for it in both cases, also when the change touches its code.

#### Scenario: A change touches the terminal interface
- **WHEN** a change edits a file under `src/evermatter/tui/`
- **THEN** the run chooses no module under `tests/tui/`, and prints the command that runs them

### Requirement: The command skips disk syncs only locally

The command SHALL let tests run without waiting for disk syncs, and SHALL still run them, with syncs, where the machine cannot build the preload library. CI and the merge queue SHALL keep real disk syncs.

#### Scenario: The preload library cannot be built
- **WHEN** the machine has no C compiler, the build fails or the cache folder cannot be written
- **THEN** it says so and runs the chosen tests with disk syncs
