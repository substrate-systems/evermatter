## 1. Rerun a failed test once in queue, main and Full shards

- [x] 1.1 Add pytest-rerunfailures to the dev dependency group and lock it
- [x] 1.2 Pass `--reruns 1` in the core and harness test steps of `.github/workflows/ci.yml` on non-pull-request events and run attempt 1, record reran tests with `tests/ci_reruns.py`, and run each one again in a new process with `scripts/ci_rerun_check.py`
- [x] 1.3 Add `tests/test_ci_reruns.py`, which runs real pytest with the shard's xdist flags: a flake passes; a failure caused by persisting state and a worker crash fail the shard; a failure that only a new process shows fails the fresh-process check
- [x] 1.4 Do the same in the Windows job of the held-filesystem tests, on every event, and run the cases of 1.3 with that job's own flags

## 2. Prove it live

- [ ] 2.1 Over the first 10 queue runs and 5 main Full runs after the merge, count first-attempt job failures, rerun tests and verdicts, and compare them with the same counts for the week before the merge. Compare core and harness shard wall time against the same baseline. If a test appears in the rerun list on every later run of the same code, treat it as a breakage that the rerun hides, and fix it or revert this change
