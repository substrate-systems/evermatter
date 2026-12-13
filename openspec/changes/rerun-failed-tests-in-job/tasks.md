## 1. Rerun a failed test once in queue, main and Full shards

- [x] 1.1 Add pytest-rerunfailures to the dev dependency group and lock it
- [x] 1.2 Pass `--reruns 1` in the core and harness test steps of `.github/workflows/ci.yml` on non-pull-request events and run attempt 1, and list reran tests in the job summary with `scripts/ci_reran_tests.py`
- [x] 1.3 Add `tests/test_ci_reruns.py`, which runs real pytest with the shard's xdist flags: a flake passes; a failure caused by persisting state and a worker crash still fail

## 2. Prove it live

- [ ] 2.1 Over the first 10 queue runs and 5 main Full runs after the merge, count first-attempt job failures, rerun tests and verdicts, and compare them with the same counts for the week before the merge. If a test appears in the rerun list on every later run of the same code, treat it as a breakage that the rerun hides, and fix it or revert this change
