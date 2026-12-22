## ADDED Requirements

### Requirement: A pull request that changes the product runs its likely tests

For a pull request that changes a file under `src/`, CI SHALL run one more core job, on the supported floor Python, that runs the core tests which the change is most likely to break, within a fixed budget of recorded test seconds. The job SHALL run no test module that another job of the pull request runs, and SHALL keep real disk syncs. It is not a core shard, and the merge queue, pushes to main and the Full tier SHALL keep every shard.

#### Scenario: A change breaks a test in another module
- **WHEN** a pull request changes a file under `src/` and breaks a chosen test in a module that it does not change
- **THEN** the likely-tests job fails on the pull request, before the merge queue takes it

#### Scenario: A pull request changes nothing under src
- **WHEN** a pull request changes only tests, documents, scripts or workflows
- **THEN** no likely-tests job runs

### Requirement: A likely test may rerun once on a pull request

The likely-tests job SHALL rerun a failed test once, on the first run attempt only. A test that passed only on its rerun SHALL also pass alone in a new process, or the job SHALL fail. A test that the pull request adds or changes SHALL NOT rerun.

#### Scenario: A flaky likely test
- **WHEN** a chosen test fails on run attempt 1, passes on its rerun and passes alone in a new process
- **THEN** the job passes, and its summary names the test

#### Scenario: The pull request's own test is flaky
- **WHEN** a test that the pull request adds or changes fails in the changed-tests job
- **THEN** that job fails without a rerun
