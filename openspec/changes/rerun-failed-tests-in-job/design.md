## Context

The merge queue (`scripts/merge_queue.py`) tests queued pull requests together in one serial run of main's push jobs. A first failure reruns the failed jobs; a second failure splits the batch into solo retests. Main's Full runs, the release evidence, have no automatic rerun. In both, flaky core and harness tests fail many first attempts.

## Decisions

### pytest-rerunfailures, in the same worker

`--reruns 1` reruns a failed test immediately, in the worker that ran it, after the same earlier tests. So:

- A failure caused by state that an earlier test left behind fails its rerun too, as long as that state persists. A failing test that cleans the state up itself, in its own teardown, passes its rerun and appears in the flake list.
- A crashed worker fails the shard because the shards distribute tests with `--dist loadfile`. pytest-rerunfailures reschedules a crashed test only where xdist can move it to another worker; under `loadfile` it cannot, so the crash counts as a failure. Under `--dist load` or `worksteal` a crash would pass. `tests/test_ci_reruns.py` reads the distribution mode from ci.yml, so a change of mode fails that test.

A rerun costs the test's own time. A whole-job rerun costs a new runner, its setup and the whole shard, after the rest of the run has finished.

This reverses the decision of 2026-11-08 to decline in-job retry. That decision rested on the find-recall-efficiency requirement "Structural Scaling Is The CI Gate" and on fixing causes instead of retrying. The rerun adds no timing threshold, and it keeps the queue's existing rule that a flake fails nothing and a breakage fails twice; it only moves that rule from the job to the test.

### First run attempt only

On attempt 2 and later no test reruns, so the queue's whole-job rerun behaves as today. A test gets at most three runs on one tree, where today it gets two. A deterministic breakage fails all three.

### Not on pull requests

The pull request tier runs the author's changed tests. A rerun there would hide the author's own flaky test from the author.

### The flake list

pytest-rerunfailures writes a rerun test as a second junit testcase. Only the final one can carry a failure, so `merge_queue.junit_failures` is unchanged. `scripts/ci_reran_tests.py` lists in the job summary each test whose last testcase passed after an earlier one; a test that failed both times is a failure, not a flake, and is not listed. The first attempt's traceback is kept in neither the log nor the junit.

No tracking issue collects them. A flake on main that passes its rerun therefore stops opening the `ci-main-failing` issue, and the job summary and the junit artifact (kept 7 days) are where it shows.

## Alternatives considered

### A wrapper that reruns the failed node ids after the session

Built first, and rejected after review. It passed a shard whose worker crashed: the one crashed id passed on its own, and the tests the crash skipped never ran. It also passed an order-dependent failure, because a bare id reruns without its earlier tests. And it needed a hand-kept list of output options to strip.

### GitHub's native merge queue

The repository is now organisation-owned, where GitHub's merge queue is available. It builds several groups in parallel, which removes the serial gate, and it would retire the homemade controller. It has two gaps:

- It has no red-main hold.
- It ejects a pull request on any failed check.

This change narrows the second gap. Whether to switch depends on the flake rate after this change, so a switch is a later change, and that change must also replace the red-main hold.

### A larger batch

A failed batch retests each member alone. So at today's failure rate a larger batch does not lower the runs per pull request, and this change leaves the batch size alone.

## Risks

- **A flake can hide longer.** It shows only in the job summary and the junit.
- **Stored durations.** pytest-split's `--store-durations` and `scripts/refresh_test_durations.py from-junit` add up both runs of a rerun test, so a refresh taken from a run with a rerun commits that test's doubled time.
- **Reruns add time to a failing shard.** A breakage that fails many tests reruns each of them once, inside the shard's existing session timeout.
