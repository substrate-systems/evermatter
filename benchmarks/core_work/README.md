# Core work gate

This gate fails a pull request that makes a core command do more work, or makes its work grow with the vault. It compares the head of the pull request with its base and with a fixed older commit, the anchor. It counts work instead of time, because a hosted runner is too noisy to time a small change.

The contract is `openspec/changes/keep-core-commands-under-their-bar`. The cases are those of the scoreboard in `benchmarks/read_conformance`.

## What it counts

| Part | Count |
|---|---|
| Python | function starts, calls and jumps (`sys.monitoring`), for the whole call and for each function, on the event loop, the request workers and the threads that they start |
| SQLite below Python | the query plan of each statement, and how often it walks a whole table |
| Read engine | instructions under Callgrind, SQLite included, for each case that the engine serves |

Each case runs on a vault of 500 pages and on one of 2,000. A count is settled when 5 of at most 12 calls lie within 0.5%. Only a call with the reply of a normal call counts. The product's clocks run 20 times slower during a counted call, so that a slow count does not meet a time budget. The gate counts a doubtful case up to three more times, each time in a new process, and keeps the lowest settled count. When the base still has no settled count, the verdict says that nothing compared the head with it. The product's caches hold what the cases before left there, so a count can differ between two processes of one revision.

The name of an engine's case ends in `:engine`. The engine declines page reads on a flat vault for now. So its cases also run on a nested vault with the same pages and rows as the `open` vault, and their names end in `:engine-nested`. The verdict names each kind of case that the engine does not serve. The gate builds the engine only for a change under `native/` or `benchmarks/read_conformance/`.

The gate does not see these:
- for the engine, which function does the work: a new pass over the pages shows only in the engine's total;
- a pass of less than half a step for each page, a pass inside one native call, and a range search in SQLite that returns every page;
- a pass over the rows of a collection, because the two vaults hold the same number of rows;
- a new pass that comes with the removal of as much work for each page elsewhere in the same case;
- the work that Python does around an engine's answer;
- slower native code below Python, for example in numpy, at the same number of calls;
- work on the store's own thread and in background passes, so a read that moves there looks like a gain;
- an index that the head drops from the schema, or other changes to what a save stores: the base builds the vaults for both;
- a table walk that the base already had, when the table grows;
- extra work in fewer than 8 of 12 calls;
- a case that the pull request adds, because the base has no count of it;
- the four `file` cases, because the core never serves a file vault.

## What it compares

Each run counts the base and the head, on the same vaults. The counts of the anchor come from the CI cache, under its commit and the version of this folder and of the cases. A push to `main` fills the cache. A run that finds it empty counts the anchor itself, with vaults that the anchor builds. The same code does slightly different work on two vaults that were built apart, so the limit over the anchor is wider than the limit over the base.

No count is in a file of the repository, in the public log or in the report. They name the case and a ratio.

The checker and the cases come from the base, so that a pull request cannot change what judges it. Only `asker.py` comes from the revision that it asks, because the request changes together with the engine. A review of a change to `asker.py` must check that it still asks as the product does.

## The anchor

The anchor does not move with a release, so many small rises cannot add up. The file `anchor.txt` in this folder names its commit. While the file names none, the anchor is the oldest release that holds this check. Before that release there is no anchor, and each run says so.

Change the file when a case has no count at the anchor, or when the owner accepted a new level of work. Write one full commit id below the comments. The gate then counts the old and the new anchor. The change is free when no case does more than 0.5% more work at the new one. Otherwise it needs the owner's approval, and the failure prints the line. The two anchors have their own vaults, so a small difference is common.

- **An anchor that cannot be counted fails the check.** Run the job again. If it fails again, name another commit in the file, with the owner's approval. A new anchor that cannot be counted always fails.
- **A case that the anchor cannot bound**, because it has no settled count there, may not add more than 0.5% to its base without the owner's approval. Each run lists these cases.
- **A base that is already above the limit** got there by an approval. A pull request may then add up to 0.5%. Each run names the case and its ratio, until the file names a newer commit.
- **Do not move this folder without a commit in the file.** The oldest release that holds the check would be a new one.

## When it fails

Each failure names the case, the ratio and what to do. Doing less work is the first choice.

| Result | What the pull request body needs |
|---|---|
| 2% to 10% more work than the base | `Core work: <reason>` |
| More than 10% more work than the base | approval of a ratio, `1.25x` |
| More than 20% more work than the anchor, when this pull request adds to it | approval of a ratio |
| More than 5% more work on the large vault, and 5% more than on the small one | approval of `growth` |
| A function that takes at least half a step more for each page than at the base | approval of `pass:<file>:<function>` |
| More walks of a whole table than at the base | approval of `walk:<table>` |
| A count that repeats at the base and not at the head, after up to three more counts | a fix, or approval of `unsteady` |
| A removed case, or one that the engine no longer serves | approval of `removed` |
| An anchor that cannot be counted, or a new one that gives a case more room | approval of the anchor's commit, for the case `anchor` |

The owner's approval is one line for each thing that it allows, and it allows nothing else. So a ratio does not cover a new table walk. The failure prints the line to ask for:

```text
Core work approval: read-title 1.25x 2026-01-31
Core work approval: read-title walk:pages.sqlite:pages 2026-01-31
Core work approval: anchor 0123456789ab 2026-01-31
```

The ratio is the most work that the owner allows, over the base and over the anchor.

A function that was only moved or renamed does not fail. The gate adds up what all functions of the case do for each page, and that sum must rise too.

After an edit of the body, run only the job `core work` again. It reads the body as it is then.

A merge queue run reads the bodies of all its pull requests. It asks for no reason, because each of them stated its own.

## Run it

Use Python 3.13. Other versions count differently.

```bash
export PYTHONPATH=benchmarks
commit=$(python -m core_work.gate anchor HEAD)  # needs the tags
python -m core_work.gate count --base ../base-checkout --head . --anchor ../anchor-checkout --anchor-commit "$commit" \
  --anchor-counts ../anchor.json --work ../core-work --report report.json
python -m core_work.gate judge --report report.json --body-file body.md
```

`--work` must not exist yet. The gate writes `anchor.json` when it is missing, and reads it the next time. It holds counts, so do not commit it. Leave out `--anchor` and `--anchor-commit` to compare with the base only. Add `--base-engine` and `--head-engine` to count the engine. Run the gate from the base checkout to judge as CI does.
