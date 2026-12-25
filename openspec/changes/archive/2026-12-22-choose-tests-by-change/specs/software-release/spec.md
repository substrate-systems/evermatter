## MODIFIED Requirements

### Requirement: Pull requests run the partial tier and Full evidence comes from main

CI SHALL run, for each pull request, draft or ready, the partial-tier jobs other than the core and harness shards, and the test modules that the pull request adds or changes together with a fixed, declared set of repository-wide guard modules: core modules on the supported floor Python (`requires-python`) and the newest supported runtime, and harness modules on the floor. A docs-only pull request SHALL run no guard module. A pull request SHALL run no core or harness shard. Every push to main SHALL run every core and harness shard on the floor Python. A failure that only the shards on main or the Full tier catch SHALL be fixed forward on main, and a failing required gate on a push to main SHALL open or update one tracking issue that a later passing gate closes. Full coverage, with both supported Python runtimes and the specialized Full jobs, SHALL run on schedule and manual dispatch on main or a release cut; CI SHALL refuse a Full dispatch on any other branch and SHALL supply release evidence. Docs-only narrowing SHALL apply to every non-release pull request. The release PR SHALL retain targeted metadata and integration checks backed by source evidence. A reconciliation PR, which the cut controller opens from the same repository against `main`, SHALL run no test job only while merging it onto its base gives exactly the controller's projection of the accepted release origin for its source; code from the base SHALL check this, and any other content SHALL fail the required gate. Advisory measurements SHALL run outside the workflow whose completion release evidence requires.

#### Scenario: A pull request is opened or updated
- **WHEN** a source PR, draft or ready, that is not docs-only, is opened, reopened or updated
- **THEN** its partial-tier jobs other than the core and harness shards run, and no Full-only job runs
- **AND** the core test modules that it adds or changes run on the supported floor Python and the newest supported runtime, and its harness test modules run on the floor
- **AND** its run issues no Full receipt

#### Scenario: A pull request that changes no test still runs the guard modules
- **WHEN** a source PR that is not docs-only changes no test module
- **THEN** the declared guard modules run, core ones on the supported floor Python and the newest supported runtime
- **AND** a docs-only PR runs no guard module

#### Scenario: A failing main run is tracked
- **WHEN** the required gate fails on a push to main
- **THEN** one open issue labelled `ci-main-failing` names the run and the commit, and a repeat failure comments on it instead of opening another
- **AND** a later push run whose gate passes closes it

#### Scenario: A push to main runs every partial shard
- **WHEN** a commit is pushed to main
- **THEN** every core and harness shard runs on the supported floor Python
- **AND** a failure that only these shards or the Full tier catch is fixed forward on main

#### Scenario: Full runs only on schedule and dispatch
- **WHEN** CI runs for a schedule, or a manual dispatch on main or a release cut
- **THEN** the Full tier runs both supported Python runtimes and every specialized Full job against the checked-out commit
- **AND** its receipt claims Full only after every required Full dependency succeeds

#### Scenario: A feature branch cannot dispatch Full
- **WHEN** someone dispatches CI's Full tier on a branch other than main or a release cut
- **THEN** the first job fails with a message that names the allowed branches
- **AND** no Full job runs and no receipt is issued

#### Scenario: Long jobs keep their cases
- **WHEN** CI divides long-running Full work over several jobs
- **THEN** every collected case runs exactly once, apart from the single rerun of a failed case and the new-process run of a test that passed only on that rerun, which the rerun requirements allow, and the receipt retains observed timing, including queue time

#### Scenario: Paired sampling spans runners
- **WHEN** CI partitions paired recall cases across runners
- **THEN** each case retains both arms and every repeat on one runner with its original arm order
- **AND** aggregation verifies complete case coverage and common source, runtime, encoder, and corpus provenance before comparing the whole series once
- **AND** raw fragments carry no statistical verdict and no shard confidence intervals are averaged

#### Scenario: A package download uses its allowance
- **WHEN** package acquisition approaches its bounded allowance during CI setup
- **THEN** local installation retains a separate allowance and does not download packages
- **AND** a failed acquisition prevents installation while a failed installation stops without automatic replay

#### Scenario: Advisory measurements run outside release evidence
- **WHEN** an advisory measurement, such as the MCP read latency comparison, is scheduled or dispatched
- **THEN** it runs in its own workflow, nightly and on request
- **AND** the Full run completes, and its receipt is issued, without waiting for it

#### Scenario: A reconciliation PR carries only the controller's projection
- **WHEN** a reconciliation PR opens against `main`, including a repair that adds no origin or a branch updated from `main`
- **THEN** merging its head onto the base gives the tree the controller projects for that source's accepted origin
- **AND** its test jobs do not run, while metadata, package and integration checks do

#### Scenario: A reconciliation-named PR carries other content
- **WHEN** a PR on a reconciliation branch changes anything the controller's projection does not produce
- **THEN** the release evidence check fails the required gate and the change must land through an ordinary PR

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

A Full run on `main` SHALL merge the times of the test jobs that passed into the last published ones and publish the result as one artifact. It SHALL publish nothing when it cannot read the last ones. No commit SHALL add or refresh a measured test time. No shard of the tests under `tests/` SHALL split them by recorded times. A reader SHALL take the times only from a run on `main` whose head repository is this one.

#### Scenario: The times cannot be fetched
- **WHEN** a CI run finds no published times
- **THEN** each test still runs in exactly one shard, and the likely-tests job charges every test as one without a recorded time
- **AND** no job fails for it

#### Scenario: A fork or another branch publishes times
- **WHEN** a run of a fork, or of a branch other than `main`, uploads an artifact with the same name
- **THEN** no reader takes it

#### Scenario: The published file is damaged
- **WHEN** the file is too large, or is not a list of test ids with times from zero to one day
- **THEN** a reader goes on as if no times were published
- **AND** the next Full run on `main` starts a new list

#### Scenario: The publishing job cannot read the last times
- **WHEN** GitHub does not answer the request of the publishing job for the last times
- **THEN** that job fails and publishes nothing, so the last artifact stays in use

#### Scenario: A shard of the Full run did not pass
- **WHEN** a test fails in one shard of a Full run on `main`, or the shard does not finish
- **THEN** a test function that no other job measured keeps its last known times
- **AND** a function that another job measured keeps only the cases measured there
- **AND** a test whose function no longer exists loses its time

#### Scenario: A parameter case is removed
- **WHEN** a Full run on `main` measures at least one case of a test function
- **THEN** the cases of that function that no job measured lose their times

### Requirement: A likely test may rerun once on a pull request

The likely-tests job SHALL rerun a failed test once, on the first run attempt only. A test that passed only on its rerun SHALL also pass alone in a new process, or the job SHALL fail. A test that the pull request adds or changes SHALL NOT rerun.

#### Scenario: A flaky likely test
- **WHEN** a chosen test fails on run attempt 1, passes on its rerun and passes alone in a new process
- **THEN** the job passes, and its summary names the test

#### Scenario: The pull request's own test is flaky
- **WHEN** a test that the pull request adds or changes fails in the changed-tests job
- **THEN** that job fails without a rerun
