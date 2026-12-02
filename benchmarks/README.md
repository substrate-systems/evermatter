# benchmarks/ — the memory-proof benchmark (membench)

Falsification-oriented, four-track benchmark for memory/knowledge systems.
Neutral by construction: the `membench` package carries no product ontology,
generated corpora are never committed (identity = deterministic generator +
release manifest hashes), and nothing here ships in the wheel or sdist.

- Methodology, capability matrix, falsification register:
  [`docs/memory-proof-benchmark.md`](../docs/memory-proof-benchmark.md)
- v0.1 baseline findings (weaknesses first):
  [`docs/memory-proof-benchmark-v01-findings.md`](../docs/memory-proof-benchmark-v01-findings.md)
- Governing OpenSpec change: `openspec/changes/add-memory-proof-benchmark/`
- Placement rationale: `docs/adr/0001-structured-benchmark-package.md`

## Layout

| Path | What |
|---|---|
| `membench/schema.py`, `oracle.py` | strict corpus records; pure bitemporal truth oracle (single source of expected answers) |
| `membench/templates/` | 17 scenario templates → 240 oracle-derived queries across 7 families |
| `membench/generate.py`, `artifacts/`, `native/` | seeded deterministic generation; md/csv/png(/pdf-degradable) artifacts; per-product native renderers with per-fact parity reports |
| `membench/adapters/` | capability-declaring provider adapters (exomem leaf/wire; Track-A bridge) |
| `membench/scoring/`, `judge/`, `reporting.py` | deterministic gates (final), model-free extractive answerer, blinded optional judge via credential-free file handshake, per-dimension reports (no aggregate) |
| `membench/trackc/`, `trackd/` | activation/injection/continuity drivers; workflow journeys |
| `membench/utility/` | seeded paired action episodes, isolated native actors, downstream utility/harm and lifecycle cost accounting |
| `epistemic/` | the pre-registered Epistemic State Bench: frozen family/assertion registry, neutral snapshot schema, projectors, scenario fixtures, and the agent-driven journeys |
| `membench/runner.py`, `cli.py`, `run.py` | immutable run dirs, failures kept in denominators; CLI launcher |
| `recall_parity/` | paired local-vs-Cloud recall instrument: seeded sampler, MCP-over-HTTP capture, blinded judge packet, paired nDCG scorer with bootstrap CI; `reach-*` commands: in-process recall and search capture, key-scored reach and lead stability |
| `corpus/schema/` | committed JSON-Schemas (drift-gated) |
| `corpus/generated/`, `runs/`, `private/` | **gitignored**: generated corpora, run artifacts, local founder-regression fixtures |

## Quick start (desk-side; lean/model-free by default)

```
uv run python benchmarks/run.py generate --seed 1 --out benchmarks/corpus/generated/s1
uv run python benchmarks/run.py run --corpus benchmarks/corpus/generated/s1 --provider exomem-local --mode leaf --label baseline-lexical --top-k 10
uv run python benchmarks/run.py catalog
```

Determinism check: generate the same seed twice into two directories and
compare manifests. CI smoke = the `tests/test_membench_*.py` files in the
lean suite (no credentials, no extras, each test <60s).

## Downstream utility (`membench/utility/`)

The utility instrument asks whether memory changes an agent's resulting
actions. Its first world has three sessions (experience, change, action),
three variants (helpful history, a self-contained task, stale distractors),
and matched no-memory/Exomem arms. Both arms retain ordinary workspace notes
and can inspect current authoritative project facts. Only the Exomem arm
receives shipped memory tools and guidance; its capture and maintenance are
agent-authored. Grading checks the actual configuration, a final-session write and complete
history, including wrong-project damage after later repair.

This reuses the native actor, cell and metered backend from PR #1126, pinned
at `512d4ff6fd76b19847ea7fd6e6259dc8b61e2aad`, at their existing `lme/` paths.
It does not run the LongMemEval replay scheduler or a model judge.

