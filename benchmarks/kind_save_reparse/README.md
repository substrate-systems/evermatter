# Re-parse after a kind or label save

OpenSpec tasks 3.4 and 3.5 of `promote-vocabulary-with-domain-registers`. A kind or label save
changes the semantic-language registry hash. A save that changes only kind and label heading data
starts no store pass: the next corpus build re-parses only the pages whose stored headings spell a
changed form. This drill measures how long that re-parse takes, how many pages it reaches, and what it
does to reads and saves while it runs.

## What it measures

One store-mode vault of generated pages (20,000 by default, the store load drill's size). Each page
is the load drill's page (`drill_page`) plus rich sections: one under a shipped kind, a quarter under
`Background`, a fifth under `Beleg` and a sixth under `Rationale`. The two registry saves take the
first two spellings over.

Five arms run in order on the same vault, each with a reader and a saver running at a fixed pace:

| Arm | What happens |
|---|---|
| `baseline-1` | No registry save. The load runs alone for a fixed time. |
| `kind-save` | The owner saves a kind with the heading alias `Background`. The drill takes the takeover preview, commits with its token, and waits until the registry is `current` again. |
| `baseline-2` | The baseline again, after the kind save's settle. |
| `label-save` | The same for a German label `Beleg` on a shipped kind. |
| `baseline-3` | The baseline again, after the label save's settle. |

First the drill waits until the projector has written the generated pages and the store thread has
derived them (`setup_drained_after_seconds`, null past `SETUP_DRAIN_CAP_SECONDS`). A settle with no
load then runs before each arm. It lasts at least `SETTLE_SECONDS` and at least as long as the longest
arm so far. The first settle records the vault's quiet state (`settle` line). Each later
settle reads, every `POLL_SECONDS`, what the store thread and the deferred index queue hold beyond that
state, from `vault_store.mode.status` and `index_sync.deferred_work_status`. It prints what was held
at its start and end and `drained_after_seconds`, the first time nothing more was held (null when
work was still held at the end). A save arm also prints `held_after_save`, read just after the commit.

A save arm lasts at least as long as the baseline, so a re-parse that a later read starts falls
inside it. Per arm it prints `reparsed`: the pages that the store pass derived (`store_pass_pages`) and
the generated pages that finished parsing with the saved registry (`corpus_reparsed_pages`).
It also reports how many expected pages completed and how many extra pages re-parsed.
The re-parse wall time starts with the registry operation. It ends at publication, or later if
the re-parse or store pass is still running. An arm in which nothing re-parsed prints a null time
and `reparse_deferred`.
Each arm prints the count, p25, p50, p75 and p95 of `search` (`ask_memory`), `read` (`read_memory`)
and `save` (`remember`) calls that completed entirely inside that window.
Save arms also report calls that overlapped the registry operation and re-parse. The verdict uses
those calls to check the budgets. Each window lists the calls that returned an error or a `notice`.
The first notice of each series is printed too. An arm that hits the cap prints `capped_at_seconds`
and a null re-parse time, never a partial figure. Its load then stops, the re-parse runs on alone, and
`finished_after_load_stopped_seconds` gives that remaining time. The last line uses two bars from
`src/evermatter/request_latency_contract.json`:

- `ordinary-write-warm` covers the save.
- `store-load-caller-later-read` covers the read, including the registry-pass state.

For a baseline that follows a save, the last line also says whether its settle drained
(`settle_drained`) and whether each series' p50 is at most the first baseline's p75
(`back_within_first_baseline_spread`). A capped or deferred re-parse leaves that arm's budget checks
unknown. A check with fewer than the required samples also reports `null`.

## Path it drives

The real served path, no mocks: the migration suite's store-mode vault, the service's own store
thread (`writer_lease.start_server_lifecycle`) and projector, and the public commands through
`writer_lease.invoke_command` as the owner. The re-parse is the corpus build's heading reuse
(`semantic_contract._HeadingReuse`), which parses again only the pages whose stored headings spell a
changed form; the registry command prepares it before the commit
(`writer_lease._prepare_heading_registry`). The drill also counts the store pass that derives every
stored page (`vault_store.derive.rederive_pages`); a kind or label save starts none. The corpus cache is
on, as in the service. Embeddings, media extraction and the file watcher are off, so the figures cover
the parse and derivation only.

## Run it

1. Use a checkout with the dev environment (the drill reuses the test fixtures).
2. Create a scratch root and point the state and temp directories at it.
3. Run `python benchmarks/kind_save_reparse/reparse_drill.py`.
4. Delete the scratch root.

Settings, all environment variables with the prefix `EXOMEM_REPARSE_DRILL_`: `PAGES` (20000),
`BASELINE_SECONDS` (90), `SETTLE_SECONDS` (the baseline's length), `POLL_SECONDS` (1),
`SETUP_DRAIN_CAP_SECONDS` (1800),
`ARM_CAP_SECONDS` (900, the cap on each re-parse arm and on the wait after a load stops),
`REBUILDING_PROBE_SECONDS` (10, how long a save arm waits for a store pass to start), `READ_PAUSE` (0.1)
and `SAVE_PAUSE` (0.5) in seconds between calls, `MAX_SAMPLES` (3000, per series).

Measured timings are not stored in the repository.
