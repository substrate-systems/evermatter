## Context

The serving process runs request threads, the collection store thread and whole-vault background passes in one CPython interpreter. They share one GIL. Slow requests under load fall into three classes.

1. **Python that holds the GIL.** Whole-vault background passes, such as the store corpus warm-up (`find.schedule_store_corpus_warm`) and the freshness reconcile (`file_watcher`, thread `kb-freshness-reconcile`), run as Python loops. Warm and maintenance threads share the process too, and D3's inventory names each one. Nothing caps the background threads' share of the process's CPU, so together they can take more of it than the request threads do. Some of them have no yield point, so `foreground_priority` cannot make them give way. Some reads run per-entry Python work over a whole collection. Activation's lexical stage runs admission over its candidates (`_request_admitted_paths`) and rebuilds admitted-page statistics when the admitted set or the catalogue changes. In the busy-thread conditions that D2's bar uses, spike 1's attribution found that stage's time outside the stages that a native call would replace (D2, Result).
2. **C code that releases the GIL and then waits to get it back.** A request thread releases the GIL around each short SQLite, numpy or file call. Beside a thread in class 1 it waits up to the switch interval to get the GIL back, once per call. `foreground_priority` and `runtime_resources` document this mechanism, and the service already shortens the switch interval (`EVERMATTER_GIL_SWITCH_INTERVAL_MS`). A stage that makes thousands of short calls pays the wait thousands of times. One long native call that keeps the GIL released, such as the encoder's forward pass, pays it once.
3. **Disk waits.** The store thread waits on WAL writes, commit syncs and checkpoints. Upload and request threads wait on page reads and appends, and memory pressure turns cached reads into disk reads. A change of language does not move this class. "Where store-mode disk waits come from" traces its sources.

A save also waits in the store queue. The store thread serves one turn at a time, so a save waits behind derivation, view and anchor turns before its own commit.

The store thread is one thread among many in the serving process. Moving the store out of the process therefore removes only part of the contention. The warm and maintenance threads keep competing with requests until each one yields or waits (D3).

## Goals / Non-Goals

**Goals**
- Requests keep priority over warm and maintenance work in the serving process, as the interim's contention drill measures it.
- Spike 1 finds which part of the lexical stage holds its time beside busy Python threads, so that a fix targets that part.
- Each step has a before and after measurement on the same workload and build, with repeats. A failed measurement stops the step.
- The simplest shape that meets the bars ships. Rust ships only where it beats the same shape in Python, spike 1's numpy arm, by a stated margin.

**Non-Goals**
- No rewrite of model-facing work: embeddings, reranking, OCR, ASR and media stay in Python.
- No port of governance or admission. `_request_admitted_paths` stays in Python.
- No Python fix of spike 1's targets beyond group 3 (D2, Result). Spike 1 stops. Its targets are Python-side: admission's per-request work, and the FTS5 match beside busy threads on an unspaced-script corpus. Group 3 (background work gives way to requests) is the lever for the match beside background work. The match under concurrent requests stays open. The admission fix lies outside this change. It has no issue or change yet, and its diagnosis left one design choice open.
- No change to the vocabulary registries, derivation parsing, or the MCP and HTTP surface.
- No change to the store schema, its migrations or the tokenizer.
- No store spike, store process, store command or store engine. `move-store-writer-out-of-process` carries them (D6).
- No change to find's `EVERMATTER_LEXICAL_BACKEND` values or to the ranking of unrestricted callers.
- No fix for disk waits or write volume. "Where store-mode disk waits come from" names their sources and the levers outside this change.
- No free-threaded interpreter (D4).

## Decisions

### D1. Native code in the serving process opens no SQLite file

A native stage may run in the serving process as a PyO3 module. It must release the GIL for its whole call and open no SQLite file. Spike 1's native candidate (D2) was such a module, on a diagnostic branch only. This change ships no native module, so it adds no build check for SQLite links.

Reasons:
- **SQLite copies.** CPython reads the store through its built-in `sqlite3` module. A PyO3 module with rusqlite would bring a second SQLite library into the same process, opening the same files. SQLite's "How To Corrupt An SQLite Database File" names multiple copies of SQLite in one application as a cause of lost POSIX locks and corruption.
- **GIL.** A module that calls back into Python for governance, the registries or a SQLite read takes the GIL back at each call. That is class 2 again.

A Rust store would therefore run as a separate process, never as a module in the serving process. `move-store-writer-out-of-process` measures that shape (D6).

Alternatives considered:
- **PyO3 module with rusqlite.** Rejected for the two SQLite copies.
- **PyO3 module that reads through Python's connections.** Rejected: every SQLite call goes back through the GIL.

