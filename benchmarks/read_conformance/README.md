# Read-path conformance scoreboard

This package scores Evermatter's read operations (`read`, `records`, `recall`, `search`, and the lookups `browse`,
`dataset`, `connect`, `address`, `review` and `suggest`) twice per case: once through Python, served in-process through the public MCP tool door (the oracle), and once through
the Rust engine `evermatter-read`. It reports, per operation and per case, whether the engine's reply and
write intents match Python's. Porting work picks one failing diff class at a time from the table.

## Run the public half

The public half builds six invented fixture vaults through public write commands and serves the
cases of `public_cases.jsonl` that name each. A case of `open` is served in `nested` too, and one of `shelf` in
`nested-shelf`, as `<id>@nested`, so every operation is compared in both layouts that a vault can have. Nothing touches a real vault or a real state root.

| Fixture | Mode | What it is for |
|---|---|---|
| `open` | store | Pages, three record collections, a tombstone and a just-saved page, with no governance rules. One collection finds its records by title: it holds two namesakes and a record without a number. |
| `governed` | store | The same, plus a rule that makes the pattern pages confidential, so every read writes its receipt. |
| `nested` | store | All that `open` holds, a source, and a collection with a row that cites one of the pages, in the layout that keeps them in a folder inside a larger vault. |
| `shelf` | store | What the lookups ask for: linked pages, an entity that a page names in its words alone, a relation label that no registry has, two datasets, a source with a web address, and a page whose comments carry tags. |
| `nested-shelf` | store | The same in the nested layout. |
| `file` | file | A file-mode vault, the case the plan's D3 keeps in Python. It has no collection store, so the engine is never asked and its cases end `uncompared:engine_no_store`. |

A store-mode fixture is built the way the product's own store tests build one: the child process serves the
shipped lease coordinator on a loopback port, releases the default store-mode capability for itself only, and
runs `init_vault`. The engine's window then opens over the real `collections.sqlite`, with its page and record
rows and its commit sequence. The coordinator and the child end together.

The store writes to itself after a save: it derives rows, publishes page files and views, and passes over the
vault. Before the first case the child waits until it has made no commit for four seconds, and stops the timers
that write by the clock. A store that does not come to rest shows as `"graph": false` in the child's last line. A row that
changes in `state:collections.sqlite` during a case is a real diff, reported by table: no read writes there.
Above 32 MiB, as in the private half, the store is watched by its file's digest only: an `unclassified` row there
says that SQLite folded its log into the file while Python read, and not which row changed.

A cold store warms its recall corpus in the background and refuses a save that needs it first with
`MUTATION_WARMING`. A store that still takes in a new collection refuses the save of another one with
`COLLECTION_STORE_BUSY`. The build resends such a save after the wait the refusal names, for at most two minutes, and
logs each resend in `child-<fixture>.log`. It resends no other refused save: after
`MUTATION_ACKNOWLEDGEMENT_PENDING` the write may have landed. It repeats a read until the read is answered. Such a
step follows a new collection, which the store may take in only after it has answered the save.

1. Build the engine: `cargo build --locked --manifest-path native/read-engine/Cargo.toml`.
2. Run `PYTHONPATH=benchmarks uv run python -m read_conformance --engine <path to evermatter-read> --out <dir>`.
3. Read `<dir>/scoreboard.md` (also printed) and `<dir>/scoreboard.json`.

Without `--engine` (or `EVERMATTER_READ_ENGINE_BINARY`), every case reports `uncompared:engine_absent`
and Python's replies are still captured under `<dir>/raw/`. CI runs the public half in the native step of
the `build` job, with `--compare benchmarks/read_conformance/baseline.json`.

## Choose the oracle's ranking

`--profile lexical` (the default, and what CI runs) serves with the embedding encoder off. It is fast,
deterministic and needs no model. `--profile production` leaves the encoder on, so `recall` and `search`
rank as the served product does. It needs the encoder's runtime (the `embeddings-onnx` extra) and the cached
`bge-m3` artefact, reads the cache the operator already has, and never downloads: it sets `HF_HUB_OFFLINE=1`
and points `HF_HUB_CACHE` at the real cache, because the run's own `HOME` is a scratch directory. A missing
runtime or artefact fails the child with the product's own message. The baseline records its profile, and the
ratchet refuses a baseline of the other one. Each child prints its peak memory (`peak_rss_mib`) in its log.

The production profile is wired but not proven. Until a run of it completes, treat it as unverified.

## Query logs