Development checks are model-free. Paid execution is opt-in and gated by the
acknowledged f32 protocol receipt at both execution and comparative report
loading. A pending receipt permits instrument tests, not comparative scores.
The repository uses squash merges, so acknowledgment must pin the merged
contract revision in a subsequent commit; a feature-branch hash cannot stand
in for that ancestry.

```sh
uv run python benchmarks/run.py utility run --help
uv run python -m pytest -q tests/test_membench_utility_scenarios.py tests/test_membench_utility_world.py tests/test_membench_utility_scoring.py
```

After f32 is acknowledged, run from the clean recorded product revision.
Supply an OpenRouter credential through `OPENROUTER_API_KEY` using the local
credential helper. The approval marker below is an audit label, not a secret.
The two model-cache paths must be local Hugging Face model directories with
their frozen `refs/main` and snapshots. Keep output outside the product tree.

```sh
uv run python benchmarks/run.py utility run \
  --output /tmp/exomem-utility-seed-11 --seed 11 --product-root "$PWD" \
  --python /path/to/semantic-runtime/bin/python \
  --tokenizer-path /path/to/verified-tokenizer.json \
  --model-cache /path/to/models--BAAI--bge-base-en-v1.5 \
  --clip-model-cache /path/to/models--sentence-transformers--clip-ViT-B-32 \
  --paid --approval-token utility-pilot --cap-usd 2
uv run python benchmarks/run.py utility read \
  --run /tmp/exomem-utility-seed-11 --product-root "$PWD"
```

The reader checks the protocol identity, artifact digests, recorded revision
and guidance, then regrades observed actions and phase failures. Reports split
usage by variant, arm and phase. The JSON manifest and opaque session traces
remain evaluator artifacts; they are never inputs to an actor.

The first smoke uses seed 11, six episodes and eighteen fresh sessions with
a $2 hard cap. The pinned GLM endpoint's conservative model reservation is
$0.3936 per complete pair, or $1.1808 for all three. Requests allow at most
eight model calls per phase, 48k input and 2k billed output tokens per call,
and a 180-second phase deadline. Failed work consumes its measured budget;
unknown charges stay reserved and stop further spending. The tokenizer must
match the digest in `lme/metered_profiles.py`. Semantic cells need an
interpreter with the embedding dependencies and frozen local model caches;
the lexical fixture profile is an instrument configuration, not evidence of
the default semantic product.

Read results by variant: utility lift, wins/losses/both-pass/both-fail,
conditional harm with its denominator, unconditional destructive effects,
coverage and phase costs. Zero retrieval, missed capture and declared actor
budget exhaustion remain task failures when the environment is evaluable.
Infrastructure invalidity is separate, with its spend retained. Unknown
measurements remain unknown, and billed reasoning is not counted twice.

The architecture supports coding and conversational workloads. This small
configuration world validates the instrument; it does not establish real
coding performance or open-ended conversational quality. Reference/candidate
monitoring, JIT/oracle controls and representative workflow canaries follow
in separate changes. There is no single weighted leaderboard score.

This fixture makes authoritative facts available through one common tool
call, so it offers little opportunity for memory to reduce research work.
It can expose extra context cost and stale transfer; neutrality here cannot
establish neutrality on knowledge-intensive work. The native API actor also
removes duplicate text only after proving it equals the structured payload,
and retains raw and delivered results in separate trace fields. Distinct
content and metadata survive. Its measured context cost belongs to that
declared renderer, not automatically to Claude Code or Codex.

## Epistemic State Bench (`epistemic/`)

Families and assertions are frozen in
[`epistemic/PREREGISTRATION.md`](epistemic/PREREGISTRATION.md) before any run.
The document is amended only through a receipt under `epistemic/contracts/`,
each binding the previous document's digest to its own, and a family a receipt
introduces stays **registered but withheld** until the founder acknowledges the
receipt — the scenario loader refuses to load it, so an unratified family cannot
reach a score by accident.

