## ADDED Requirements

### Requirement: A pull request that changes the product runs its likely tests

For a pull request that changes a file under `src/`, CI SHALL run one more core job, on the supported floor Python, that runs the core tests which the change is most likely to break, within a fixed budget of recorded test seconds. It is not a core shard, and the merge queue, pushes to main and the Full tier SHALL keep every shard.

#### Scenario: A change breaks a test in another module
- **WHEN** a pull request changes a file under `src/` and breaks a chosen test in a module that it does not change
- **THEN** the likely-tests job fails on the pull request, before the merge queue takes it

#### Scenario: A pull request changes nothing under src
- **WHEN** a pull request changes only tests, documents, scripts or workflows
- **THEN** no likely-tests job runs

### Requirement: The likely-tests job leaves out the modules that other test jobs own

The likely-tests job SHALL run no module that the pull request changes, no guard module, no harness module and no module that a serial timing job owns. It SHALL keep real disk syncs. A module that also runs in a job with another purpose, such as the Windows job, MAY run in both.

#### Scenario: A likely module is a guard module
- **WHEN** the change is tied to a guard module
- **THEN** the likely-tests job leaves it out, because the changed-tests jobs run it

#### Scenario: The choice is empty
- **WHEN** no core test outside those modules is tied to the change
- **THEN** the job runs no test and passes

### Requirement: The likely-tests job never fails for lack of time

The likely-tests job SHALL start no test after a fixed time limit that leaves the running tests room to end before the session timeout. It SHALL report each test that it leaves out this way as skipped, with the reason. A test without a recorded time SHALL count against the budget at more than a local run charges for it.

#### Scenario: The chosen tests are slower than their recorded times
- **WHEN** the time limit passes while chosen tests still wait to start
- **THEN** the job skips them, and passes when no test that ran has failed

### Requirement: CI keeps the measured test times

A Full run on `main` SHALL publish the merged times of its test jobs as one artifact, also when a test failed. No commit SHALL add or refresh a measured test time. No shard of the tests under `tests/` SHALL split them by recorded times. A reader SHALL take the times only from a run on `main` whose head repository is this one.

#### Scenario: The times cannot be fetched
- **WHEN** a CI run finds no published times
- **THEN** each test still runs in exactly one shard, and the likely-tests job charges every test as one without a recorded time

#### Scenario: A shard of the Full run did not finish
- **WHEN** a Full run on `main` publishes times without those of one shard
- **THEN** the tests of that shard keep their last known times

### Requirement: A likely test may rerun once on a pull request

The likely-tests job SHALL rerun a failed test once, on the first run attempt only. A test that passed only on its rerun SHALL also pass alone in a new process, or the job SHALL fail. A test that the pull request adds or changes SHALL NOT rerun.

#### Scenario: A flaky likely test
- **WHEN** a chosen test fails on run attempt 1, passes on its rerun and passes alone in a new process
- **THEN** the job passes, and its summary names the test

#### Scenario: The pull request's own test is flaky
- **WHEN** a test that the pull request adds or changes fails in the changed-tests job
- **THEN** that job fails without a rerun
