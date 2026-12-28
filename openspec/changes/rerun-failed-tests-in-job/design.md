## Context

The merge queue (`scripts/merge_queue.py`) tests queued pull requests together in one serial run of main's push jobs. A first failure reruns the failed jobs; a second failure splits the batch into solo retests. Main's Full runs, the release evidence, have no automatic rerun. In both, flaky core and harness tests fail many first attempts.

## Decisions

### pytest-rerunfailures, in the same worker

`--reruns 1` reruns a failed test immediately, in the worker that ran it, after the same earlier tests. So:

- A failure caused by state that an earlier test left behind fails its rerun too, as long as that state persists. A failing test that cleans the state up itself, in its own teardown, passes its rerun and appears in the flake list.
- A crashed worker fails the shard because the shards distribute tests with `--dist loadfile`. pytest-rerunfailures reschedules a crashed test only where xdist can move it to another worker; under `loadfile` it cannot, so the crash counts as a failure. Under `--dist load` or `worksteal` a crash would pass. `tests/test_ci_reruns.py` reads the distribution mode from ci.yml, so a change of mode fails that test.

A rerun costs the test's own time. Under xdist the plugin also exchanges two messages per test with the controller over a local socket, and Nagle's algorithm holds the second for a delayed ACK on every test. `tests/ci_reruns.py` sets `TCP_NODELAY` on that socket, which removed the per-test wait in a local probe. A whole-job rerun costs a new runner, its setup and the whole shard, after the rest of the run has finished.

This reverses the decision of 2026-11-08 to decline in-job retry. That decision rested on the find-recall-efficiency requirement "Structural Scaling Is The CI Gate" and on fixing causes instead of retrying. The rerun adds no timing threshold, and with the fresh-process check below it keeps the queue's existing rule that a flake fails nothing and a breakage fails twice; it only moves that rule from the job to the test.

### A test that passed only on its rerun runs again in a new process

A whole-job rerun starts a fresh process; the in-worker rerun does not. A test that fails only on its first call in a process, such as a lookup whose cold cache answers wrongly, would pass its warm rerun every time. So a recorder in `tests/ci_reruns.py` writes the node id of each rerun test to a file, and the next step, `scripts/ci_rerun_check.py`, runs each one alone in a new process without reruns. A test that passes there is a flake. One that fails there fails the job, and the queue's whole-job rerun follows as today. The step's name starts with "Run tests" and it writes junit beside the shard's, so the queue attributes its failure to the test id.

### First run attempt only

On attempt 2 and later no test reruns, so the queue's whole-job rerun behaves as today. A test gets at most four runs on one tree, where today it gets two: its run, its rerun and its fresh-process run on attempt 1, and one run on attempt 2. A deterministic breakage fails the shard on its rerun, or the fresh-process check, and then attempt 2.

### Not on pull requests

The pull request tier runs the author's changed tests. A rerun there would hide the author's own flaky test from the author.

The Windows file system job is the exception. Its tests copy and publish stores, and a slow runner disk ends their time limits without a fault in the code. The workflow names its tests one by one, so few pull requests change one of them. An author's own flaky test there shows in the job summary only; the run in a new process still catches a fault that a cold start shows.

### The flake list

`scripts/ci_rerun_check.py` lists in the job summary the tests that passed in a new process, the flakes, and those that failed there. `--rerun-show-tracebacks` keeps each first failure's traceback in the job log. pytest-rerunfailures writes a rerun test as a second junit testcase with no failure, so `merge_queue.junit_failures` is unchanged.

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
- **The plugin opens a socket in every pytest process.** With xdist installed, the plugin starts a listening socket and a thread at configure time, even without `--reruns`. A test that limits its own descriptors then fails. The pytest config blocks the plugin with `-p no:rerunfailures`, and only the rerunning shards enable it with `-p rerunfailures`. The pull request tier, local runs and every child pytest a test starts keep running without it.
- **Socket setting tied to the plugin.** The `TCP_NODELAY` fix reads the plugin's `failures_db.sock`. A plugin release that renames it brings the per-test wait back without failing anything; the pin `<17` and task 2.1's wall-time comparison bound that.
- **Subtests.** A failed subtest from the first attempt stays in the junit as a failure, so the queue would misread a passing shard. No test uses subtests today.
- **Stored durations.** pytest-split's `--store-durations` adds up both runs of a rerun test, so a test that passed only on its rerun in a Full run has a time that is too high until the next Full run. A job with a failed test uploads no times.
- **Reruns add time to a failing shard.** A breakage that fails many tests reruns each of them once, inside the shard's existing session timeout.