**f27 `lifecycle_routing_replay`** is the family added by
`amendment-2026-08-lifecycle-replay.v1.json` (sequence 3, acknowledged
2026-08-30). It replays an
authored ten-turn episode of ordinary working language — every store-bearing
utterance removed by a gate that refuses one at corpus construction and again at
scenario load — through the installed agent CLI, and diffs the durable state
against the fold of the corpus's own annotations. Coverage is reported in three
tiers that are never summed, always beside its false-write dual, because a
product that writes something for every sentence would otherwise look perfect.
f26 is its state-free sibling: same client-surface discipline, but about what a
response carried rather than what a session left.

Its driver is `epistemic/journeys/f27_replay.py`:

```
uv run python -m epistemic.journeys.f27_replay --arm both --out /tmp/f27-run --dry-run
```

**`--out` must be outside every repository**, and the driver refuses one that is
not. Memory-file discovery is not governed by `--setting-sources`: measured
2026-08-23, a turn run from a cwd inside this checkout carried this repository's
`CLAUDE.md` *and* the operator's `~/.claude/CLAUDE.md` into the agent's context,
and this repository's own `CLAUDE.md` opens by naming the store. Both arms would
have been told the answer, and they would still have agreed with each other.

The dry run prints, per arm, every turn's exact argv, the whole environment
delta against the parent process, and the prominence it would set; it seeds no
vault, writes nothing under `--out`, and executes no agent turn. A real run
costs subscription turns.

`HOME` is deliberately not moved — the agent's OAuth credentials live under
`$HOME/.claude/`, and a run that relocated it answered "Not logged in" in 91 ms.
One consequence is stated rather than hidden: the operator's real
`~/.claude/projects/<cwd>/` gains a transcript directory for each arm's working
directory. The manifest records this alongside the run.

Sequence 3 was acknowledged on 2026-08-30, so a run may back a comparative
claim; the family is declared expected-partial on the current runtime — the
next slice's falsification target. Runs recorded while the receipt was pending
remain evidence about the harness and that runtime, as their manifests say.

## Cloud-vs-local recall parity (`recall_parity/`)

A paired instrument: the same real queries go through the same MCP-over-HTTP
client to two Exomem endpoints, and a blind judge grades the pooled results.
An arm is an endpoint, a URL plus the **name** of the environment variable that
holds its bearer token. A token is never printed, logged or written. Every
artifact goes under one private directory that is in no git work tree, or that
git itself reports ignored (for example the git-ignored `benchmarks/private/`);
the real queries must never enter the repository, tests or logs.

```
export LOCAL_TOKEN=... CLOUD_TOKEN=...   # in your shell, never on the command line
P=~/exomem-parity-private
V=/path/to/source-vault   # read only; the judge's view of every document comes from it
PYTHONPATH=benchmarks uv run python -m recall_parity sample --private-dir $P --queries /path/to/queries.jsonl --seed 1
PYTHONPATH=benchmarks uv run python -m recall_parity capture --private-dir $P --run tuning --split tuning --arm local URL_A LOCAL_TOKEN --arm cloud URL_B CLOUD_TOKEN
PYTHONPATH=benchmarks uv run python -m recall_parity packet --private-dir $P --run tuning --vault $V
PYTHONPATH=benchmarks uv run python -m recall_parity score --private-dir $P --run tuning --judgments $P/judgments.jsonl --baseline local --candidate cloud
```

- `sample` reads `queries.jsonl` files as `query_log` writes them, drops
  queries by structure only (failed outcome, under `--min-chars`, default 2, no letter or
  digit, duplicate after case and whitespace folding), and draws a seeded
  tuning and held-out split before any arm runs. Each drop is counted in
  `sample/sample-manifest.json`.
- `capture` calls one tool (`search_memory`, `limit` 10, `detail` `full`) on
  both arms with fixed arguments and records ranked paths, snippets,
  client-side latency and any error; the run manifest names the tool, the
  arguments, the arm URLs, the seed and the split sizes. A failed call stays in
  every denominator. Discarded warm-up calls send one fixed neutral query, never a
  sampled one, and the manifest records it. Run the `tuning` split first and
  `heldout` once.