### D2. Spike 1 attributes the lexical stage's time, then builds natively only what holds it

Spike 1 stopped at task 1.3, and no candidate ships. The rules below describe the spike as run, and the Result at the end of this decision states the outcome.

**Attribution first.** The harness `scripts/activation_lexical_latency.py` calls `working_set_runtime.lexical_evidence` with no query context on a file-mode vault. That path ranks on the catalogue through the FTS5 rung and never builds admitted statistics. A store-mode vault ranks on admission instead: `request_admission` turns catalogue ranking off when a policy, a collection-store route, a bound writer or a tombstone exists. So the spike first does three things:
1. It adds sub-spans inside `lexical.query` for admission, catalogue rows, the FTS5 match, statistics, postings and scoring.
2. It adds a store-mode arm with a restricted caller to the harness, so that ranking runs on admission.
3. It reads the sub-spans on both harness arms. After the sub-spans ship in a release, it also reads them on the personal service's live spans.

Only the restricted store arm decides whether to build a native candidate. File mode times a different ranking path. Its match span includes catalogue scoring and corroboration. Compare corresponding spans only when the trace covers them and the catalogue queries are identifiable. A live trace can omit shorter spans and include a carry query in the lexical total. Mark attribution incomplete when a span or its query population cannot be established. Never infer zero time or a reason to stop from that gap.

The native call covers only the sub-spans that hold the time. Admission is governance and stays in Python. The FTS5 match is a loop of short SQLite steps, which a native postings store does not remove. When admission or the match holds the time, the spike stops before any native build. It then reports that part as the target of a Python fix outside this change.

**Native scope.** When statistics, postings or scoring hold the time, one PyO3 call takes their work. It takes the query's stems, the term budget, the filters, the candidates' page ids and an admitted-set handle. It returns ranked paths and scores, and it releases the GIL for its whole length. The native engine serves the admitted ranking only. Activation's restricted callers and find's restricted lexical lane share that ranking in `LexicalStore._bm25_query`. Catalogue ranking for unrestricted callers stays on its current rung. Candidate selection by the FTS5 match and the row exclusions stay in Python's SQLite.

**The numpy arm.** The spike also builds the same shape in Python. The numpy arm keeps in-memory postings for the admitted ranking as numeric arrays. It scores them in a few long numpy calls, which release the GIL while they run. It takes the same inputs as the native call. It keeps the rules below on stems, filters, admitted pages, scores, fallback and index builds. The native stage and the numpy arm are the spike's two candidates.

**The Python admitted ranking.** This change gives one name to today's ranking for restricted callers: the Python admitted ranking. It serves with `EVERMATTER_LEXICAL_BACKEND=auto`. It runs the FTS5 candidate match, then Python Okapi over the kept postings. It is not `EVERMATTER_LEXICAL_BACKEND=python`, which turns the lexical store off.

Each candidate keeps these rules:
- **The tokenizer stays in Python.** `bm25.tokenize` stems the query and every page. The native index takes stems, never text, so one tokenizer defines the stems.
- **The filters cross as data.** Python passes the term units, the corroboration tokens and groups, and the minimum matched terms that `score_counts` applies today. Rust never copies `bm25.run_content_stems`.
- **Scores use the caller's admitted pages only.** Document frequency, page count and average length cover the admitted pages. A page that the caller cannot see never moves a score. The `governance-kernel` spec requires this ("A read never uses a page's withheld state to choose its result").
- **Scores equal the Python admitted ranking.** That ranking matches `rank_bm25.BM25Okapi` 0.2.2 exactly, including the idf floor, which averages over the admitted vocabulary in first-seen order. The native scorer reproduces that order. tantivy's built-in BM25 uses another idf formula and whole-index statistics, so the spike uses a custom scorer either way. Find's restricted results therefore stay the same, and `find-recall-efficiency` needs no delta.
- **The fallback ranks the same way.** A missing module, a native error or a query pinned to another generation than the index holds goes to the Python admitted ranking. It computes the same Okapi figures, so a fallback never changes a ranking. The stage's span names the engine that served.
- **Small values cross the boundary.** The admitted set registers once per content digest and returns a handle, as `_admitted_statistics` caches today. Each query then crosses only stems, filters, a limit, the candidates' page ids and the handle.
- **The index follows the catalogue.** The native index applies each page change after the write of that page's lexical rows commits. It records the catalogue generation that it holds.
- **The index builds off the request path.** Python reads stored stems in bounded batches under `foreground_priority`, and a GIL-released native call indexes each batch. The Python admitted ranking serves until the build completes, so no whole-vault pass runs at start.
- **No SQLite in the module.** The index lives in memory or in a tantivy directory, never in a SQLite file.
- **A setting of its own.** `EVERMATTER_NATIVE_LEXICAL` takes `off` or `auto`. Find's `EVERMATTER_LEXICAL_BACKEND` keeps its values.

