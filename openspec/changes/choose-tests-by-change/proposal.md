# Choose tests by change

## Why

A local `pytest` run waits for the disk syncs of many small stores, so people and agents either run the whole suite, which overloads a shared machine, or only the changed test modules, which miss the tests elsewhere that the change breaks. Those tests then fail first in the merge queue and stop a whole batch.

The first version of the command went through four rejected review rounds. Each round fixed one case. This change states the rules behind those cases, so that the command is checked against rules.

## What Changes

- One local command, `scripts/test_change.py`, runs the tests that a change is most likely to break, within a time budget and without waiting for disk syncs.
- The worker gate, the release steps and the agent instructions use that command in place of a local run of the whole suite.
- Two store tests that depend on what runs beside them wait for the right event.
- A later pull request uses the same choice for one more job on a pull request. It brings its own spec delta, because today's contract says that a pull request run reruns no test.

## Capabilities

### New Capabilities

- `change-scoped-tests`: how the local command chooses tests, what it always runs, and what it says about the rest.

### Modified Capabilities

None. CI, the merge queue and the Full tier keep their contract.

## Impact

`scripts/test_change.py`, `scripts/codex_task.sh`, `AGENTS.md`, `docs/release.md`, `docs/agent-guidance/workers.md` and tests. No product code.