- `packet` pools both arms' top 10 per query into `runs/<run>/judge/packet.jsonl`:
  an opaque pair id, the query, the path, the title and a body slice, shuffled.
  A document both arms returned is one pair. Title and body are read from the
  `--vault` directory, never from an arm's answer, so both arms' copies of a
  document look the same: the frontmatter `title` (else the file name) and the
  first 1,500 characters of the body after its frontmatter. The vault is opened
  for reading only, and a result path that leaves it (absolute, `..` or a
  symlink out) stops the step. A path the vault lacks is shown with `missing`
  set and counted in `key/packet-manifest.json`, with the count per arm that
  returned it. The arm key is `key/arm-key.json`. Give the judge only
  `judge/packet.jsonl`, never `capture/` or `key/`.
- `score` reads one `{"pair_id": ..., "grade": 0|1|2}` per line from the judge.
  It reports per-query nDCG@10 per arm, the paired difference (candidate minus
  baseline), a seeded percentile bootstrap 95% interval over queries (10,000
  resamples) and latency p50 and p95. Unjudged pairs, errors and cases with no
  relevant result are counted in `coverage`, never scored as 0 silently. Each
  pair needs exactly one adjudicated grade: a pair with two different grades,
  as when judge files are concatenated, is dropped and counted as unjudged.
  Keep the judgments file inside the private directory.

The grading rubric comes from the evaluator, not from this package. The pass
rule is applied by the reader: for the nDCG@10 difference (Cloud minus local),
the lower 95% bound must be at least -0.05. `tests/test_membench_parity_e2e.py`
runs the four commands against two in-process servers over invented queries.

## Reach (`recall_parity reach-*`)

Does one `recall_context` call serve the pages a question needs, and does one `search_memory` call find
them? Reach answers with no model call and no judge, on a frozen vault snapshot, as the vault owner, in
one process. An independent evaluator writes the keys; the session that builds the product never does.

A cases file is `{"cases": [{"id": ..., "turn": ..., "decisive_refs": [...], "ambiguous": false}]}`. A
decisive reference is a vault-relative page path, an `exomem://memory/<uuid>` reference, or
`records:<collection title>:<natural key>` (the title holds no colon). A page counts as **served** (tier A)
when a packet block that carries page content holds it: a task-context lead, a position or stance item,
a turn-slice item, or a working-set anchor, unit, current-state or recent-context item. It counts as
**linked** (tier B) when a served lead links to it, or a pointer or related page names it. A record key
can also give `ref`, `collection_id` and `item_key` in an object. It earns exact credit when a served row
identifies that item. If the reply shows only a rendered key, the scorer reports the exact identity as
unverified. A key without an item key uses collection-level credit when any row is served. A sibling
row or a linked collection manifest gives only linked credit for an exact key. A page is **found**
when search's top 10 holds it. The scorer excludes cases marked `ambiguous`.

```
P=~/exomem-reach-private   # in no git work tree, or git-ignored; it holds real turns
S=/path/to/frozen-snapshot # never written
C=/path/to/cases.json
# one process per arm, from each arm's own checkout, so each arm runs its own product code
PYTHONPATH=benchmarks uv run python -m recall_parity reach-capture --private-dir $P --run stage1 --arm base --vault $S --cases $C [--records-db /path/to/collections.sqlite]
PYTHONPATH=benchmarks uv run python -m recall_parity reach-capture --private-dir $P --run stage1 --arm cand --vault $S --cases $C [--records-db ...]
PYTHONPATH=benchmarks uv run python -m recall_parity reach-score --private-dir $P --run stage1 --cases $C --base base --cand cand
PYTHONPATH=benchmarks uv run python -m recall_parity reach-stability --private-dir $P --run stage1 --cases $CONTROL --base base --cand cand
```