The spike builds the native postings store first as an in-memory index: term to sorted page ids with term frequencies, and per-page lengths. The alternative is tantivy's postings, when the native index fails criterion 6. The spike code lives on a diagnostic branch and is never merged as it is. A passing spike becomes the production tasks of group 2.

**Workload.** The corpora come from the harness only: the Zipf corpus at 4,000 and 20,000 pages, and the unspaced-script variant (`--script japanese`). Each corpus runs in the file-mode unrestricted arm and in the store-mode restricted arm. Each arm runs alone, beside 1, 2 and 4 busy pure-Python threads at the service's switch interval, and beside two upload threads. Each shape of each pair starts a fresh process with a new vault built from the same seed. It warms both shapes in the same order. Only the last condition writes. At the start of each query pass, both upload threads and the reader leave a barrier together. Each thread sends one file through the process's upload door. The file names and bytes depend on the seed, pass and thread index, never on elapsed time. The next pass waits for both results. The extra cold-cache pass runs only without uploads. Each comparison runs as five repeated A/B pairs in the order A1, B1, B2, A2, on a runner with no other declared load. The run builds its vaults in scratch and reads no real vault. The numbers stay in the owner's private evidence, and each task records its verdict per criterion.

**Metrics, before and after.** Each metric reports its spread across the repeats. Include every timed outcome in latency and every named turn in first-place accuracy. Report unavailable results separately. An interrupted or incomplete replay cannot qualify a candidate, even if its reported p95 improves. Require all scheduled turns to return available results in each compared condition. Require both uploads to succeed and run together during at least one timed query in each pass. Record those query indices per pass. Count a fallback as a served result for timing but never as a query the candidate served. Compare equivalent workloads and retain the same corpus, query sequence, ordering and load schedule across engines.
- The p50 and p95 of the stage and of each sub-span.
- The stage thread's CPU time and voluntary context switches.
- The share of queries that each candidate served.
- How often the named page ranks first.
- Each candidate's index update cost per page write, its first build time and its resident memory per vault.

**The bar.** Beside two busy threads, a candidate's p95 is at most a quarter of the `activation-live-warm` threshold in `src/evermatter/request_latency_contract.json`. Each figure is the median of five repeats.

**Criteria.** These hold for each candidate on the store-mode restricted arm:
1. **Contended time.** The candidate meets the bar. The numpy arm must also beat today's ranking beyond the spread. Its slowest repeated p95 must beat today's fastest on the same arm. The native stage's contended p95 is also at most 0.7 times the lower p95 of today's Python admitted ranking and the numpy arm.
2. The candidate's unloaded p50 is no worse than today's on the same arm, within the spread of the repeats.
3. The exact-ranking and withheld-page assertions of `tests/test_admitted_ranking_equivalence.py` pass against the candidate. A control that the candidate served replaces the two assertions that Python postings ran. The named-page-first rate is no worse than today's, within the spread.
4. The candidate's index update per page write is no slower than today's write of the same page's lexical rows.
5. The candidate serves at least 95% of the queries whose timing interval intersects the interval when both uploads are active. Count each such query once, including fallbacks in the denominator. A pass without a qualifying query invalidates that comparison.
6. **Memory and build time.** For each corpus, the candidate's index holds no more resident memory per vault than the Python kept postings at their slot bound, `bm25.POSTINGS_SLOTS_MAX`. A Cloud deployment serves many owners, so this cost repeats for every vault. The first build runs as a `foreground_priority.bulk()` pass and finishes within its progress floor. The Python admitted ranking serves every query until the build completes.

**Outcome.**
- When the numpy arm meets all six criteria, it ships as the Python fix (task 1.8), and group 2 stops.
- Otherwise the native stage goes on to group 2 only when it meets all six criteria.
- Otherwise neither candidate ships.

**Stop rule.** Group 2 does not start when attribution stops the spike, when the numpy arm ships, or when the native stage fails any criterion. Before archive, remove the native-only requirements from the `context-activation` delta. If the numpy arm ships, keep the shared ranking, index and fallback requirements as task 1.8 specifies. Otherwise remove the candidate requirements. Every requirement of the `software-release` delta leaves too: the companion wheels, the optional extra, the images' companion and the SQLite-link build check. When criterion 1's native ratio is above 0.7, other in-process native stages stop too. Spike 1's verdict does not gate `move-store-writer-out-of-process` (D6).

