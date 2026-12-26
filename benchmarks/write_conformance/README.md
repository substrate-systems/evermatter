# Write-path conformance

This package judges a candidate core's saves against Python's saves. It serves the same public save commands to two
twins of one vault, one through Python and one through the candidate, and after every call it compares what the two
stores hold and what the two replies say. No save switches to a new core while this run shows a difference in it.

The candidates are Python itself, the doctored cores, `planned` and `served`. `planned` is the core's transaction,
which commits the plans that Python made. `served` is the engine as a door will use it: its own plan, commit, derived
rows and answer. Python against Python must show zero differences: until it does, the oracle is wrong, not the core.

## Run it on the fixture vaults

```
PYTHONPATH=benchmarks uv run python -m write_conformance --out <new dir>
PYTHONPATH=benchmarks uv run python -m write_conformance --candidate doctored --out <new dir>
EVERMATTER_SAVE_TEST_BINARY=<the engine's test binary> \
  PYTHONPATH=benchmarks uv run python -m write_conformance --candidate planned --out <new dir>
EVERMATTER_READ_ENGINE_BINARY=<evermatter-read> \
  PYTHONPATH=benchmarks uv run python -m write_conformance --candidate served --command add_observation --out <new dir>
```

`cargo test --no-run` builds and names the engine's test binary. `planned.py` says which plans it can hand over. Python
commits the others, and the run prints how many commits each made and why.

A `served` run prints the same count, with the engine's name for each save that it left to Python. Python makes such a
save in both twins, so the two always agree and the step says nothing about the engine. The report counts it as
`uncompared`, with the engine's reason and the step's name, and so it counts a step that only reads. Only a save that
the engine made can be `matched`. A case of which Python made every save compares nothing, so it has to say why
(`Case.python`, and `python_in` when that holds in one layout alone) and the report lists it. The run fails when such a case
says nothing, and when a case that says so is served after all. A difference counts whoever made the step. The reason `deadline` is the machine's: the
engine gives a save back when its commit would hold the store too long, so take a release build and a quiet machine.

A save of the engine carries only a part of the advice that Python gives with a save, so the reference answers with
that part too and marks the rest as Python marks advice that ran out of time (`served.advise_as_the_engine`). The
report names each block that was left out and its steps, neither as equal nor as different. What the advice stores is
compared: Python's whole advice still runs, so a question that it records as asked is a difference when the engine's
save records none. The reminder that Python gives with the first save after half an hour without one is compared too: the
run puts such a pause before each case, and one after every five steps of it. Before each save the run also reads the
parts of the state that a door keeps, and fails when one of them is older than the vault (`evermatter.save_state`).

A new vault keeps its pages at its root, and an older one in a folder inside, which changes how a page is named and
linked. A run therefore builds and judges each fixture in both layouts, at the same time, and prints one line for each.
`--layout root` or `--layout nested` runs one. A core that made no commit in a layout fails the run.

`--command add_observation` runs the cases of one command, and `--case <id>` one case. The report is
`<dir>/conformance.md` (also printed) and `conformance.json`. The exit code is 0 when no step differs, 1 when one does
or when the reference itself is at fault, and 2 when the run could not be made.

The vaults are the invented ones of `read_conformance`. `cases.py` holds the saves, each followed by the reads that see
it. Every step says what Python must answer, so a case that tests nothing fails the run.

## Run long histories

```
EVERMATTER_READ_ENGINE_BINARY=<a release build of evermatter-read> \
  PYTHONPATH=benchmarks uv run python -m write_conformance --history 1 --history 2 --steps 200 --candidate served --out <new dir>
```

A case is short. A history is some two hundred saves in a row on one vault, so it shows a fault that needs a long life:
state that the route kept too long, a page with fifty remarks, a name that was used, freed and used again. `histories.py`
draws it from the seed: every ported command, saves that only Python makes, refusals, and a second writer who commits
inside one save of eight and as often between two. A command that is newly ported gets an entry in its deck of kinds, and
from then on each seed draws another history: compare runs of a seed only where the deck is the same. The generator keeps a small model of the vault, so each step says what
Python must answer, and the history ends, red, at the first step that a twin answers otherwise. A shorter history is the beginning of a longer one.