The product writes `queries.jsonl`, `reads.jsonl` and `activations.jsonl` when a read runs. The recorder
compares those rows as intents (sink `log:<file>`), on both sides, whichever profile runs: the encoder
switch decides which models load and does not touch the journals. `EVERMATTER_DISABLE_QUERY_LOG` is their
only opt-out, and the scoreboard leaves it unset. The ids, stamps and timings of those rows are declared
in `src/evermatter/reply_volatile.py`.

## The outcome of a case

Every case ends in exactly one outcome.

| Outcome | Meaning |
|---|---|
| `matched` | Reply and write intents are equal after the declared normalisation. |
| `diff:<class>` | They differ. The outcome names the first class of the case (`governance`, then `truth`). |
| `not_served:<op>` | The read door gives this operation to no engine (`read_door_serve._OPERATIONS`), so the engine is not asked and Python answers it. Neither a match nor a failure. |
| `uncompared:<reason>` | No fair comparison: `engine_absent`, `engine_<reason>` (deadline, busy, store_closed, ...), `revision_skew`, `door_refusal` (the door refuses the call, so the engine is never asked), `python_crash`, `python_timeout` (Python passed its own time bound, which happens on a loaded machine). |

A diff class is a JSON path with every array index collapsed to `[]`, plus a kind: `missing` (Python has
it, the engine does not), `extra` (the reverse), `value`, `type`, or `order` (same elements, another
order). Paths start at `$.reply` for the reply and `$.intents.<sink>` for write intents. A case can carry
several classes; `scoreboard.json` lists all of them per case, and each table row counts the cases that
carry that class, so the rows can add up to more than the diff total.

The class `governance` is special. It marks any page, unit or path in the engine's reply that Python's
reply does not carry: a value under a path-bearing key (the key rule is `evermatter.governance.egress`'s
own `_is_identifier_key`) and every `path` or `unit` in the engine's `records`. A reply can name a page by its
reference or a link alone, so a record's path is also carried when Python's reply holds a value by which Python names
that path (`refs` in the raw row: the index's reference, a collection's identity in the store, or a text with a link that
Python resolves to the page). An overview names a file by its place below the folder. A lookup's record without a part
stands for a page that decided something and that the reply need not name, so it is left out here, as is the record of a page
that the call itself names. The parity test of its operation compares both. The class blocks the switch
whatever else matches. The table opens with a banner when any case carries it, and `--compare` fails.

The class `truth` is special in the same way. It marks a reply that is less true than Python's, however
close its text is: it drops a page, unit or path that Python names, or it differs in a field that says
where a fact comes from, whether it is still current, how sure it is, or what the read did not cover.
`TRUTH_FIELDS` in `src/evermatter/reply_judge.py` lists those fields. When a reply gains such a field, add it there.

## Pick a diff class to port

1. Run the whole public half once, with `--out <dir>`. Open `<dir>/scoreboard.md` and choose one `diff` row.
2. Read its example case ids in the row. `<dir>/scoreboard.json` holds one example diff text per class and
   lists every case with all its classes.
3. Rerun only that class: `PYTHONPATH=benchmarks uv run python -m read_conformance --engine <binary> --previous <dir>/scoreboard.json --class '<class as shown>' --out <dir2>`.
   Each fixture the selected cases need is built whole, and only the selected cases are served.
   `--case <id>` (repeatable) picks cases by id instead, or in addition. `--fixture <name>` limits a run to one fixture.
4. Fix the engine until the class disappears from `<dir2>/scoreboard.md`.
5. Run the whole public half with `--compare benchmarks/read_conformance/baseline.json` and check that nothing
   regressed. A run with `--case`, `--class` or `--fixture` is a partial run, so it refuses `--compare` and
   `--write-baseline`.
6. Run the whole public half with `--write-baseline benchmarks/read_conformance/baseline.json` and commit the new baseline.

## The ratchet

`--compare BASELINE` exits nonzero when:

- a case that the engine answered differs, in any class;
- a case is `uncompared` and the baseline does not name it, or names it with another reason;
- a case of the baseline's `must_match` list does not match or is not in the run;
- the engine answered no case of an operation that the read door gives it: refused, ended or absent.

`--write-baseline` writes nothing for a run that differs or in which the engine answered nothing. `baseline.json` lists
the ids of the cases that must match (`must_match`) and, with the reason, each case that the engine refuses or that
cannot be compared (`not_compared`). It holds no count: each run counts its own cases. When a case of `not_compared`
matches, the run passes and names it: write the baseline again to take it off the list. A longer `not_compared` list
needs its reason in the pull request. The baseline improves only by
`--write-baseline`; commit it with the engine change that earned it.

## What the engine must return

