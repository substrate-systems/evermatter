# Design

## The rules behind the rejected rounds

| Round | Case that failed | Rule | How it holds on every path |
|---|---|---|---|
| 1 | A failing test that turned slow dropped out of the next choice, because the command read times measured on the machine. | The choice is a function of the commit, the change, the budget and CI's times. | The only time source is CI (see "Test times"). Free memory sets the number of workers and nothing else. |
| 1, 2 | `tests/tui/` stopped the run; the worker brief named an option that the command refuses. | Every command that the repository tells someone to run ends in a test result on every platform it names. | Modules that need an extra are never chosen and are refused by name; both ways, the command prints how to run them. When the library that skips disk syncs cannot be built, the tests run with syncs. The brief, the gate and the guides name the command without options. |
| 1 | Short guard tests and small changed modules were dropped when the budget ran out. | Some tests run whatever the budget says: each short guard test, and one case of each edited test. | `choose` adds both sets after the budgeted choice, so no budget rule can remove them. |
| 3 | An edited test was not recognised, because git cuts a long function name and names the wrong function for a decorator. | "Edited" is decided from the syntax tree of the file, not from text that git prints for people. | `edited_tests` maps the changed line numbers to the tests that `ast` finds, function decorators and tests in classes included. |
| 4 | A store test got a longer wait, with a cause that no trace supported. | A test change next to a product fault names the cause that a trace or a log shows, and it does not lengthen a shared wait. | See the next section. |

## Order-sensitive tests

`pytest-split` deals the tests to the queue's shards. One added test module moves many tests to other shards, so a test that passes only beside light neighbours can fail on a pull request that never touched it.

Two store tests failed this way. The logs of the failed queue run and a local trace show the same refusal, "another replica publication is running", after which the publisher waits one publication interval.

- The ownership test shortens that interval for itself, as other tests of the same store do. `_published` keeps its short wait, so every other caller still notices this delay.
- The pack test calls again while the answer says that the install is paused. The product documents that contract, and the helper `finished` exists for it.

The long retry is a store defect. Issue #4237 shows the same refusal on another path. The defect is reported to the owner of the store and gets its own change with its own test. This change does not touch product code.

Alternatives:

- **Fix the retry here.** It changes when a live store publishes, so it needs the review of a store change, and a test tool would wait for it.
- **Retry the queue.** The shards would be dealt the same way and the tests would meet the same neighbours.
- **Freeze the shard assignment.** New tests need a shard, and a frozen list hides order-sensitive tests until it is refreshed.

## Limits that stay

- The choice is a likelihood. The command says that CI and the queue run the rest, and names the changed modules that ran in part.
- An edit to a fixture, a helper, a constant or a class decorator marks no test as edited. The module still runs within its share.
- One case of an edited parametrized test is sure to run, not each case.
- Without disk syncs, a run cannot show a delay that only a slow disk causes. CI keeps its real syncs, and so does a named test in a plain `pytest` run.

## Rejected tools

- `pytest-testmon` needs a coverage run of the whole suite for each new base.
- `libeatmydata` skips syncs in the same way, but needs root to install.

## The pull request job

**Why.** A pull request runs its own tests and the guard modules. A test elsewhere that it breaks fails first in the merge queue, after every shard has run, and takes the other pull requests of the batch out with it. A replay of the choice against past failed batches found a large part of those failures, at a small part of the runner time that the batches cost. The replay is an upper bound, because it counts a flaky test as found.

**What.** The job makes the same choice with a fixed budget, inside the job, so the scope job stays short. A rerun of the job chooses the same tests, unless a Full run published new times in between. It leaves out the changed modules, the guard modules, the harness modules and the modules of the serial timing jobs, which other jobs own. On a pull request, those jobs run the harness modules that it changes and the harness guards; the merge queue runs the other harness modules. A few chosen modules also run in jobs with another purpose, such as the Windows job and the end-to-end jobs. The overlap stays, because leaving those modules out would lose their run on Linux.

An empty choice runs no test and passes.

It uses the shards' rerun flags and their fresh-process check. A pull request should not fail on a flaky test that it did not write, and a failure that repeats still blocks it.

**What an error costs.** A miss costs what it costs today: the queue finds it. A flaky test that fails twice costs a rerun of the job. A test that is already broken on main, or that depends on what runs beside it, fails on every attempt, because a rerun keeps the same merge commit and, without newer times, the same choice. The pull request then waits for the fix on main and a new run. The queue would have stopped it for the same broken test, but not always for an order-sensitive one.

## Test times

