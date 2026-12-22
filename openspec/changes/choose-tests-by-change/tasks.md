## 1. The local command

- [x] 1.1 Add `scripts/test_change.py` with the choice, the sync preload and the bounded workers, and `tests/test_test_change.py` with tests for the choice rules in the design
- [x] 1.2 Use the command in `scripts/codex_task.sh`, `AGENTS.md`, `docs/release.md` and `docs/agent-guidance/workers.md`
- [x] 1.3 Make the two order-sensitive store tests wait for the right event, without a longer shared wait

## 2. The pull request check

- [x] 2.1 Add the spec delta for the extra job: which pull requests get it, what it runs, and that its tests, unlike the pull request's own tests, may rerun once with the fresh-process check
- [x] 2.2 Add the job to `.github/workflows/ci.yml` with the same choice, real disk syncs and a fixed budget
- [ ] 2.3 After the merge, confirm on the first pull request that changes `src/` that the job ran the chosen tests, and no changed, guard, harness or serial timing module
