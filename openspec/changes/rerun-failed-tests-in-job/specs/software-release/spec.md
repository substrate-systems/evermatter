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
- **WHEN** an advisory measurement, such as the retrieval latency measurement, is scheduled or dispatched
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

### Requirement: A core or harness shard reruns a failed test once outside the pull request tier

On a merge queue run, a push to main and a Full run, a core or harness test shard SHALL rerun a failed test once, in the same worker and immediately, on the first run attempt only. The shard SHALL pass only if every failed test passes on its rerun. A worker crash or a test that the session did not run SHALL still fail the shard, so the shards SHALL distribute tests by file. A pull request's core and harness jobs SHALL rerun no test that it adds or changes, and no guard module's test.

#### Scenario: A flaky test passes on its rerun
- **WHEN** a test fails in a core shard of a queue run on run attempt 1 and passes when it runs again
- **THEN** the shard passes

#### Scenario: A failure caused by persisting state fails twice
- **WHEN** a test fails because an earlier test in the same worker left state behind that is still there
- **THEN** its rerun in that worker fails again and the shard fails

#### Scenario: A crashed worker fails the shard
- **WHEN** a worker process exits during a test
- **THEN** the shard fails, including when the remaining tests never ran

#### Scenario: A later attempt and a pull request never rerun
- **WHEN** a test fails on run attempt 2 or later, or in the changed-tests jobs of a pull request
- **THEN** the job fails without a rerun

### Requirement: The Windows file system job reruns a failed test once on every event

The Windows job of the held-filesystem tests SHALL rerun a failed test once, immediately and on the first run attempt only, on every event. This includes a pull request that changes the test, because the workflow names the tests of this job and some of them wait for the runner's disk. The job SHALL pass only if every failed test passes on its rerun and then alone in a new process.

#### Scenario: A slow disk of the Windows runner fails a test once
- **WHEN** a test of the Windows job of the held-filesystem tests fails on run attempt 1 and passes when it runs again
- **THEN** the job goes on to the run in a new process, also on a pull request

### Requirement: A test that passed only on its rerun runs again in a new process

After a shard passes with reruns, each test that passed only on its rerun SHALL run alone in a new process without reruns, and the job SHALL fail if it fails there. The job summary SHALL list the tests that passed there and the tests that failed there.

#### Scenario: A flaky test is listed and the job passes
- **WHEN** a test passes only on its rerun and then passes alone in a new process
- **THEN** the job passes
- **AND** the job summary names the test as passed only on its rerun

#### Scenario: A failure that only a new process shows fails the job
- **WHEN** a test fails on its first call in a worker, passes its rerun in that worker, and fails again alone in a new process
- **THEN** the job fails
- **AND** the job summary names the test as failed in a new process
