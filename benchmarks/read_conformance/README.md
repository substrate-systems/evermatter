# Read-path conformance scoreboard

This package scores Evermatter's read operations (`read`, `records`, `recall`, `search`) twice per case:
once through Python, served in-process through the public MCP tool door (the oracle), and once through
the Rust engine `evermatter-read`. It reports, per operation and per case, whether the engine's reply and
write intents match Python's. Porting work picks one failing diff class at a time from the table.

## Run the public half

The public half builds three invented fixture vaults through public write commands and serves
`public_cases.jsonl` against each. Nothing touches a real vault or a real state root.

| Fixture | Mode | What it is for |
|---|---|---|
| `open` | store | Pages, records, a tombstone and a just-saved page, with no governance rules. |
| `governed` | store | The same, plus a rule that makes the pattern pages confidential, so every read writes its receipt. |
| `file` | file | A file-mode vault, the case the plan's D3 keeps in Python. It has no collection store, so the engine is never asked and its cases end `uncompared:engine_no_store`. |

A store-mode fixture is built the way the product's own store tests build one: the child process serves the
shipped lease coordinator on a loopback port, releases the default store-mode capability for itself only, and
runs `init_vault`. The engine's window then opens over the real `collections.sqlite`, with its page and record
rows and its commit sequence. The coordinator and the child end together.

A cold store warms its recall corpus in the background and refuses a save that needs it first with
`MUTATION_WARMING`. The build resends that save after the wait the refusal names, for at most 30 seconds, and
logs each resend in `child-<fixture>.log`. It resends no other refusal: after
`MUTATION_ACKNOWLEDGEMENT_PENDING` the write may have landed.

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

The production profile is wired but not proven. Until a run completes, treat it as unverified.

## Query logs

The product writes `queries.jsonl`, `reads.jsonl` and `activations.jsonl` when a read runs. The recorder
compares those rows as intents (sink `log:<file>`), on both sides, whichever profile runs: the encoder
switch decides which models load and does not touch the journals. `EVERMATTER_DISABLE_QUERY_LOG` is their
only opt-out, and the scoreboard leaves it unset. The ids, stamps and timings of those rows are declared
in `volatile.py`.

## The outcome of a case

Every case ends in exactly one outcome.

| Outcome | Meaning |
|---|---|
| `matched` | Reply and write intents are equal after the declared normalisation. |
| `diff:<class>` | They differ. The outcome names the first class of the case (`governance`, then `truth`). |
| `not_ported:<op>` | The engine answered `not_served` with reason `not_ported`. Counts as failing. |
| `uncompared:<reason>` | No fair comparison: `engine_absent`, `engine_<reason>` (deadline, busy, store_closed, ...), `revision_skew`, `door_refusal` (the door refuses the call, so the engine is never asked), `python_crash`. |

A diff class is a JSON path with every array index collapsed to `[]`, plus a kind: `missing` (Python has
it, the engine does not), `extra` (the reverse), `value`, `type`, or `order` (same elements, another
order). Paths start at `$.reply` for the reply and `$.intents.<sink>` for write intents. A case can carry
several classes; `scoreboard.json` lists all of them per case, and each table row counts the cases that
carry that class, so the rows can add up to more than the diff total.

The class `governance` is special. It marks any page, unit or path in the engine's reply that Python's
reply does not carry: a value under a path-bearing key (the key rule is `evermatter.governance.egress`'s
own `_is_identifier_key`) and every `path` or `unit` in the engine's `records`. It blocks the switch
whatever else matches. The table opens with a banner when any case carries it, and `--compare` fails.

The class `truth` is special in the same way. It marks a reply that is less true than Python's, however
close its text is: it drops a page, unit or path that Python names, or it differs in a field that says
where a fact comes from, whether it is still current, how sure it is, or what the read did not cover.
`TRUTH_FIELDS` in `classify.py` lists those fields. When a reply gains such a field, add it there.

## Pick a diff class to port

1. Run the whole public half once, with `--out <dir>`. Open `<dir>/scoreboard.md` and choose one `diff` row
   (or `not_ported` for an operation nobody started).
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

`--compare BASELINE` exits nonzero when the matched count falls, when any case the baseline matched no
longer matches, or when any `governance` or `truth` diff appears. `baseline.json` lists the matched case ids per
operation. It improves only by `--write-baseline`; commit it with the engine change that earned it.

## What the engine must return

The engine returns `{reply, records, intents, revision}` through `ReadEngineClient`. This package assumes:

- `reply` equals the tool reply that Python's door returns (the structured content of the MCP result).
- `intents` is a list of `{"sink": <label>, "row": <row>}`. A sink label is `<root>:<path>`, for example
  `state:.working-set-heat.sqlite` or `state:.served-context.sqlite`. Python's rows come from the same
  labels: a SQLite row is `{"table": ..., "insert" | "delete": {column: value}}`, a JSONL row is the line.
  An intent without a sink is kept as `unclassified`, and shows up as a diff.
- The engine is asked with the door's translated leaf arguments (`public_surface().resolve`), the same
  question Python answers after translation.
- The engine is asked before Python in each case, since Python's read moves heat and receipts.

## Volatile fields and door-owned sinks

`volatile.py` holds the only normalisation. `VOLATILE` lists reply and intent fields that two Python calls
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

## Limits to know

- The store-mode fixtures are small (a few dozen pages and two collections). They prove a port's shape, not
  its scale; the private half pins a real store.
- Cases run as the owner principal. Restricted principals join when the engine serves them.
- `fixtures.py` and `serve.py` repeat the recall warm-up of `recall_parity/reach.py`.