**Result.** Task 1.3's stop rule fired: in the busy-thread conditions that D2's bar uses, the attribution found the stage's time outside the stages that a native call would replace. Beside uploads, each catalogue change makes the stage recount its kept postings. That recount is a Python cache cost. The owner's private evidence names the sub-spans.

Spike 1 stops. Its targets are Python-side: admission's per-request work, and the FTS5 match beside busy threads on an unspaced-script corpus. Group 3 (background work gives way to requests) is the lever for the match beside background work. The match under concurrent requests stays open. The admission fix lies outside this change. It has no issue or change yet, and its diagnosis left one design choice open.

Both candidates exist only on the diagnostic branch, and task 1.4 records their parity check. Neither ran task 1.5's comparison, so neither met the criteria. The outcome:
- Neither candidate ships, and no native lexical stage ships.
- Group 2 does not start. Task 1.7 applied the stop rule, so this change keeps no `context-activation` or `software-release` delta.
- Nobody measured criterion 1's native ratio, so the stop rule does not stop other in-process native stages.
- Group 3, the Python interim, continues.

Alternatives considered:
- **Write acknowledgement first.** Rejected as the first spike. A save waits mostly in the store queue and then on disk. Neither changes with the language, and bounded derivation slices target the queue wait directly.
- **Native admission.** Rejected: admission is governance, which stays in Python.
- **tantivy's own BM25.** Rejected: whole-index statistics break the admitted-pages rule, and its idf formula changes every score.
- **Rust that reads the FTS5 sidecar.** Rejected: a second SQLite copy in the process (D1).

### D3. Background work gives way to requests now, in Python

`nice`, `ionice` and Windows priority classes act between processes. They do not act between threads under one GIL, because a low-priority thread that holds the GIL still blocks every other thread. `foreground_priority` lets a request run ahead of background work, but only at that work's yield points. A thread without yield points keeps its share whatever requests do. A native thread pool, such as an onnxruntime session's, runs outside the GIL and competes for cores instead.

**Inventory.** The interim starts with an inventory of every thread in the serving process other than request threads and the store thread. It covers whole-vault passes, warm-ups, maintenance threads and threads that replay deferred work. The thread names in the code include `exomem-working-set-warm`, `exomem-matrix-load`, `exomem-standby-warm`, the `exomem-due-state-*` threads, `exomem-store-vectors`, `exomem-write-intake` and `artifact-census`. For each thread, the inventory records four facts:
- what it reads and produces, and where its product lives;
- which locks a request can wait on while it runs;
- whether it has yield points, and how long one unit of its work runs;
- whether it drives a native thread pool.

**Treatments.** Each thread that runs a whole-vault pass, a warm-up, maintenance or a replay of deferred work then takes one or more of these treatments, and the inventory records the choice:
- **Yield.** A thread runs in `foreground_priority`'s bulk mode, with a yield point between units of work. A unit that runs too long splits. Every whole-vault step of the thread runs inside its bulk scope, because `yield_in_bulk` outside one returns at once. A thread that holds a mutation boundary never waits, so no writer queues behind a parked pass. Two stretches inside the store sweep's bulk scope still run without a yield: its read of known hashes and the loop after its walk. Three more stretches still lack a yield: the sweep's unowned pass, inside its bulk scope, which reads every stored page and lists the corpus; the activation index warm-up, which reads its whole stored catalogue in one transaction; and the query resolver warm-up's corpus listing and metadata prefetch. Task 3.2 splits all three. The context catalogue's fold already yields in its read phase, and the query resolver builds outside the lock that recalls wait on and yields over its rows.
- **Wait.** A thread whose work can start later starts after requests have been quiet for a gap (`bulk_free_since()`). It starts anyway when its maximum wait passes, and the maximum wait is its progress floor. A native pool for background work gets a bounded thread count, and each background batch waits at a yield point first.
- **Do less.** A warm-up that restarts after every change first coalesces its restarts or updates only what changed, before it gains yields: a yield moves its work, and the shared floor still gives that work its share. The warm-ups of one vault share one slot, and each warm-up keeps at most one pending build in it. A trigger replaces its warm-up's pending build, so the build that runs records the newest freshness key a trigger brought. A trigger while its warm-up's build runs leaves one rerun, because that build may have read past the save. A pending build is ready once its gap has passed since its own warm-up's last build ended, and the slot runs ready builds in the order they became ready. So what one warm-up serves lags a save by at most the rest of its own build running when the save lands, its gap, the build holding the slot when the gap ends, one build of each other warm-up and its own build. A cold build is ready at once, because its reader has nothing to serve until it lands: the warm-up was never built, a restricted caller answers warming while it lags, or a name-linked write is refused until the name lookup is rebuilt. A cold build waits only for the build holding the slot and one build of each other warm-up that became ready before it. Coalescing therefore does not apply to a reader that abstains on lag: while such a reader keeps asking during a stream of saves, its warm-ups run one build after another, each leaving at most one rerun, about as often as before coalescing. A build that brings a collection's declaration to recall has a shorter gap, without being cold: a person asks about a new list right after it was made, and a recall that does not list it reads as if the list did not exist. That build, and the fold and the map that follow it, each wait at most 2.5 seconds after their own last build (`SOON_COALESCE_SECONDS`), or the gap setting when that is shorter. Before, each of the three could wait out the whole gap. They make no running build give way. The short gap is per warm-up: it spaces one warm-up's builds, not the slot's. When the fold and the map together take longer than it while new lists keep coming, builds run back to back, and only the yields and the work-share floor keep recalls served. In a vault of files the commit of a new declaration asks for it, and beside a collection store the file watcher does. In store mode the derivation drain asks for any declaration it derives, a revise included, and so does the follow of the save core's commits. A declaration that only the periodic reconcile finds asks for none and waits as other pages do. The fold that a commit makes for a skill it names cannot serve here, because a named fold leaves collection declarations to the whole fold. Making a reader that abstains wait out the gap would turn that gap into warming answers. Builds cost freshness only: a reader that does not abstain serves what is stored and marks it stale. The gap setting is capped at 300 seconds, so a mistyped value cannot hold the maps behind for a session. The owner map keeps one pending build for all its families, so the bound covers the family whose trigger came last.
- **Stay.** A thread stays as it is only when a request needs its product at once, such as the semantic step of a store-mode warm-up, which refuses writes until it ends. A comment where the thread starts gives the reason.