Every save and its reply are judged as a step of a case is, by the same declared differences. After every tenth save both
twins also answer a few reads and searches, and the report counts these ten saves as one comparison.

The report (`histories.md`, also printed, and `histories.json`) says for each seed and layout who made the saves, what the
core handed back and why, and how many comparisons were made and differed. For the first difference it gives the ten saves
around it and the command that repeats it with the fewest saves. Later differences may follow from the first. The steps in
the form of the case board are in `conformance.md`.

Without any difference the run still fails when it says little: the core made less than half of the saves that ported
commands asked for, or none for one of these commands, or none into which a second writer came, or the run ended before
its last comparison. A short history can fail for that reason alone. The product's own daily audit judges the core's saves
at the end, and a save that it calls into question fails the run too, named by its number, also where both twins are
equal. The exit codes are those of the board.

Python against Python must show no difference first (`--candidate python`). `--candidate doctored` runs two faulty cores
through the history, one that leaves out a row of an index from the hundredth save on and one that loses the second
writer's change, and fails unless each is named in the right window. It needs more than a hundred `--steps`.

## What makes two twins comparable

- Both start from the same bytes at the same path, one after the other.
- `sources.py` stops the clock and moves it one second per call. It also gives each random draw a value that depends
  only on the step, the place in the product that draws it, and its number there.
- `order.py` fixes the order of a save's own work: commit, derived rows, reply, files. Python itself leaves it open,
  and its reply depends on it: a created page is named by title and id once its file is written, and by its path
  before, and the vocabulary advice is there only when the derived rows were in time. It also lifts the limits of a
  few small reads that Python gives up on under load, after which it stores or says less.
- The timers that write without a save stay off. After each call the child waits until the store owes no derived row,
  no background pass is due and no file moves, and only then reads it.
- Before each step of Python's the child brings Python's title index up to the store. Every commit leaves the index
  behind until its next reader, and a save before that reader warns `title_check_unavailable` and takes its file name
  from the folder alone. The core reads the titles in the store and does neither, so the child does not wait for the
  index before a save of the core. It waits when the core hands the save back to Python. The run compares whether a
  step left the index behind in both twins, and counts the saves that the core made with the index behind.
- The twins hash strings with different seeds, so an order that leaks out of a set shows as a difference.

Two shapes of a save need more than a public call:

- Another writer's commit, of a page or of a row, comes between the core's plan and its commit (`between.py`,
  `Step.meanwhile`). The child holds the write boundary until the core waits for it, stops the core's process, commits,
  and lets the core go on. In Python's twin the same commit is made before the save. The core must then store what
  Python stores after that commit, or hand the save back.
- A nested vault has pages outside the knowledge folder (`cases.OUTSIDE`), which the store does not hold. A link reaches
  such a page by its name.

What still may differ is in `declared.py`, one list with a reason for each entry. The report says how often each entry
was needed. The entries of `SERVED` hold only for a save that the engine made: one that it handed back has to store all
that Python stores.

## What it compares

`image.py` reads every table of the store by the table's own key, every other database, journal and file in the vault's
state, and every file in the vault. A number that a table hands out is replaced by the natural key of its row. Bytes
are compared as bytes.

| class | meaning |
|---|---|
| **governance**, **truth** | as in the read oracle: the reply shows what it must not, or is less true than Python's |
| **lost** | bytes that stood in the store before the save and stand nowhere after it, while Python keeps them |
| **unproved** | the reply says saved and nothing that the save stored proves it, or a changed page has no audit row with its hash |
| **twice** | the save stored something more often than Python did |
| `<table>.<column>:value`, `<table>:missing`, `<table>:extra`, `$...` | any other difference, named by its place |

