# What one user costs

This package measures the memory and the processor time of one user of Evermatter: with Python alone, with today's mix of
Python and Rust, and with the Rust engine alone. Seven arms get the same requests, each in a box with the limits of a cell.
The report gives a decision by rules that were fixed before the first run.

Run everything from the root of the repository, with Python 3.13:

```
uv sync --frozen --extra embeddings-onnx
export PYTHONPATH=src:benchmarks:native:tests
python -m pytest -q benchmarks/user_cost
```

## In order

`ENGINE` is the read engine's program, `STORES`, `OUT` and the recordings are folders below `/tmp/cloud-test`, on a disk.
Where the session is root, steps 1, 2 and 4 are done as the ordinary user `tester` (`runuser -u tester -- ...`), because the
runs copy what they made. `run`, `block` and `pairs` are started as root, make the control groups, and go on as that user.

1. **Build the vaults**, one in the form `files` and one in the form `store`. `store.json` lies beside each: the catalogue of
   its pages, collections and words.

   ```
   python -m user_cost.stores --notes 3000 --seed 7 --out STORES
   ```
2. **Make the plan**, one for all arms, and a second one for the pairs:

   ```
   python -m user_cost.plan --catalogue STORES/store/store.json --seed 7 --out OUT/plan.jsonl
   python -m user_cost.plan --catalogue STORES/store/store.json --seed 7 --for-pairs 100 --out OUT/pairs-plan.jsonl
   ```

   `--mix mix.json` gives a weight for each of the seven kinds, `--pace` the requests of the hour, `--burst` the requests
   for each of the four callers of the burst, who send together five times a second. An edit changes the sentence that the
   catalogue names for the page as `line`. A trial that shortens the hour with `--phase-seconds hour=300` needs a plan of
   its own with `--hour-seconds 300`; a block refuses a plan that its phases cannot hold.
3. **Look at the lean settings**: `python -m user_cost.lean` prints each one with its reason, and those that were left
   alone. `--imports` lists what the imported modules hold.
4. **Record the engine's frames**, which the arm `engine` replays. The recording is of one plan, one engine and one built
   vault, so each machine makes its own, and the pairs need a second one of their plan.

   ```
   python -m user_cost.record --store STORES --plan OUT/plan.jsonl --out OUT/recording --engine ENGINE --quiet 32
   ```
5. **Run the blocks**: at least three of the set `store` and three of the set `files`. Nothing else runs on the machine.
   `run.py` makes one run.

   ```
   python -m user_cost.block --set store --block 1 --stores STORES --recording OUT/recording --plan OUT/plan.jsonl \
       --out OUT --engine ENGINE
   ```

   What the served encoder costs more than the small one is measured where the model is:
   `python -m user_cost.encoder cost --served MODEL --engine ENGINE --out encoder.json`.
6. **Compare in pairs**, one couple of arms at a time. The lines go into `OUT/pairs.jsonl`:

   ```
   python -m user_cost.pairs --arms worker mix --store STORES --plan OUT/pairs-plan.jsonl --engine ENGINE --out OUT
   ```

   `worker worker-again` compares an arm with itself. The arm `engine` needs `--recording`.
7. **Bring the raw data out**, when the machine has no other way out than what a command prints:

   ```
   python -m user_cost.bundle pack OUT --to runs.tar.xz
   python -m user_cost.bundle print runs.tar.xz        # how many parts
   python -m user_cost.bundle print runs.tar.xz 1      # one part
   python -m user_cost.bundle join PART-FILES --to DIR
   ```

   `join` returns 1 when a file is missing or changed, and names it.
8. **Report**:

   ```
   python -m user_cost.report OUT --node node.json --out REPORT \
       [--pairs OUT/pairs.jsonl] [--encoder-cost encoder.json] [--mix mix.json] [--shares FILE] [--price X]
   ```

   Two folders with a manifest each, one for each set, are given one after the other. `node.json` has no defaults, and
   each limit needs its source. Its `outlooks` are other limits, each with a name, a source and what it changes: they are
   printed beside the decision and are no part of it. `--shares` takes the report of `scripts/cell_memory_profile.py --out FILE`.

## What each file holds

