## Why

The merge queue and main's Full runs are serial gates, and flaky tests slow both:

- **Queue.** When a flaky test fails a shard of a queue run, the queue reruns the whole failed job after the run ends. That adds a new runner, its setup and the whole shard to the wait of every pull request behind the batch. A test-level rerun turns a run that failed only on flakes into a first-attempt pass.
- **Full.** A release cut needs a passing Full run, and a flaky test fails a Full run the same way. How often that happens is what the live proof measures.

## What Changes

- On queue, main-push and Full runs, a core or harness test shard runs pytest with `--reruns 1` (pytest-rerunfailures) on the first run attempt. A failed test reruns once, immediately, in the same worker. The shard passes only if it passes then.
- A crash, a timeout that kills a worker, and a failure caused by state that an earlier test left behind and that is still there still fail the shard. The rerun happens in the same worker after the same earlier tests, and `--dist loadfile` keeps a crashed test from moving to another worker.
- A test that passed only on its rerun then runs alone in a new process without reruns. If it fails there, the job fails, so a failure that only a cold process shows is still caught.
- The core and harness jobs of the pull request tier do not rerun the author's tests. The Windows file system job reruns on every event. Run attempt 2 and later rerun nothing, so the queue's whole-job rerun stays as today. A test gets at most four runs on one tree: its run, its rerun and its fresh-process run on attempt 1, and one run on attempt 2.
- Each shard lists in its job summary the tests that passed only on their rerun and any that failed in a new process. The junit keeps a rerun test as a second testcase, so the queue's failure attribution is unchanged.

## Impact

- `pyproject.toml` and `uv.lock`: pytest-rerunfailures joins the dev group, blocked by default in the pytest config; the rerunning shards enable it.
- `.github/workflows/ci.yml`: the core and harness test steps pass `--reruns 1` on non-pull-request first attempts, and a new step reruns each reran test in a new process.
- `tests/ci_reruns.py` (new) records reran tests; `scripts/ci_rerun_check.py` (new) runs them in a new process and writes the job summary.
- `infra/cellctl/uv.lock` records the root package's new dev dependency.
- `software-release` spec: the Full scenario on cases that run exactly once allows the rerun, and two new requirements state the rerun and the new-process run.
- A flake on main that passes its rerun no longer opens the `ci-main-failing` issue. The flake appears only in the run's job summary and junit.