The inventory lists the other threads, such as servers, timers, lease renewal and log writers, with no treatment. The store thread is outside this group; `move-store-writer-out-of-process` owns it. Its derivation turns, which have a deadline, yield between pages to a foreground request in flight; a batch that holds the allocation lock never yields. A request queued for the store thread releases a parked turn and keeps the next pages from parking, so a queued save waits only for the turn's slice to end, as it did before turns parked. The replica publisher and the projector are in it, and task 3.1 records their treatment.

No per-thread setting returns a treatment. A treatment only adds waits and bounds or does less of the same work. An incremental update must leave what a full rebuild leaves, and a test compares the two. A switch per thread would multiply the arms that each test must cover; an earlier release is the rollback.

A yield waits at most a fixed cap, then the pass works for a short slice. Past one grace wait, a pass alone waits at most a set share of its time, its progress floor. Passes that meet the same request share one floor, so together they work as one pass would. The wait share setting sets the floor of every pass that does not set a share of its own; the full lexical repair and the heading enrichment set their own.

**The child: deferred.** The child decision covers only work that reads the store. A compute-only job that needs no store moves to a separate process by `make-tool-calls-fast-on-large-vaults` D6 and its task 4.2, which keep their own rule. A supervised low-priority child process could run the sweep's detection walk, reading beside the store and reporting changed paths to the serving process. It is not built now. Yield and wait reach every whole-vault pass of this group in process, except those that stay, and the first measurements did not separate a pass that yields at its floor from the other causes of slow requests: requests compete with other requests and with the store thread, which no treatment here touches.

Task 3.3 decides, on the releases that carry every treatment of 3.2, from real calls on the owner's service, in one of two shapes. Both count the recalls over MCP from real clients that end with their budget spent and no leads. Seven days of ordinary traffic compare that share with the share over the seven days before those releases. A driven run makes at least 100 real recalls over MCP, one in flight at a time, and compares that share with a driven run of the same shape on an earlier release, which runs before the release that carries 3.2 installs. A driven run stops when the recall canary runs slower than its bar, to protect other clients, but its recalls and dumps still count. The next attempt on the same release runs at a comparable hour and pools with it, until the pooled run holds 100 recalls and the 20 dumps that condition 3 needs; conditions 1 and 2 count the pool's first 100 recalls, and later recalls count only toward the dumps. A stopped run with more than two such recalls within the pool's first 100 already crosses condition 1's line and decides that condition. A pool whose first 100 recalls hold two or fewer decides against the child without the 20 dumps. The driven baseline on the earlier release is reported beside the verdict, as the first-hour share is. A sampler reads each background thread's CPU every five seconds; a pass overlaps a call when its thread gained CPU in a sample inside the call. Thread dumps taken during slow calls show where each overlapping pass was. The child is built for the detection walk when all three hold:
1. More than one recall in fifty ends with its budget spent and no leads.
2. The freshness pass overlapped more than half of those recalls.
3. The thread dumps place it in its detection walk, and it works rather than parks at a yield in at least half its floor's work share of them: a quarter for a pass alone at the default wait share, less for passes that share the floor. The count pools at least 20 dumps. A pass that only works its slice after each capped wait sits far below that line, and a pass held at its floor sits near its full share. Its import and settle loops stay in process with or without a child. A stretch without a yield is fixed with a yield instead. A pass released because a request awaited bulk work, which the same dumps show as a request thread stopped inside an `awaiting_bulk()` scope, is fixed by releasing only the awaited pass instead.