| File | What it holds |
|---|---|
| `store.json` | The catalogue of a built vault |
| `plan.jsonl` | The requests, one to a line, with phase, kind, tool, arguments, time and caller, and for a recall the name of its client |
| `manifest.jsonl` | Two lines for each run, at its beginning and at its end, with the hashes of its files |
| `<block>-<order>-<arm>/run.json` | What ran, when each phase began and ended, and whether the run is valid |
| `.../samples.jsonl` | The memory of the box every 0.1 s. A line stands for one look and for `same` more that found nearly the same, and holds the highest of them |
| `.../stat.jsonl`, `.../cpu.jsonl` | The control files of the box and its processor time, every 10 s and at the edges of phases |
| `.../processes.jsonl` | The memory of each process |
| `.../requests.jsonl`, `.../replies/` | Each request with who served it and the first 16 digits of the hash of its reply, and the replies |
| `pairs.jsonl` | The processor time of each pair, less the idle rate of its box. `pairs-void.jsonl` has those of a couple whose arms were not as they should be |
| `pairs-arms.jsonl` | For each couple: when, on which machine, the settings of its processes, the idle rates |
| `encoder.json`, `node.json`, `mix.json` | What the served encoder costs more, the limits of a node, the weights of the kinds |
| `bundle.json` | Only in a joined folder: what was left out on purpose, with the reason, and the verdicts on all replies |
| `report.json`, `report.md` | Every number, and the same in words |

## How the report counts

- The result of a run is its highest `charge` in a phase: the highest look, not the sum of the peaks of its processes.
- `null` is unknown, and every number that needs it is unknown too. Of a hundred pairs at most five may be unknown. They are
  counted, and a difference is real only when it stays with each of them at its worst.
- The burst lasts as long for every arm. What an arm was too slow for is left over and counted. Who answered a request of the
  burst is known only for all kinds together, so the share of a kind is of the requests that were asked alone.
- Over 5% of the charge that the kernel could take back leaves a question undecided, because the charge is then too high.
- A block with a void run does not count and is made again as a whole. Every whole block counts, so nobody chooses.
- The ratio of processor time is the ratio of the means, and not the mean of the ratios.
- Two arms are compared only inside a block, with each of the twin runs. A question that finds a missing run, a void run,
  or two rows is undecided.
- When two terms of the cells for one node tie, the report names the one that is not memory: less memory brings no cell.
- A reply is wrong when `evermatter.reply_judge` finds a difference that forbids a switch, against every run of the base in
  its block, and the twin runs of the base do not differ at the same place for the same request. A page that the base does not
  name is always wrong. Over 5% of such noise leaves a kind unknown. The base is `worker`, and `cell` for `cell-lean`.
  Two things are not compared: the hash of a page that was just saved, because the page holds the second of its save, and the
  searches and recalls of the warm-up, because they find what is loaded by then.
- Each machine builds the store, the engine and the small encoder itself, from one commit and one seed. Their hashes are
  equal inside a block and may differ between two; the report names them all.
- Only a larger vault can undo a decision. A smaller one is shown.

## What the measurement cannot say

- What a user really asks for. The mix and the pace are invented.
- What an observation costs on a page that cites a Source. Rust gives it back to Python, so the observations of the plan go
  to pages that cite none. Every second page of the vault cites one.
- How often Rust answers the recalls of a client that never saves a recap. From its eighth recall on, Python owes it the
  advice to save one, and answers itself until a reply has room for the advice. In the plan a client asks five recalls.
- What the page vectors of a cell cost. A cell loads them into memory only for Sources that declare their passages, and
  otherwise reads them from disk. The vault has no such Source, so the setting that forbids the loading changes nothing here.
- What a full Rust stack costs. The arm `engine` leaves out the door, publishing, the file watcher and upkeep, so its
  number is no upper limit, also with the door added.
- What a sleeping cell costs. The part "on demand" is calculated: the front was not measured, the share of cells that is
  awake is not known, and the admission count has no rule for a stopped cell.
- How cells disturb each other on a full node. Each arm has its box, and a node has many.
- How a vault of another size behaves. Runs with another number of notes are shown, and can only undo a decision.
- What the import of a module would save. `lean --imports` charges shared memory to the first group that brings it.