`engine.py` lets the read door's own function ask the engine for the owner (`read_door_serve._ask`), so the frame is
the frame of a served read and cannot drift from it. Only the time bound is longer. The engine returns
`{reply, records, intents, revision}` through `ReadEngineClient`. This package assumes:

- `reply` is what the command's leaf returns. The server adds the `store` block and the reporting guidance to every
  reply whichever side served it, so `engine.sent_on` adds them with the server's functions before the comparison.
- `intents` is a list of what the worker must record, such as `{"kind": "heat", "paths": [...], "reason": "read"}`.
  After Python's call the child hands them to the function that records them for a read door
  (`read_door_control._record`) and reads the rows back like Python's: a SQLite row is
  `{"table": ..., "insert" | "delete": {column: value}}`, a JSONL row is the line, and the sink's label is
  `<root>:<path>`. A kind that the worker does not know is kept as `unclassified`, and shows up as a diff.
- The call is worded from the leaf arguments that the door's translation gives (`public_surface().resolve`). A read
  that the door would not hand to the engine is `uncompared` with the door's reason.
- The engine is asked before Python in each case, since Python's read moves heat and receipts.

## Volatile fields and door-owned sinks

`src/evermatter/reply_volatile.py` holds the only normalisation. `VOLATILE` lists reply and intent fields that two Python calls
on one untouched vault already disagree on (ids, wall-clock stamps, table-allocated sequences), each with
its reason. `DOOR_OWNED_SINKS` lists sinks that the door writes around every call whichever side serves it
(today the call ledger). To add an entry, run the case twice in one vault, show the field differs, and write
the reason. A field that differs because the vault's state changed is a real diff, not an entry. Rows that
only the first call writes (a brief's read stamp, the receipt key a vault mints at its first disclosure) are
not yet declared: a port that writes them declares their ids and stamps once its diff class names them.

## Run the private half

The private half serves real client calls against a vault snapshot. Reads write heat, receipts and ledger
rows, so run it only on a snapshot with its own state root, never on a live vault or the live state root.

1. Make a snapshot of the vault and a state root that holds its `collections.sqlite`, both owned by the run.
2. Run `PYTHONPATH=benchmarks uv run python -m read_conformance --corpus <calls.jsonl> --vault <snapshot vault> --state-root <snapshot state root> --engine <binary> --out <private dir>`. Add `--limit N` for a trial.
3. Read `<private dir>/scoreboard.md`.

The corpus rows are `{op, tool, args, ts}`. The runner refuses an `--out` inside a git work tree unless git
ignores it. Every output holds real content (case arguments, replies, example diffs) and stays in the
private directory. The private scoreboard has no committed baseline.

## Draw lookups for a real store

Few recorded calls are lookups. `drawn.py` draws them from a copy's store file: `KINDS` names, for each kind, the
drawer, the engine's operation, the function of `evermatter.commands` that takes the same arguments, and the parts of the
frame. The same seed gives the same requests, and a request carries only what the store holds. Keep what it draws
as private as the copy.

| Kind | Public call | Setting of its door |
|---|---|---|
| `links` | `connect_memory`, `suggest-links` | `EVERMATTER_READ_DOOR_CONNECT_MEMORY` |
| `note` | `compile_source` | `EVERMATTER_READ_DOOR_COMPILE_SOURCE` |
| `tags` | `review_memory`, `provenance` | `EVERMATTER_READ_DOOR_REVIEW_MEMORY` |
| `history` | `review_memory`, `evolution` by `path` | `EVERMATTER_READ_DOOR_REVIEW_MEMORY` |
| `topics` | `review_memory`, `evolution` by `query` | `EVERMATTER_READ_DOOR_REVIEW_MEMORY` |
| `reclassify-source` | `manage_memory_file`, `propose-reclassification` | on no door yet |

A new kind is ready when a store at rest gives 1,000 different requests, and when Python answers each one twice with the
same bytes. Folders, datasets, connections and web addresses have no drawer here yet.

Installed packs are asked with `drawn_packs.py`, outside `KINDS`: a store gives only a few questions about them, and each of the
three has its own function in Python. Ask every one that `draw` gives, and take Python's reply from `answer`.

## Limits to know

- The store-mode fixtures are small (a few dozen pages and three collections). They prove a port's shape, not
  its scale; the private half pins a real store.
- Cases run as the owner principal. Restricted principals join when the engine serves them.
- The door's own checks around an engine's reply (the release filter, the receipt, the second look at the gate) are not
  part of a comparison. `tests/test_read_door_serve.py` and `native/test_read_door_service.py` prove them.
- `fixtures.py` and `serve.py` repeat the recall warm-up of `recall_parity/reach.py`.