Otherwise the child is closed. The share in the first hour after an install is reported beside it, over at least three installs. Raising the wait share is not an alternative to the child, because it delays every background product. When conditions 1 and 3 hold for another pass instead, that pass's treatment is revisited first. A verdict to build opens a new change that carries the child's requirements before any child code: no store writer, every store connection read-only, reports over an inherited pipe, and a memory bound.

**Gate.** A contention drill on a scratch vault measures the interim before this change archives. It runs a fixed request mix alone, and then beside every inventoried thread at work. The mix holds an activation on the harness's store-mode restricted arm, a find and a save acknowledgement. The activation runs on the Zipf and the unspaced-script corpora, so a drill on one corpus alone cannot pass the interim. The interim passes when the drill shows two results over the median of five repeats:
1. Each request's p95 beside the background work is at most 1.5 times its p95 alone.
2. Every background job still finishes within its progress floor.

The nightly latency measurements run one repeat of the drill as a trend. Five-repeat runs happen only for a verdict (task 3.4), on manual dispatch, to spare the shared runner pool.

Bounded derivation slices and inventory memoisation ship first, as separate work: the records inventory cost fix (#4043). Today the slice checks its deadline between batches, so one slow batch can overrun its slice.

Alternatives considered:
- **Wait for Rust.** Rejected: the store thread is one thread among many, and this is the only lever that reaches the others within weeks.
- **Move only the store.** Rejected for the same reason: the warm and maintenance threads keep competing with requests.
- **A child for every whole-vault walk and build now.** Deferred to task 3.3's decision: it adds a process, its memory and a product file per build, for a gain that no measurement has yet shown beyond what yield and wait give.
- **A child that writes through the service's authenticated surface.** Rejected: a second write path for internal work, with attribution and idempotency to prove again.

### D4. Free-threaded CPython is not the lever today

A free-threaded interpreter would remove the GIL waits of classes 1 and 2 without Rust. The service's model stack does not support it yet. Several dependencies publish no free-threaded build, and three turn the GIL back on when imported. CPython turns the GIL back on when it imports an extension that does not declare support, and `sys._is_gil_enabled()` reports it. The package list is in "Free-threaded CPython path" below.

The check that reopens this decision: the service profile installs on a free-threaded interpreter, imports every module, and reports the GIL off. Task 3.5 ran it, and it failed: the profile does not install from wheels alone, and extensions in the service profile turn the GIL back on when imported (task 3.5). So this decision holds. `move-store-writer-out-of-process` runs it again before it builds a Rust store (D6). For an in-process extension module only, a free-threaded interpreter does not load abi3 wheels, so such a module in D5's companion would then need free-threaded builds too.

### D5. Native code would ship in an optional companion distribution

No native stage ships from this change (D2, Result), so it builds no companion distribution. This decision records what any native artefact shares, such as a store binary that `move-store-writer-out-of-process` builds if its Arm C wins. Only the abi3 line is specific to an in-process extension module.

Native code ships in a companion distribution, built with maturin. The main distribution names it as an extra, `evermatter[native]`. Its wheels cover manylinux and musllinux on x86_64 and aarch64, win_amd64 and macOS arm64. For an in-process extension module only, the PyO3 `abi3-py311` feature gives one wheel per platform for every supported Python. The main distribution's wheel stays pure on every platform, and its sdist needs no Rust toolchain.

PEP 508 markers cannot tell glibc from musl, so the main distribution never requires the companion through markers. The managed install adds the extra only when the platform's tags match a published companion wheel. It refuses to build the companion from source. A runtime probe reports a missing companion, and the Python path serves. Where no companion wheel exists for the platform, status says so instead. Platforms without a companion wheel keep the pure install: Linux armv7, Windows arm64, macOS x86_64, and glibc older than the manylinux baseline.

Every install path gets the companion the same way:
- **Images.** Every image target (lean, ml, cuda and cloud, for each architecture that it builds) installs the companion from the release's `build-artifacts` wheels through `--find-links`. Each image build refuses a source build of the companion. A contributor's `docker build .` without those wheels builds an image without the extra, which serves the Python path.
- **CI.** Each workflow builds the companion once per platform and passes the wheel to every job that installs the extra. Jobs that do not need it run `uv run --frozen` without the extra and build no Rust.
- **Worktrees.** A plain `uv sync` needs no Rust toolchain. A contributor who works on Rust builds the companion with maturin.
- **Licences.** The companion wheel carries the licence notices of its statically linked crates, generated at build time.

Alternatives considered:
- **A required companion with environment markers.** Rejected: on musl Linux the marker matches, the install resolves to the sdist, and it fails without a Rust toolchain.
- **One distribution built with maturin.** Rejected: its sdist would need a Rust toolchain on every platform without a wheel, so those platforms would stop installing.
- **A Rust builder stage in the images.** Rejected: the image would run bytes that release qualification never saw.

### D6. Spike 2 and the production store move to `move-store-writer-out-of-process`

This change kept one Rust spike on the lexical stage: spike 1 (D2). Attribution stopped it at task 1.3, so group 2 does not start. Spike 2 compares today's store thread with a Python and a Rust store process. `move-store-writer-out-of-process` holds spike 2, the production store and every point that this design found about them.

That change starts in two parts (its D1). Its Python arms wait for the bounded derivation slices and the disk code levers, which move today's baseline. Its Rust arm waits until keep-saves ships S2, because a Rust writer cannot win while every save runs whole. The production store follows only from spike 2's verdict.

Alternatives considered:
- **Keep spike 2 in this change.** Rejected: neither of its parts can start on this change's schedule, so this change would stay open for them.
- **Specify production cross-process semantics before measuring.** Rejected: each production rule would wait on a measurement that may remove the need for it.

## Where store-mode disk waits come from

Where other heavy writers share the filesystem, the store thread's disk waits can be waits on the filesystem's journal rather than on the device. On a journaling filesystem, each write that grows a file, allocates or frees blocks, or changes metadata needs a journal handle. When the journal has no room, the writer waits until the filesystem checkpoints it. Every process on that filesystem shares one journal. The store thread's wait then grows with the number of such writes that it makes, while its share of the written bytes can be small. A store on a volume of its own can show a different profile.

| Source of written bytes | Mechanism | After the single store (file mode retired, replica removed) |
|---|---|---|
| The store's own commits | Each commit appends its pages to the WAL, and `synchronous=FULL` syncs the WAL at every commit. Maintenance turns, such as derivation and views, commit as well as saves. | Leaves. This is the single store. It shrinks only with fewer written pages or other WAL settings. |
| WAL checkpoints | The store thread copies the WAL into the store file after its drains (`StoreServer._checkpoint`). A reset cuts the WAL back to `wal_limit_bytes()`. The next growth allocates those blocks again, and the next cut frees them again. | Leaves. |
| In-vault replica republication | After commits settle, the replica publisher writes a full copy of the collection tables into the vault, syncs it and renames it into place. Each publication writes the whole copy, whatever the commit's size. A held publication writes nothing. | Removes (`make-vault-store-canonical` D17). |
| Remaining file projection | The projector writes page files and originals into the vault through the held filesystem. The service writes an uploaded original several times on its way: spool, held upload, vault staging and publication. | Leaves. Store mode keeps the Markdown files as a generated view (`make-vault-store-canonical` D15), so the projector and the manifest importer stay, and originals stay files. |
| Derived indexes and state files | The vector index, media job state, due state and similar files beside the store take their own commits and syncs. A small database that the service opens per call creates and deletes its WAL and shared-memory files each time. A state file that the service rewrites whole writes all of it for each change. | Shrinks a little. Task 8.1 of `make-vault-store-canonical` deletes the sidecar-sync modules of its D9 (derived drain, deferred index, freshness, graph sync and their catch-up paths). The other derived files stay. |
| Other processes and swap | Every process that writes to the same filesystem uses the same journal. Memory pressure evicts the store's cached pages, so later reads go to disk. | Leaves. |

The completed single store therefore removes the replica's whole-copy writes and the file-mode sync machinery. It leaves the store's commits and checkpoints, the projection, most derived files and every other writer on the filesystem. A store process in either language writes through the same journal, with the same syncs, WAL bytes and checkpoints. Neither the single store nor this change removes journal waits on a filesystem that other work keeps busy.

These levers act on disk waits. They are separate work outside this change and cheaper than either spike:
- **A filesystem of its own.** Give the state root a filesystem with its own journal, or reduce the other writers on the shared one.
- **The WAL journal size limit.** Set it so that a reset no longer cuts the WAL back and frees blocks that the next growth allocates again.
- **Due state.** Stop rewriting the whole due-state file for each change.
- **Other state files.** Open a per-call sidecar database once, and stop rewriting other whole state files for each change.

The WAL journal size limit and the due-state lever are the disk code levers. They are cheaper than spike 2 and move its baseline. Spike item 10 of `move-store-writer-out-of-process` therefore runs every arm after they ship.

## Free-threaded CPython path

A free-threaded interpreter (3.14t) runs the service without the GIL only when every compiled dependency meets two conditions. It ships a free-threaded build, and each of its extension modules declares that it runs without the GIL. CPython turns the GIL back on for the whole process when it imports a module that does not declare it. Free-threaded CPython 3.14 does not load abi3 wheels, so an abi3-only package installs only from its sdist.

These pinned runtime dependencies block a free-threaded service on Linux x86_64 today:

| Package | Version | Blocker | Needed by |
|---|---|---|---|
| `safetensors` | 0.7.0 locked, 0.8.0 newest | abi3 wheels only; the sdist needs a Rust toolchain | `transformers`: the embedding, reranker and CLIP models |
| `opencv-python-headless` | 4.13.0.92 locked, 5.1.0.95 newest | abi3 wheels only | `rapidocr` in the `ocr-second-reader` extra |
| `pyclipper` | 1.4.0 | no free-threaded Linux wheel | `rapidocr` |
| `rawpy` | 0.28.0 | GIL builds only | the `image-codecs` extra |
| `ruamel.yaml.clib` | 0.2.15 | GIL builds only; `ruamel.yaml` 0.18.17 requires it before CPython 3.15 | `speechbrain` in the `diarization` extra |
| `tokenizers` | 0.22.2 locked, 0.23.3 newest | abi3 wheels only at the locked version; 0.23.3 ships a free-threaded wheel that keeps the GIL off | `transformers` and the `embeddings-onnx` extra |
| `lxml` | 6.1.1 locked, 6.2.1 checked | ships free-threaded wheels, but its import turns the GIL back on | `trafilatura`, `markitdown`, `python-pptx` and `odfdo` |
| `ctranslate2` | 4.8.0 locked, 4.9.2 checked | ships free-threaded wheels, but its import turns the GIL back on | `faster-whisper` in the `media` extra |

The other compiled dependencies checked keep the GIL off, including `numpy`, `scipy`, `onnxruntime`, `pydantic-core`, `cryptography` and `pillow`. `torch` declares GIL-free support in its source. `triton`, which `sentence-transformers` pulls in through `torch`, turns the GIL back on when imported (task 3.5). Nobody has checked the CUDA bindings. `protobuf`, `watchdog`, `pypdfium2`, `sqlite-vec` and the `nvidia-*` libraries install from pure or ABI-independent wheels. `PYTHON_GIL=0` forces the GIL off, but `lxml` and `ctranslate2` then run without the thread safety that they did not declare. None of this proves that the service's own code is safe without the GIL.

Once these packages ship, only a store process of its own keeps a case for Rust. It keeps the store's crashes out of the serving process and keeps one SQLite library per process, whatever the language.

The other parts have no case for Rust:
- **CPU cost in hot loops.** Free threading runs Python loops in parallel, but it does not make one call faster. Beside busy threads, in the conditions of D2's bar, spike 1 found the served stage's time outside statistics and scoring (D2, Result). A faster scorer would not move it there.
- **The GIL wait.** Free threading removes classes 1 and 2. A released C call no longer waits behind a busy Python thread, and background passes use more than one core. D1's GIL reason then addresses a problem that free threading also fixes.
- **Disk waits.** A Rust writer uses the same journal with the same syncs (class 3).

## Risks / Trade-offs

- **Attribution may find the time outside the native scope.** This risk occurred, so spike 1 stopped after attribution (D2, Result). Its cost was the sub-spans and the store-mode arm, which stay useful.
- **The store queue keeps its wait for now.** A save still waits behind derivation, view and anchor turns until `move-store-writer-out-of-process` acts. Bounded derivation slices, in the records inventory cost fix, cut that wait first.
- **Background work finishes later under load.** A yielding or waiting thread delivers its product later while requests run. Several passes beside a stream of requests each progress more slowly, because they share one floor. The floor bounds the delay, and status shows each pass's age.

## Migration Plan

1. Ship the interim (D3) and the records inventory cost fix. Run task 3.3's decision on the releases that carry every treatment, and the contention drill.
2. Ship the disk code levers as separate work.
3. Run spike 1's attribution. It stopped at task 1.3, so no native stage ships (D2, Result).
4. Run spike 2 in `move-store-writer-out-of-process`, on that change's own triggers (D6).
5. Roll back the interim with an earlier release.

## Open Questions

None in this change. `move-store-writer-out-of-process` holds the store's open points, including when a Python store engine would retire.