**Why.** The choice, the changed-test groups and every shard used to read recorded test times from a committed file. A measured time does not belong in a commit of this repository, so the file could not be refreshed. New tests then had no time, the job took them for cheap, and it ran into its session timeout with no broken test.

**Shards of the repository's suite read no times.** They split by the number of tests. A replay against the times of a Full run gave a shorter slowest shard this way than with the outdated file. Fresh times would split better still, but then all shards of a run need the same copy, also when one job runs again, and two different copies would lose tests without an error. No shard needs that risk to stay inside its session timeout.

The live cluster suite (`cloud-cellctl.yml`) is not part of this. It has few and very long tests, and its own small file, `infra/cellctl/.test_durations.json`, which no job writes. Its shards read the same committed copy, so none can lose a test. An even split put two tests on one cluster that do not run together: the first leaves its admission bindings behind.

**CI keeps the times.** A Full run on `main` merges the times of the test jobs that passed into the last published ones and publishes the result as one artifact, `test-times`. Three readers stay, and each decides alone, so a missing or different copy changes an estimate and never loses a test that must run:

- the first job of a pull request run, for the number of changed-test groups;
- the likely-tests job;
- the local command.

**The fetch** is `recorded_times` in `scripts/refresh_test_durations.py`. It asks GitHub through `gh`, which CI's runners have.

- It takes the newest artifact of a run on `main` whose head repository is this one, because a fork can have a branch and an artifact of the same name.
- It accepts only a file of limited size that maps each test id to a number of seconds from zero to one day.
- It keeps the file in the user's cache folder for a day, because the Full tier runs every night. When a later fetch fails, the old copy stays in use.
- Without any times, it says so in one line, and each test counts as a test without a recorded time. No reader fails for it.
- In CI, the three jobs that fetch hold `actions: read` and `contents: read` and nothing else. The likely-tests job is an entry of the core test matrix, so each entry holds them. GitHub has no permission for a single entry.

The likely-tests job and a local run write the times next to the choice, so each test worker reads the same ones.

**Without times** the cost stays bounded, but it is higher. Each changed test module counts as a full changed-tests group, up to the number of shards, and a local run takes every guard test for a short one. The longest modules get fewer groups than with times, so one worker can carry a long module and come near its session timeout.

**The merge** keeps the last known times of each test function that did not run. A function drops out when its file is gone or when no file under `tests/` defines it. A function that ran keeps only its measured cases, so a removed case drops out.

- **A failed test.** pytest-split adds up a failed attempt and its rerun, so a failing test would get a time that is too high and could leave the choice. A test job therefore uploads its times only after its tests passed. One case remains: a test that failed once and passed on its rerun has a time that is too high until the next Full run.
- **The cost of dropping cases.** When the cases of a function are spread over jobs and one of these jobs failed, the cases of that job have no time until the next Full run.
- **A failed fetch.** The new artifact takes the place of the last one, so the publishing job fails and publishes nothing when it cannot read the last times. It starts a new list only when GitHub answers and there is no usable file: no artifact, or one whose file is damaged or too large.
- **Where a person sees it.** The job is outside the CI gate, so the Full run stays green and GitHub sends no message. The page of the run shows the job "publish the measured test times" as failed, with the reason, and the last artifact stays the newest one.
- **No passed test job.** The job then publishes nothing and passes.
- **Two runs.** Full runs on `main` queue, so two cannot publish at once.
- **Expiry.** An artifact expires after 90 days, which matters only when publishing fails during all that time.

**What this changes in the rule of round 1.** The choice is a function of the commit, the change, the budget and the copy of CI's times. The same commit can choose differently after a new Full run. A time measured on the machine still never steers the choice, and CI publishes no time of a failed test, so a failing test that turned slow stays in it.

**Until a test has a time**, the job charges it more than a local run does, in the plan of the budget and in each module. The job also starts no test after a fixed time, and its summary names the number of tests that it left out.

Alternatives:

- **The CI cache.** It needs no request to the API, but the local command cannot read it, and an evicted entry cannot be rebuilt before the next Full run.
- **Rounded classes in the committed file.** A rounded time is still a measured one.

## Undo

Revert the pull request that added the part. The job can go without the command, and nothing in the merge queue uses either.

Do not revert the part "Test times". A revert brings the committed file back, and without that file the earlier `scripts/ci_change_scope.py` crashes. The safe undo is one line: `recorded_times` in `scripts/refresh_test_durations.py` returns `{}` at once. Every reader then goes on without times. The tests that expect times go in the same commit.
