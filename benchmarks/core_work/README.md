# Core work gate

This gate fails a pull request that makes a core command do more work, or makes its work grow with the vault. It compares the head of the pull request with its base and with the last release. It counts work instead of time, because a hosted runner is too noisy to time a small change.

The contract is `openspec/changes/keep-core-commands-under-their-bar`. The cases are those of the scoreboard in `benchmarks/read_conformance`.

## What it counts

| Part | Count |
|---|---|
| Python | function starts, calls and jumps (`sys.monitoring`), on the event loop, the request workers and the threads that they start |
| SQLite below Python | the query plan of each statement: a new walk of a whole table fails |
| Read engine | instructions under Callgrind, SQLite included, for each case that the engine serves |

Each case runs on a vault of 500 pages and on one of 2,000. A count is settled when 5 of at most 12 calls lie within 0.5%. Only a call with the reply of a normal call counts. The product's clocks run 20 times slower during a counted call, so that a slow count does not meet a time budget. The gate counts a doubtful case up to three more times, each time in a new process, and keeps the lowest settled count. When the base still has no settled count, the verdict says that nothing compared the head with it. The product's caches hold what the cases before left there, so a count can differ between two processes of one revision.

The name of an engine's case ends in `:engine`. The engine declines page reads on a flat vault for now. So its cases also run on a nested vault with the same pages and rows as the `open` vault, and their names end in `:engine-nested`. The verdict names each kind of case that the engine does not serve. The gate builds the engine only for a change under `native/` or `benchmarks/read_conformance/`.

The gate does not see these:
- the work that Python does around an engine's answer;
- slower native code below Python, for example in numpy, at the same number of calls;
- a table walk that the base already had, when the table grows;
- extra work in fewer than 8 of 12 calls;
- the four `file` cases, because the core never serves a file vault.

## What it compares

Each run counts the base and the head. The counts of the last release come from the CI cache, under the release's commit and this folder's version. A push to `main` fills the cache. A run that finds it empty counts the release itself, with vaults that the release builds. The same code does slightly different work on two vaults that were built apart, so the limit over the release is wider than the limit over the base.

No count is in a file of the repository, in the public log or in the report. They name the case and a ratio.

The checker and the cases come from the base, so that a pull request cannot change what judges it. Only `asker.py` comes from the revision that it asks, because the request changes together with the engine. A review of a change to `asker.py` must check that it still asks as the product does.

A release that this checker cannot count gives a warning, and the head is then compared with the base only.

## When it fails

Each failure names the case, the ratio and what to do. Doing less work is the first choice.

| Result | What the pull request body needs |
|---|---|
| 2% to 10% more work than the base | `Core work: <reason>` |
| More than 10% more, or a new table walk | the owner's approval |
| More than 20% more work than the last release, when this pull request adds more than 1% | the owner's approval |
| More than 5% more work on the large vault, and 5% more than on the small one | the owner's approval |
| A removed case, or one that the engine no longer serves | `Core work approval: <case> removed <YYYY-MM-DD>`, after the owner's approval |
| A count that does not repeat | a fix |

The owner's approval is one line for each case. It names the most work that the owner allows, over the base and over the last release. The failure prints the line to ask for:

```text
Core work approval: read-title 1.25x 2026-01-31
```

After an edit of the body, run only the job `core work` again. It reads the body as it is then.

A merge queue run reads the bodies of all its pull requests. It asks for no reason, because each of them stated its own.

## Run it

Use Python 3.13. Other versions count differently.

```bash
export PYTHONPATH=benchmarks
python -m core_work.gate count --base ../base-checkout --head . --release ../release-checkout \
  --release-counts ../release.json --work ../core-work --report report.json
python -m core_work.gate judge --report report.json --body-file body.md
```

`--work` must not exist yet. The gate writes `release.json` when it is missing, and reads it the next time. It holds counts, so do not commit it. Leave `--release` out to compare with the base only. Add `--base-engine` and `--head-engine` to count the engine. Run the gate from the base checkout to judge as CI does.
