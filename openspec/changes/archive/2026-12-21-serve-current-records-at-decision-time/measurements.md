# Measurements: serve current records at decision time

This file holds the runs behind task 4.6 and the check that stands in for task 4.5.

## Task 4.6: before and after on one instrument

### Verdict

End-to-end recall p95 on every turn and at both sizes, and `query_records` p95 with the row-age lookup, stay within the spread between rounds. The records spans on the strong and weak turns stay within it too.

One span is slower by the task's rule: the link lookup (`activation.records_links`) that runs on each recall whose packet has a lead. On the page turn, base does no Records work, so any fixed cost there counts as slower. The fix below shrinks that cost, and the size of the collection does not change it. The change ships with what is left (task 4.6 states the ruling). The next cut would pass the request's own index token and caller view into the step, which changes the activation stage's interface.

The timings of each run are kept as private evidence. The commands below reproduce them.

### The fix

Before the fix, `WorkingSetIndex.token()` opened and prepared a new index connection on each call. Its schema check recomputed `semantic_language_registry.beside_headings_digest`. That path took most of `_linked`'s time under cProfile.

- The step keeps the digest once per registry instance. A registry is frozen, and a registry change builds a new instance, so the memo cannot outlive it. The existing test `test_a_kind_save_keeps_the_working_set_rows_and_a_category_save_clears_them` fails when the memo outlives a category save.
- It adds `working_set_index.read_token`. It reads the sidecar's token without preparing the index, and `working_set_runtime.identity_for` uses it as well.
- It ends the lookup early when no name that a lead links to can name a published collection. The lookup then resolves no names and opens no store.
- It opens the store snapshot with what is left of the step's own bound. Before, the snapshot took the guard's reserve off a second time and came out empty.
- It skips a lead whose anchor has no page. Before, the lookup read the vault folder as a page and logged a failure. The task 4.5 replacement run found it. This commit removes work, and it was not timed apart.

### Commits

- Base: `dd5cd2fe90`, the `main` commit that the measurements ran against.
- After the fix: this pull request's product code.
- Before the fix: an earlier commit of this branch, kept with the private run.

### Instrument

`benchmarks/records_recall/latency.py` builds one vault per release and size from `tests/fixtures`. It adds a store-held Records collection, "Depot stock", with a declared index on its date field. Each process times four recall turns and one query, 20 samples each, after one unmeasured warm-up:

- `recall_strong`: "Depot stock", which names the collection.
- `recall_weak`: "check the depot", which reaches it as a partial match.
- `recall_page`: "percentage-based feature flag rollout", which reaches one fixture page and no collection.
- `recall_none`: "What are the Cargo Sled constraints?", which reaches nothing.
- `query_records`: `record_memory` with `action: query` and the block's own order, newest `observed_on` first.

Each recall sample drops the packet cache first, so every sample builds its packet. The records span is `working_set.records` plus `activation.records_links`; base has no link span. Charged characters are `used_chars` plus the part of the block charged outside it. Packet bytes are the UTF-8 length of the compact JSON packet.

The runs used the project's locked environment, under `nice`, on a host that ran other work, so the spread between rounds is large. Spread is the range of the per-round p95 values divided by their median. A p95 change is slower when it exceeds the larger of 5% and either arm's spread.

### Commands

In these commands, `<clone>` is a clone of this repository, and the current folder is a scratch folder outside it. `latency.py` is a copy of `<clone>/benchmarks/records_recall/latency.py`.

1. Extract the base source: `git -C <clone> archive dd5cd2fe90 src | tar -x -C base-src`.
2. Extract the source after the fix: `git -C <clone> archive <head> src | tar -x -C fixed-src`, where `<head>` is this pull request's head.
3. Extract the fixture vault: `git -C <clone> archive <head> tests/fixtures | tar -x -C fixture`.
4. For each arm and each size of 5000 and 100000, build its vault: `python latency.py build --src <arm>-src/src --fixture fixture/tests/fixtures --root built-<arm>-<rows> --rows <rows>`.
5. For rounds 1 to 8, run base first in odd rounds and the other arm first in even rounds: `python latency.py measure --src <arm>-src/src --root built-<arm>-<rows> --label <arm> --samples 20 --out runs/<arm>-<rows>-r<round>.json`.
6. Compare the arms: `python latency.py compare --base runs/base-*.json --head runs/fixed-*.json`.

Each run pairs base with the arm after the fix. The comparison prints each turn's p50 and p95 per arm, the spread between rounds and the verdict.

### Size of each packet

On the strong turn the head serves the same rows in the same order and charges the block outside `used_chars`, as the design states; each served row now carries its `changed` time, so the packet grows by that field. The weak, page and no-lead turns are unchanged. `query_records` returns the same rows on both arms, and on head every row carries `changed`.

## Task 4.5: page leads on every committed query

### The recall owner's control queries

Not run. `recall_parity` keeps its sampled queries outside the repository, so this check cannot run from it. It stays with the recall owner.

### The check that stands in for it

`latency.py leads` recalls every query that the repository's committed query sets hold, on one built vault of 5,000 rows: the fixture vault plus "Depot stock". It runs under the owner's scope and drops the packet cache before each query. For each query it keeps the page leads that `commands._packet_leads` lists and the refs of the turn slice, in order. `latency.py compare-leads` then reports each query that lost a ref, moved one or gained one.

The queries come from these sets, 223 after duplicates are removed:

- The four turns of the latency instrument.
- `tests/golden/queries.yaml`, `queries_multilingual.yaml` and `queries_multilingual_twins.yaml`.
- The `turn` and `reminder_turn` strings of `benchmarks/epistemic/corpora/context_activation.py`.
- The queries of `benchmarks/recall-latency/cases.json`.

The commands use the folders of the task 4.6 commands:

1. For each copy `base-a`, `base-b`, `fixed-a` and `fixed-b`, build its vault from its arm's source: `python latency.py build --src <arm>-src/src --fixture fixture/tests/fixtures --root leads/built-<copy> --rows 5000`.
2. For each copy, recall every query: `python latency.py leads --src <arm>-src/src --root leads/built-<copy> --repo <clone> --label <copy> --out leads/<copy>.json`.
3. Compare two copies: `python latency.py compare-leads --base leads/<copy>.json --head leads/<other copy>.json`.

The `final-a` copy reuses the vault of `fixed-a` with this pull request's source.

### Result

Every pair of copies (base against base, head against head, and base against head) returns the same page leads and the same slice for every committed query: no lead is lost, moved or gained. Only the two turns that name the collection get a Records block, on both arms, and their leads do not change. No other committed query leads to a page that links to a Records collection on this vault, so the run shows no case where a Records block takes room from a page lead.

This check does not replace the private run: the committed queries are written for the fixture vault.
