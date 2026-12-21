# Listening history scale probe

A dev-only instrument for the connected listening collection. It times the collection's four common questions at
100,000 plays and counts what an hourly scheduled refresh writes. It is not shipped and not part of CI.

The probe runs on Linux only. It invents every artist, album, track and play. It uses the test suite's local
provider origin with the shipped paging and overlap, and the shipped query deadlines.

## What it does

1. It invents five years of plays: a few hundred artists of uneven popularity, each played across a span of its own,
   in album sessions of a few tracks.
2. It connects the collection with a scheduled refresh every hour. The provider holds the newest three days.
3. It imports the whole history through the export preset, one archive member per month.
4. It asks each question several times under a uniform release:
   - the last play of a popular, a middling and a rare artist, timed together as one answer (`where` on the artist
     index, newest first);
   - the top 10 artists of the last 30 days (`artist_daily` rollup);
   - albums with ten or more plays and none in the last year (`release_weekly` rollup over the whole history);
   - plays per year by artist (`artist_weekly` rollup, summed per year).
5. It runs scheduled cycles an hour apart: first with no new play, then with one new play each. Before each kind it
   waits until the vault's copy of the store holds the last commit. After each cycle it waits until no import job
   runs and no collection view waits to be installed.
6. It adds a governance scope that names one play and a rule for the owner's own audience, so the release varies by
   row, and asks each question again. A refusal is recorded as its error code.

## Run it

1. Check memory first: `harness resources admit --allowance 2`.
2. Run it from the repository root:
   `LISTENING_SCALE_OUT=$SCRATCH/scale.json PYTHONPATH=tests uv run pytest -p conftest benchmarks/listening_history_scale/probe.py -q -p no:cacheprovider --timeout 10800`
3. Read `$SCRATCH/scale.json`.

`LISTENING_SCALE_PLAYS`, `LISTENING_SCALE_ARTISTS`, `LISTENING_SCALE_CYCLES` and `LISTENING_SCALE_REPEATS` change the
size. The defaults are 100,000 plays, 300 artists, 100 cycles of each kind and 5 repeats.

## Read the result

- `uniform.<question>.median` and `.slowest`: seconds per answer, read pages included. `passes` is true when the
  median is at most 1 second. Each answer's `plan` names the strategy; a rollup plan means the rollup served it.
- `mixed.<question>`: the same without a uniform release. It has no pass bar. `refused` names the error code that
  stopped it.
- `quiet_cycles` and `one_listen_cycles`: the files created and changed, and the bytes they grew by, under the vault
  (`vault`) and under its external state (`state`). They also hold the import jobs started (`jobs`), the store commits
  (`commits`) and the bytes this process wrote (`process_written_bytes`). A quiet cycle should create and change no
  file under the vault and start no job. `run_seconds` is how long each scheduled run took, and
  `idle_after_seconds` how long the store stayed busy after it; `unsettled` counts cycles that did not go idle.
  `replica_wait_before` is the wait for the vault's copy before the cycles, and `started_behind_replica` counts
  cycles that started while that copy lacked the last commit. `outcomes` counts each run's outcome, with the error
  code of a refused run, and `failed_cycles` names the first and last five cycles whose run did not succeed.
  `kept_per_run` counts how many runs kept each number of new plays, and `rows_added` is how many rows the collection
  gained over the cycles. `import_running_seconds` is the part of the busy time in
  which an import job still ran; the rest is collection views waiting to be installed.
- `sweep`: the first refreshes after the import look for plays that two apps reported across the imported range,
  within a time budget per refresh. Each refresh saves the range still to look at for the next one. `sweep.runs`
  counts the runs that began or ended with a range waiting, and `first` and `last` show the saved range before and
  after them. `run_seconds_after_sweep` times only the runs after the last of those.
- `import.idle_after`: how long the store stayed busy installing views after the import finished. A question asked in
  that time can queue behind the work.

Compare a change with its base on the same host, at the same size.
