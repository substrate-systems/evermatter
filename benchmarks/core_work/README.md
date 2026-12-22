# Core work gate

This gate fails a pull request that makes a core command do more work, or makes its work grow with the vault. It counts work instead of time, because a hosted runner is too noisy to time a small change.

The contract is `openspec/changes/keep-core-commands-under-their-bar`. The cases are those of the scoreboard in `benchmarks/read_conformance`.

## What it counts

| Part | Count |
|---|---|
| Python | function starts, calls and jumps (`sys.monitoring`), on the event loop, the request workers and the threads that they start |
| SQLite below Python | the query plan of each statement: a new walk of a whole table fails |
| Read engine | instructions under Callgrind, SQLite included, for each case that the engine serves |

Each case runs on a vault of 500 pages and on one of 2,000. A count is settled when 5 of at most 12 calls lie within 0.5%. Only a call with the reply of a normal call counts. The product's clocks run 20 times slower during a counted call, so that a slow count does not meet a time budget. The gate counts a doubtful case up to three more times, each time in a new process, and keeps the lowest settled count. When the base still has no settled count, the verdict says that it checked only the limits. The product's caches hold what the cases before left there, so a count can differ between two processes of one revision.

The gate does not see these:
- slower native code below Python, for example in numpy, at the same number of calls;
- a table walk that the base already had, when the table grows;
- extra work in fewer than 8 of 12 calls;
- the four `file` cases, because the core never serves a file vault.

## When it fails

Each failure names the case, the counts and what to do. Doing less work is the first choice.

| Result | What the pull request body needs |
|---|---|
| 2% to 10% more work, under the ceiling | `Core work: <reason>` |
| More than 10%, over the ceiling, or a new table walk | the owner's approval |
| Raised limits in `ceilings.json` | the owner's approval |
| A removed case | `Core work approval: <case> removed <YYYY-MM-DD>`, after the owner's approval |
| Growth over the bound, or a count that does not repeat | a fix |

The owner's approval is one line for each case. The ceiling is the new `large` value in `ceilings.json`:

```text
Core work approval: read-title 90000 2026-01-31
```

After an edit of the body, run only the job `core work` again. It reads the body as it is then.

## Run it

Use Python 3.13. Other versions count differently, and the ceilings are for 3.13.

```bash
export PYTHONPATH=benchmarks
python -m core_work.gate count --base ../base-checkout --head . --work ../core-work --report report.json
python -m core_work.gate judge --report report.json --body-file body.md
```

`--work` must not exist yet. Run the gate from the base checkout to judge as CI does.

## Set the ceilings

`arm` sets each ceiling 10% above the count at the report's head, and each growth bound 5% above its growth. The piece that finishes a command arms its cases again:

```bash
python -m core_work.gate arm --report report.json --only read-title read-path
```