- `reach-capture` copies a self-contained snapshot to `$P/reach/<run>/<arm>/vault` and runs on that copy.
  Keep the output directory outside the snapshot. The harness refuses symlinks in the snapshot and
  under the private directory's reach output path. It records the vault digest, so a frozen snapshot
  may move between captures. It sets state, log and config locations under the arm before the product
  loads, copies an optional Records store from a read-only source with the SQLite backup API,
  starts the product's own warm-up (there is no service in process, so nothing else warms the index),
  and waits, bounded by `--ready-timeout` (default 1800 s), until `search_memory` returns a result and
  `recall_context` answers instead of abstaining as warming or unavailable. The manifest records the wait
  and the final probe states. A run that never became ready is invalid and `reach-score` refuses it.
  The harness fingerprints the copied Records input before migrating it to the process's schema.
  It saves the reference map before the product runs. A capture without that map can be scored
  only while a copy of the vault matches its current-format fingerprint. Recapture older arms
  before using this version of the scorer.
- The profile is lexical unless `--embeddings` is given, which refuses to run when the model cannot load,
  so a lexical run is never labelled as embeddings. The manifest names the profile.
- The warm-up loads a semantic index but never builds one, so an embeddings run also takes
  `--embedding-seed $SEED`: an arm-shaped directory that `exomem index --vault $S` filled once, with
  `EXOMEM_STATE_ROOT=$SEED/state` and the capture's other isolation settings. The seed must hold the
  index of one vault, found by its contents rather than its path. Every arm copies the same index, and
  the manifest records its digest. The capture checks the copy with the indexer's dry run and verifies
  that a semantic query returns a hit before recording results. Build the seed in a fresh directory
  so that published chunks and the indexer's source-content coverage describe the same inputs.
- Each case gets one `recall_context` (`max_chars` 8000) and one `search_memory` (top 10, full detail).
  Raw results and timings stay in `captures.jsonl` under `$P`.
- `reach-score` reports, per case and per arm, the share of decisive references at A, at A or B, and
  found; the paired difference (candidate minus base) with a 95% bootstrap interval; base recall against
  base search; and what it could not decide. An interval that includes zero is "no change". It refuses
  arms with different cases, vault snapshots, Records collection coverage, or embeddings seeds when
  both use embeddings. If the test changes only the Records input, pass `--records-variant` to declare
  the change. Pair captures that recorded the same digest versions. The report shows each Records
  input digest when the capture recorded it. Tier A (`recall_a`)
  and A or B (`recall_ab`) stay separate columns. Per-arm `record_keys` also reports how many exact
  keys could not be verified from the row identities in the reply.
- Both reach commands report, per arm and over every recall call of the cases file, the no-regression
  gate's inputs: `recall_latency` (client-side p50, p95 and max in milliseconds over successful calls,
  with failed calls counted by kind and given no latency) and `recall_gaps` (the packets with a `missing`
  entry whose reason is `budget` or `lane_failed`, with their case ids; `lane_truncated` is a cap, not a gap).
- `reach-stability` selects control cases by ID from two captures of the same cases file. The control
  file can omit the answer keys and select a subset. For each query it reports the share of the base
  arm's served leads that the candidate still serves, both packets' sizes in bytes, both arms' recall
  latency and both arms' `missing` entries as `role:reason`, and lists every dropped lead in its report
  file under `$P`. Over all queries it reports the kept share's mean, median and minimum, and
  `latency_ratio`: the geometric mean of the per-query recall latency ratios (candidate over base) with a
  95% bootstrap interval. The arms run one after the other, so host load that drifts between them stays
  in the ratios.
- `tests/test_membench_parity_reach.py` covers the scorer on invented answers and the capture end to end.

## Degradation modes (recorded, never silent)

PDF artifacts are written by `membench.artifacts.pdf` (a text that does not fit one page is emitted as `pdf_unavailable` markdown and
listed in the manifest); a PNG needs Pillow (else `png_unavailable`); binary artifacts are never faked as text (title-only
capture, parity `degraded`); embeddings profiles are opt-in and may fail on
this machine (recorded env failure); model-backed answer/judge backends are
default-off and emit verbatim user-run commands when unavailable. An
environment fault marks a run INVALID — never a contender loss.