The bold classes block a switch by name, but every difference does. A value that already differed before the step, and
that the step left as it was or moved in both twins the same way, is counted as carried and does not fail the step again.

`doctored.py` holds one core for each kind of loss that this has to catch. A run that lets one pass exits 1.

## Run it on a copy of a real store

```
PYTHONPATH=benchmarks uv run python -m write_conformance --saves <cases.jsonl> \
  --vault <copy of the vault> --state-root <copy of the state root> --out <private dir>
```

With `--candidate served` the second twin is the engine that `EVERMATTER_READ_ENGINE_BINARY` names. In place of
`--saves`, `--draw <count>` runs saves with invented texts on pages and collections that `--seed` picks from the copy
(`drawn.py`). With `--seconds` no save begins after that time: Python's twin gets half of it, and the engine gets the
cases that Python came to. Such a run ends by itself when none of its first saves was the engine's, or when Python made
ten in a row for one reason.

`cases.saves` describes a line of the file. The run knows only the rows that it touches, so a case that repeats a save
has to make the first one too. Give the run a copy that nothing else has open, and free space for a second
copy of the vault and the state root without the store. The copy's vault has to stand at the path that its state
directory is named after. The state root that the product uses on the machine is refused.

First the run adopts the copy under a lease service of its own, by the product's own adopt-local route, and serves it
once. That step may rebuild the copy's store, and it is not undone; everything after it is.

A real store is too large to read whole after each save. `change_capture.py` therefore puts temporary triggers on every
writer connection, which report the key of each row that a save touches, and reads those rows from a reader opened
before the save and from one opened after it. The saves stay in the write-ahead log: automatic checkpoints are off, and
the parent process holds a reader on the settled store, which blocks the others. After each twin the log is dropped and
every other file is put back, and at the end the main file's hash must be the one that the run began with. The engine's
connection holds no trigger of this process, so for it `change_capture.note` puts triggers into the copy's store, which
note each key in a table there. Of the other files each one that moved is read. A file on a read-only mount is neither copied nor put back, so mount large files that no
save writes in that way.

The report and the drawn cases quote private text, so they stay in `--out`, which may not be a place that a commit can
reach. Only counts are printed, by command, by reason and by class.

Of a long value a run records only the bytes that the row did not hold before, and the hash of the whole (`parts.py`).

Each change has to start from the row that the last change of that row left. Else the capture missed one, and the run fails.
`--captured` runs the fixture cases in this way and also reads the whole copy before the first save and after the last: the
first image with every change applied has to be the second. `--check` does the same for a small copy. Only a change that no
look saw and that was also taken back unseen stays unknown.

## Time the engine's saves beside Python's on a copy

```
EVERMATTER_READ_ENGINE_BINARY=<a release build of evermatter-read> \
  PYTHONPATH=benchmarks uv run python -m write_conformance.timed \
  --vault <copy of the vault> --state-root <copy of the state root> --work <new dir> [--saves 30] [--seconds 1500]
```

Both writers get pairs of like saves through the service's door, with the command's setting on and off. It prints times
and the names of refusals, and nothing of the store. It keeps what it saves in the copy, and the copy belongs to that
run from then on. Where the copy has to stand is as above.

## Where the next parts go

- **A command that the engine takes on** needs no change here: `served` hands it each step whose command is in
  `save_protocol.COMMANDS`, with the step's clock and the ids that Python drew for the same save. The report's last
  table lists, per command, the functions whose random values Python stores.
- **The run with the timers on** is a second mode of `child._stop_timers` and `order.Order`. It cannot compare rows,
  because the timing decides them, so it checks `score`'s proofs and `compare.unproved` only.
- **The takeover drill** is a candidate that is killed inside a save, after which Python opens its store. The next
  step's comparison is the drill's result.
- **The daily audit of real saves** (`evermatter.save_audit`) shares its comparison with this oracle
  (`evermatter.stored_rows`). A `served` run ends with it, over the saves that the engine just made. A command that the
  engine takes on is audited without a change, also one that saves a collection's row and no page.
