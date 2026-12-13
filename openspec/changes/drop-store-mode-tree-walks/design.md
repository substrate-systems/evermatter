## Context

In store mode the vault store holds every page's bytes, and Markdown files are a projection. Some Markdown files stay outside the store. This design calls them unowned files. `ownership.classify_by_rule` (`src/evermatter/vault_store/ownership.py:124-156`) decides ownership from the path alone, with no I/O. Below the managed root it gives `NONE` to a path with a dot-named component (rule 2), to a Syncthing conflict copy (rule 3), to a collection layer (rule 4) and to a reserved family that the store does not keep (rule 5). Every path outside the managed root is `NONE` (rule 1).

`ownership.owns_folder` (`vault_store/ownership.py:207-223`) applies the same rules to a folder. A folder is owned when it lies below the managed root, or is that root, and no dot-named component, collection layer or reserved family takes it. It does no I/O. Below a folder that is not owned, nothing is owned. Each collection layer is one top-level folder of the managed root (`collection_profiles.py:31,43`; `collection_store/ownership.py:41-43`). The layers' names are fixed in code (`RECORDS_PROFILE` and `PLANNING_PROFILE`, `collection_profiles.py:29-50`), which is old debt under the vocabulary rule. This change reads ownership only through `owns_folder` and `classify` and adds no copy of the layers' names.

### The request walk

`find_corpus.corpus_sources` (`src/evermatter/find_corpus.py:614-636`) reads the stored pages in one snapshot query. It then calls `disk_walk(skip=...)` over the caller's whole tree, with `_store_owned_path` (`find_corpus.py:572-579`) as the skip test: a Markdown-named entry whose path `ownership.classify` gives `PAGE`. `StoreCorpus.other_paths` (`find_corpus.py:476-483`) makes the same walk for every caller of `corpus_paths` (`find_corpus.py:535-569`). The skip test only drops such an entry unstatted. The walk still lists every folder of the tree, owned or not, and its cost grows with the whole tree.

The callers are:

- through `corpus_pages` (`find_corpus.py:639`): `activation.py:79`, `audit.py:2826` and `memory_schema.py:2798`;
- through `corpus_sources`: `audit.py:3375` and `epistemic_graph.py:15790`;
- through `corpus_paths`: `find.py:1187`, `context_catalogue.py:998-1003` and `working_set_index.py:1410-1413` (both with `working_set_index._walk_kb`), `audit.py:3647`, `vault.py:11192`, `semantic_contract.py:6154`, `sidecar_repair.py:210`, `record_governance.py:1505`, `extraction_parts.py:769` and `tui/backend.py:498`.

Two census walks mirror the corpus, so a cached corpus is proved current: `semantic_contract._disk_page_census` (`semantic_contract.py:3255`) and `_build_identity_census` (`semantic_contract.py:6300`). In store mode both list the owned folders and skip each page path by the same path rule (`_store_census_owns`, `semantic_contract.py:3569-3579`, which returns `ownership.page_classifier()`).

Every caller therefore drops a page-by-path entry before it stats it. That is the one entry that a listing of an owned folder need not keep.

Many other modules call `walk_md` or `walk_vault_md` directly, not through `corpus_paths` or `corpus_sources`: for example `lexstore.py:9640`, `file_watcher.py:1922`, `freshness.py:2257`, `epistemic_graph.py:2107,2131`, `vault.py:9634,9677` and `vault_store/targets.py:146`, which skips the held pages with its own `skip=` set. Some of them need every page file, and none of them proves the page rows current through a census.

### The existing listing cache

`governance/artifact_census.py:195-312` already keeps per-process folder listings. `_directory_stamp` keys a folder by `os.stat`'s `(st_dev, st_ino, st_mtime_ns, st_ctime_ns)`; the change time is there because a tool that restores an old modification time cannot restore it. `_list_directory` takes the stamp before it lists and keeps an immutable `_Listing` of sorted file names and folder names; a symlinked folder is not walked, while a symlinked file stays among the file names because `is_file()` follows the link. A listing whose modification or change time lies within `vault.GENERATION_RACY_WINDOW_NS` of the walk has no stamp, so the next walk lists it again. `_walk_listings` reuses each listing whose stamp still matches. Two maps hold the results, each a least-recently-used map of at most eight entries (`_CENSUS_LIMIT`) under one lock: `_CENSUSES`, one artifact census per vault for the egress gate, and `_LISTINGS` (`artifact_census.py:526-547`), one map of listings per vault and start folder for `vault_listing`. `record_governance.py:2964` and `structured_collections.py:1900,1969` read `vault_listing` for collection discovery. Neither use has a guard against a filesystem whose folder times do not move.

### Three walks, three entry rules

- `find_corpus.walk_md` (`find_corpus.py:775-831`) walks the managed root. Its entry rule is `_classify_walk_entry` (`find_corpus.py:733-761`): the outside-the-managed-root test, the reserved registry, one `lstat` per entry, then `entry_kind` (`find_corpus.py:694-709`) and the name rule `walk_name_admits` (`find_corpus.py:764-772`). The name rule skips `EXCLUDED_DIR_NAMES`, the excluded prefixes and conflict copies. It enters a dot-named folder. `entry_kind` detects a junction with `os.path.isjunction`, which exists from Python 3.12, so on 3.11 `walk_md` enters a junction today.
- `vault.walk_vault_md` (`src/evermatter/vault.py:9256-9286`) walks the whole vault. Its entry rule is `_walk_vault_md_entry` (`vault.py:9206-9230`). It refuses a symlink and, on Windows, every reparse point (`vault._is_reparse`, `vault.py:1763-1765`, which reads `st_file_attributes` from the `lstat`), on every Python version.
- `working_set_index._walk_kb` (`src/evermatter/working_set_index.py:1080-1113`) walks the managed root for the activation index and the context catalogue. It skips dot-named entries and the convention's skip folders. It applies no entry kind: `entry.is_dir()` follows a symlinked folder, and it yields symlinks, hard-linked files, conflict copies and reserved files.

Each walk lists its anchor (start folder) with no entry test, and yields the listed spelling of each entry. `find_corpus.walk_entry_admits` (`find_corpus.py:846-888`) applies a walk's own entry rule to one path's ancestry through memoised listings.

On Windows, `os.lstat` and `DirEntry.stat(follow_symlinks=False)` report `st_file_attributes` and `st_reparse_tag` on every supported version; the listing's own stat costs no extra call there. `import_selection.py:33,162` and `install_names.py:69-70` already detect a junction from `st_reparse_tag`.

### Unowned Markdown below an owned folder

Inside an owned folder, only rule 2 leaves Markdown that a walk yields. Conflict copies (rule 3) fail every walk's name rule, and reserved families (rule 5) fail every walk's reserved test. The rule-2 class holds a dot-named Markdown file in an owned folder, and the Markdown below a dot-named folder in an owned folder. The extraction part writer makes most of the latter: `extraction_parts.folder_for` (`src/evermatter/extraction_parts.py:62-71`) puts parts 2 and on of a Source page `X.md` in `.X.parts/`. `make-vault-store-canonical` (tasks.md:33) treats these files as corpus inputs, and they stay corpus inputs. The walk reaches them only through their owned folder's listing, which is why a pruned read must still know each owned folder's entries.

### Part folders after a page move

When a Source page moves, the writer renames its dot part folder right after the commit. A kill before that rename leaves the folder at the old path, and the projector moves it later (`projector._move_parts`, `vault_store/projector.py:2004`). The projector moves it only to a free name: when a folder already holds the new name, the old folder stays where it is.

### Case spelling

`held_fs.vault_name_key` (`held_fs.py:58-66`) makes two names that differ only by case or Unicode form one vault name. On a case-folding filesystem (NTFS, APFS) an `lstat` of an old spelling still succeeds, so only a listing gives the disk's spelling.

### The periodic sweep and its owned walk

`file_watcher._sweep_store` (`file_watcher.py:2074-2101`) runs `Importer.sweep` (`vault_store/importer.py:346-398`) once per reconcile interval in a server process (D2, Scope), when a watcher runs. Its first traversal, `ownership.iter_owned` (`vault_store/ownership.py:226-302`), lists every owned folder with `os.scandir` and keeps the whole listing in memory while it judges the entries. The CLI builds no watcher, and a service with `EVERMATTER_DISABLE_FILE_WATCHER` set runs no sweep.

### Machine-local state

`state_paths.vault_state_dir` (`state_paths.py:372`) gives each vault's machine-local state folder, outside the vault. It may lie on the vault's volume or on another one.

### The read recorder

`record_store_reads` (`tests/test_vault_store_graph_readers.py:223`) watches `os.stat`, `os.lstat`, `os.scandir`, the open calls and the held filesystem's calls. It records an event only for an owned page path, so it does not see a walk today.

## Goals / Non-Goals

**Goals**

- A store-mode corpus read lists an owned folder only when its cached listing is stale. With no change in the vault, its listings and listed entries grow with the unowned part of the vault, and its stats grow with the owned folders.
- Every caller's output equals today's walk. A read serves cached listings only when the probe passed on the vault's own device and a whole comparison within the last reconcile interval found no mismatch (D3). Such a served read has today's freshness, whether or not a watcher runs. Every other read walks as today.
- On a filesystem whose directory times do not move with their entries, or where no probe can run, the cache never serves, visibly.
- The cache's memory has a stated bound per vault and per process.
- The census walks take the same walker and cache, so a cached corpus is proved against what the corpus reads.
- One walker serves every corpus caller, and each caller keeps its own name rule.
- A native sweep walker is a later decision with a stated gate.

**Non-Goals**

- File mode. Its walks, freshness keys and caches stay as they are. `_walk_kb` changes in both modes (D5).
- The importer, its rows, the sweep's traversals and the watcher's liveness. This change only hands the sweep's owned listings to the cache's check (D3).
- Caching unowned folders. The read lists them every time, as today (Open Questions).
- A listing kept across processes. The cache lives in the process that reads.
- Governance files. `_Governance` and `_access.yaml` stay disk-canonical. The artifact census and `vault_listing` keep their output and their full listings; they gain only the guard of D3.
- The direct callers of `walk_md` and `walk_vault_md` (Context). They keep their walk.
- Admission. A listed file passes admission before anything parses it, as today (`find_corpus.py:615-619`).

## Decisions

### D1. A store-mode read lists an owned folder only when its cached listing is stale

A store-mode corpus read walks as today, with one change in how it gets a folder's entries. For a folder that `owns_folder` owns, it asks the listing cache (D2). Only `corpus_paths`, `corpus_sources` and the two census walks hand the cache to the walker, and only in a server process (D2, Scope); a direct caller of `walk_md` or `walk_vault_md` passes none and walks as today. The cache answers from its entry when the folder's key is unchanged and the entry is not racy, and lists the folder otherwise. For a folder that is not owned, the read lists it, as today. The collection layers, the dot-named folders and, in a nested vault, the vault root and its entries outside the managed root are not owned, so the read lists them on every request.

The read reaches a folder only as today's walk does: from its parent's entries, judged by the caller's entry rule as a directory. The cache changes where entries come from, never which entries the rule admits. So the entry rule runs at every level: the managed root, when the anchor is the vault root, passes the caller's rule as an entry of the vault root before the read uses its listing, and a symlinked or reparse-point managed root is refused as `walk_vault_md` refuses it today. The anchor is listed with no entry test, as today, and the cache keys it by `os.stat`, which follows a link as the listing does.

**Keys.** A folder's key is the existing stamp, `(st_dev, st_ino, st_mtime_ns, st_ctime_ns)`. For every folder below the anchor, the key comes from an `os.lstat` of the path. For `walk_md` and `walk_vault_md` that is the call that the entry rule already makes for a folder entry, so a cached folder costs no extra call. The census walks make no such call today. `_disk_page_census`'s loose walk judges a folder by the listing's type alone on POSIX (`semantic_contract.py:3250-3256,3322-3331`). Its strict walk and `_build_identity_census` take `DirEntry.stat(follow_symlinks=False)`, which costs nothing on Windows but reports `st_ino` 0 there. So the census walks gain one `os.lstat` per owned folder: the loose walk on POSIX, and all three census walks on Windows. The trade still wins, because the `lstat` replaces a listing. For a real folder the key equals the `os.stat` that the artifact census takes. The key never comes from `DirEntry.stat(follow_symlinks=False)`, because on Windows it reports `st_ino` 0, which would leave every folder uncached. A folder whose `lstat` reports no inode (`st_ino` 0) is never cached; every read lists it.

**Ownership key.** A corpus entry is also keyed by `ownership._ownership_key()` (`vault_store/ownership.py:162-169`): the bound layout with its `unmanaged` names, the managed root's name, and the identities of the collection profiles and the reserved registry. The read takes that key once, from the same layout that it classifies by, as `page_classifier` does. An entry filled under another ownership key is stale, whatever its stamp. The stamp alone does not cover this. `classify` and `owns_folder` judge by the bound layout. `layout.managed_of` (`layout.py:323-346`) rereads `_Schema/vault-layout.yaml` in-process when its fingerprint moves, and the record's `unmanaged` list may name a top-level file as well as a folder (`layout.py:149-155`). `classify` and `owns_folder` read `kbdir.bound()`, which only `layout.bind` sets (`layout.py:355-365`), so an edit of the record takes effect for ownership when a server process rebinds the layout. The ownership key is taken from that same bound layout, so the cache follows ownership exactly: before the rebind both judge by the old record, and after it every corpus entry is stale. So an edit of the record, once bound, can turn a page file into an unowned file, or an owned folder into an unowned one, without moving any listed folder's time.

**Windows change time.** On Windows, Python 3.11 to 3.13 report the creation time as `st_ctime`, not the change time. There the key rests on the modification time, the inode and the device, and the comparison (D3) covers a tool that restores an old modification time.

**Racy entries.** The existing racy rule applies unchanged. When the read lists a folder, it takes the stamp before the listing. If the folder's modification or change time lies within `vault.GENERATION_RACY_WINDOW_NS` of the walk, a later change in the same timestamp tick could leave the key unchanged, so the listing has no stamp and the next read lists the folder again, as git does for an entry whose modification time is not older than its index. The window is one constant that covers the coarsest timestamp of a supported filesystem. A constant costs only extra listings of recently changed folders, and a measured resolution adds a probe that can be wrong.

**What a stale key covers.** A created, removed or renamed entry, a new or removed subfolder, a folder renamed by letter case and a folder replaced by another all move the parent's key, or give the path a new inode. The read then lists the parent, drops the cache entries below each name that left it, and meets each new name as a folder that the cache has not seen. A folder moved to a new path is a path that the cache has not seen, so the read lists it there.

**Freshness.** A served read stats every owned folder that it reaches, so a change that moves its folder's key shows at the next read, as today. A read serves only under D3's two conditions: the probe passed on the vault's own device, and a whole comparison within the last reconcile interval found no mismatch. Even then a folder is served only when the `st_dev` in its key equals the probed device; a folder on another filesystem mounted inside the vault (Linux and macOS mount points; Windows junctions are not walked) is listed on every read. The key already holds `st_dev`, so the check adds no I/O. Every other read lists as today. No watcher event is involved, so a server with its watcher disabled and the time before the seed sweep read as freshly as a server with a live watcher.

**Unchanged reads.** When `store_serves` is false (file mode), when the process is not a server process (a CLI command), when the cache is not `on` or its lease has lapsed (D3), or when the rollback setting turns it off, the read lists every folder as today.

Alternatives considered:

- **Serve the unowned files below owned folders from importer rows or a presence table.** Rejected after review. The importer's rows did not describe every file that the walk yields (non-UTF-8, unreadable and unindexable files), a new file appeared only after the watcher's latency, and the read depended on the watcher's liveness.
- **Prune and leave the rule-2 class out.** Rejected. Those files are corpus inputs, and a read that drops them changes what find and audit return.
- **A names-only walk of every owned folder.** Rejected. It still lists every folder of the tree each request.
- **A watcher-maintained listing.** Rejected. It depends on events arriving; a stat of each folder does not.

### D2. The listing cache

The cache is the technique of git's untracked cache, held in each server process's memory. It is the existing cache of `artifact_census` (Context), extended; the change adds no second cache.

**One module.** The cache's machinery (the stamp, `_list_directory`, `_walk_listings`, the maps, the lock and the guard of D3) moves from `governance/artifact_census.py` into its own module, `listing_cache.py`. The artifact census, `vault_listing` and the corpus walker import it. `find_corpus` then needs no import from the governance package, and the census keeps its API and output.

**Entry kinds.** A listing records which kind it is. The existing full kind keeps today's sorted file names and folder names, for the artifact census and `vault_listing`. The new corpus kind serves the corpus walker. Both kinds share the stamp, the racy rule, the lock and the guard.

**Corpus entry.** For each owned folder path a corpus entry holds the stamp and only the entries that a corpus walk can yield or must refuse, each with its name as `os.scandir` reported it and its listed kind:

- every folder, whatever its reparse tag;
- every link, of any name: a symlink and, on Windows, a junction or mount point, read from `st_reparse_tag` of `DirEntry.stat(follow_symlinks=False)`;
- every entry whose listed kind is neither a plain file nor a folder;
- every file with a Markdown suffix, by case-folded suffix, whose path `ownership.classify` does not give `PAGE`, whatever its reparse tag.

It keeps no other reparse point. A file reparse point without a Markdown suffix, such as a cloud placeholder or a deduplicated file, is neither yielded by a corpus walk nor an alias to the census, and a vault can hold many of them, which would fill the cap. So it keeps dot-named files and folders, part folders, conflict copies, non-page hard links, excluded names and reserved names, and each caller's entry rule still judges them. It holds no page, which every caller drops unstatted (Context), and no plain non-Markdown file, which no corpus walk yields and the census refuses only when it is an alias. The entry also holds one digest of every listed name, so the comparing read (D3) can detect a changed name that the entry does not hold.

**What stays fresh on every read.** The cached kind tells the read only how to treat a name. The caller's entry rule decides with a fresh call wherever today's rule makes one:

- a folder entry gets its `lstat` on every read; that call is its key (D1) and gives its current kind, so a folder that became a junction or a reparse point in place is refused at once;
- a file entry that the caller's name rule admits gets its `lstat` on every read, for its kind and link count, so a hard link made in another folder is refused at once.

When the fresh `lstat` and the cached kind disagree, the `lstat` decides. When the `lstat` fails as gone, the read lists the parent again.

**Concurrency.** Each listing is an immutable value that the cache replaces whole, as today. Readers on several threads read without a lock; the cache's lock serialises replacements. Two reads that list one folder at once store the same answer.

**Memory bound.** The corpus entries hold one stamp and one digest per owned folder that a read reached, and one name and kind per kept entry. They hold no page and no plain non-Markdown file, so their size grows with the owned folders and their kept entries, not with the files. Each vault's corpus entries have a cap on the folders plus the kept entries, the setting `EVERMATTER_LISTING_CACHE_MAX_ENTRIES`. Its default, 50,000, holds the native-walker fixture's folders (D6) ten times over. At the cap the cache stops admitting new folders: a folder that it does not hold is listed at every read, and a held folder whose key moved is replaced when the replacement fits and dropped when it does not. It evicts no folder within a vault. Least-recently-used eviction would fail here, because every read walks the folders in the same order: once the folders pass the cap, each read evicts every folder before its next use, and the hit rate falls to zero at once. A stopped admission keeps the hits on the folders held. The existing `_LISTINGS` map holds eight vault-and-start-folder pairs, not eight vaults (`artifact_census.py:526-545`). The corpus kind gets its own map, keyed by vault alone, with the same limit of eight and the least recently used vault evicted whole. That bounds the corpus entries at eight caps per process. Store status reports the hits and misses, and "cap reached" with its as-of time (D4).

**Scope.** Every long-lived server process on the vault takes the cache: the HTTP serving runtime, which `ServerRuntime.serves_upload_sessions` marks (`server_runtime.py:276-285`), and each stdio server. This design calls both a server process. Each server process holds its own cache, state, probe outcome, lease and counts in memory. Only a server process hands its cache to a corpus read and runs the probe (D3). Two server processes on one vault share only the vault's mismatch record (D3, D4). A CLI process passes no cache: its corpus reads walk as today, it runs no probe and no comparing read, and its output equals today's.

### D3. The cache turns itself off where directory times do not move

Some filesystems break the premise. Some network shares keep a folder's time fixed when another client changes its entries, or report it through an attribute cache that lags. A FUSE or cloud-drive mount can apply a change made on another machine without moving the local folder's time. A filesystem with a coarse timestamp can see two changes in one tick. Three checks cover them, in one guard in `listing_cache.py` that every user of the cache obeys.

**States.** Per server process and vault, the cache is `unproven`, `on`, `off` (with its reason) or `disabled` (the rollback setting, `EVERMATTER_DISABLE_LISTING_CACHE`). The corpus kind serves a listing only when the cache is `on` and its lease holds (below). In `unproven`, and in `on` without a lease, corpus reads list every owned folder as today. Every listing that such a read or a sweep makes fills the corpus entries and is compared with them, so evidence collects with no extra listing. In `off` and `disabled`, reads list as today and neither fill nor compare: no comparison can clear `off` (below), so filling would only cost memory and CPU. A read never writes state on the request thread: a mismatch that its own listing finds, and every state change and mismatch record write that follows, go to the guard's background thread, and the read lists as today. The full kind serves in `unproven` and `on`, as it serves today, and lists every folder in `off`, so the existing egress and collection uses gain the off switch without losing today's reuse.

**Leaving `unproven`.** Only a probe that passes on the vault's own device turns the cache `on`, and only while no mismatch record exists. A failed probe or any mismatch turns it `off`. The rollback setting turns it `disabled`. A whole comparison never turns it `on`. So a vault with no probe target, such as one on a FUSE, rclone, SMB, NFS or USB volume, stays `unproven`: it compares and never serves, which costs today's walk and never a wrong answer. The process keeps the vault root's `st_dev` on which its probe passed. When the vault root's `st_dev` later differs, the process returns to `unproven` and probes again.

**Startup probe.** Only a server process probes, each for itself. When it binds a store-mode vault at service start, it runs the probe on a background thread, off the request path; requests meanwhile read with the cache `unproven`, which lists as today. A CLI process passes no cache (D2) and never probes. The probe finds the vault's machine-local state folder (`state_paths.vault_state_dir`). When that folder is writable and on the vault's volume (equal `st_dev`), the probe uses its own probe subfolder there, named for the process, which nothing else writes and which it removes after the probe. It waits until that subfolder's modification time is older than the racy window, so a moved time is distinguishable from the last probe's. It then stats the subfolder, creates and removes one entry in it, and stats it again. It passes when the key moved, the inode is not 0, and the new modification time lies within the racy window of the local clock, which also bounds clock skew. A pass turns the cache `on`, unless a mismatch record (below) exists for the vault. A failure turns it `off`, with the probe's reason. When no such folder exists, the cache stays `unproven` and never serves, and no probe runs: on a FUSE or rclone mount, on an SMB or NFS share and on a USB volume the state folder lies on another `st_dev`. The probe never writes into the vault, so it makes no file event and nothing for a sync tool to copy.

**Racy rule.** D1's racy entries cover two changes within one tick on every filesystem.

**Comparison.** A comparison compares corpus entries only. It lists an owned folder, with a stat before and after the listing, and compares the digest of every fresh name with the corpus entry's digest for the path. It never compares a full listing. A full listing keeps a symlinked file among its file names because `is_file()` follows the link (`artifact_census.py:247`), so a link whose target disappears changes the file names while the folder's key stays, which a comparison would read as a mismatch. The digest covers the set of names, never their order or kind, and is one function in `listing_cache.py`. It is a mismatch when both stats equal the cached key, the cached entry is not racy, the folder's modification and change times are older than the racy window, and the digests differ. That can only happen when entries were created, removed or renamed without moving the folder's time. The full kind obeys the state that the corpus comparisons set.

- When a watcher runs, the sweep's owned walk (`ownership.iter_owned`) already lists every owned folder. It gains an optional listing callback. While the sweep runs in a server process, `file_watcher._sweep_store` passes the cache's comparison. After `move-store-hot-paths-to-rust` task 3.4 moves the sweep's walk into a child, the child hands back each owned folder's stats before and after its listing and its name digest with its report, and the server process compares them with its entries. The importer's judgements, rows and report do not change.
- When no sweep has compared within one reconcile interval (no watcher), the server process starts a comparing read in a child process, only while the cache is `on`, and only after a corpus read ran since the last comparison. So an idle vault, an `unproven` cache, whose reads compare as they list, and an `off` cache cost no periodic listing. The child binds the vault's layout, lists every owned folder, and returns the cross-process parts of the ownership key (the bound `Managed`, the managed root's name and the release) and, per folder, the stats before and after the listing and the name digest. It returns no `id()` part: `_ownership_key()` also holds `id(collection_profiles.PROFILES)` and `id(reserved_paths.internal_state_registry())`, which differ in a fresh interpreter, as in the `sensor_worker` pattern. The server process compares those cross-process parts with its own key, and the `id()` parts stay in-process. It compares the records on the guard's background thread, and discards them when the cross-process parts differ. The child holds no cache and writes no state. So the request process runs no reconcile walk, as `move-store-hot-paths-to-rust` task 3.4 requires ("The request process runs no reconcile walk"). Until a comparison completes, a read whose lease has lapsed lists as today. A CLI process passes no cache and runs no comparing read (D2).

**Cost of a comparison.** A comparison costs one extra `lstat` per listed owned folder: the stat after the listing, beside the key that the entry rule already took before it. The comparison cannot use the pre-listing `lstat` alone: a save that lands between that `lstat` and the `scandir` moves the key and adds a name, and a comparison without the second stat would read it as a mismatch.

**Lease.** A whole comparison is one that compared every owned folder. A whole comparison that found no mismatch gives the process a lease of one reconcile interval from its completion. A corpus read serves from the cache only while the cache is `on` and the lease holds. When the lease has lapsed, the read lists every owned folder as today, and its listings feed the comparison. A read that reached every owned folder is itself a whole comparison and renews the lease. So a lease costs one walk as today per idle gap, not one per read.

**Mismatch record.** Any mismatch turns the cache `off` at once in the process that found it. That process writes the vault's mismatch record with the vault root's `st_dev` (D4). Every server process honours the record. It reads the record at start, before a probe turns its cache `on`, and before each lease. A served read also reads it, as one `store_meta` row, and lists as today when it exists. A record turns that process's cache `off`. When two server processes disagree, the record wins: a process whose own comparisons found no mismatch stops serving at its next read once another process wrote the record. The record blocks every way to `on`. Two events clear it:

- the rollback setting's reset, which an operator runs;
- a passing probe while the vault root's `st_dev` differs from the record's: the vault now lies on another volume, and that volume holds a probe target and passes the probe. The process deletes the record only if it still holds what that process read, so a newer mismatch from another process stays.

A change of the vault root's `st_dev` alone never clears the record. FUSE, NFS and SMB mounts get a device number at mount time, and USB volumes get one in plug-in order, so a remount or a replug changes `st_dev` on exactly the mounts that the record protects, while the filesystem behaves as before. On those mounts the state folder lies on another `st_dev`, so no probe runs, and the record stays until the reset. A whole comparison never clears it either: a mismatch shows that changes can arrive without moving folder times, and a later comparison that sees none proves only that none arrived in its window. In `off`, every read lists every owned folder as today.

**Freshness guarantee.** A corpus read serves from the cache only when two conditions hold. The probe passed on the vault's own device in that process, and a whole comparison within the last reconcile interval found no mismatch. A folder is served only when the `st_dev` in its key equals the probed device, and any other folder is listed. On that device every created, removed or renamed entry moves its folder's key, as the probe showed, so a served read has today's freshness. Every other read lists as today. A vault with no probe target never serves, and a read after an idle gap or with a lapsed lease walks. The lease rechecks the premise every interval, and a mismatch record stops every process serving at its next read.

### D4. Each process reports its own cache; one record holds the vault's mismatch

Each server process reports its own cache in its own store status. A store status that a server process answers shows that process's in-memory values, read at the call, never values from `store_meta`:

- the state, the reason for `off`, and the time of the change;
- the probe's outcome, time and `st_dev`, or that no probe target exists;
- the last whole comparison's time and outcome, and whether the lease holds;
- the folders and entries held, and "cap reached" with the time it was first reached;
- the hits (folders served from the cache) and misses (owned folders listed) since the process started;
- the as-of time, which is the time of the status call.

Each value shows `unknown` before its first measurement, never 0.

The vault's mismatch record is its own `store_meta` key, `vault_store_listing_mismatch`, which no revision tracks, as `_record_unowned_sweep` writes its record (`vault_store/importer.py:1399-1424`). It holds the vault root's `st_dev`, the time of the mismatch and the folder that showed it. A process writes the record in one transaction from the guard's background thread, never a request thread. No process writes its state, counts or as-of time to `store_meta`. So no state write can replace the record, and two processes never overwrite each other's status. Every server process reads and honours the record (D3), and store status shows it in every process.

A store status from the CLI shows the mismatch record, or that none exists. It states that its own reads take no cache and that each server process reports its own cache state. It never reports its own cache as the vault's state. No table changes.

### D5. One walker serves every corpus caller

`find_corpus` gains one walker. It takes an anchor, an entry rule that answers "dir", "md" or nothing for one entry (the protocol that `walk_entry_admits` already reads), the `skip` test and an optional listing cache. `walk_md` and `walk_vault_md` pass on an optional cache keyword. In store mode only `corpus_paths`, `corpus_sources` and the two census walks set it; every other caller leaves it unset and walks as today (Context). `walk_md`, `walk_vault_md`, `_walk_kb` and the two census walks become that walker with their own entry rules.

Every store-mode walk applies `skip` to a Markdown name before it checks the entry's kind, so a folder named `X.md` is skipped today, and the shared walker keeps that order.

An entry rule is three parts, which each caller composes:

- its name rule. `walk_md` keeps `walk_name_admits`, with `EXCLUDED_DIR_NAMES`, the excluded prefixes and the conflict-copy test. `_walk_kb` keeps its own rule: it skips dot-named entries and the convention's skip folders, and it gains the conflict-copy test. `walk_vault_md` and each census keep their own;
- the reserved test;
- the kind test. `walk_md` and `_walk_kb` take `entry_kind`'s answer. `walk_vault_md` keeps its reparse-point rule. Each census keeps its own alias rule.

No caller adopts `_classify_walk_entry` whole, because it carries `walk_md`'s name rule, which enters dot-named folders.

**Walk order.** Each caller keeps its own walk order, and the walker yields a folder's entries in that order whether they come from a listing or from a cached entry. `_walk_kb` sorts each folder's entries by name and walks depth-first from a stack. Its order reaches its readers: `working_set_index` keeps an anchor's first `MAX_LINKS_PER_ANCHOR` links in walk order (`working_set_index.py:2053`). The parity tests (D7) compare order for such a caller and sets of paths for the others.

**Calls per entry.** The walker reads an entry's kind from the listing or the cache. It applies the name rule first. It then makes one `lstat` for a folder entry, for its kind and cache key, and for a file entry that the name rule admits, for its kind and link count. A folder entry here is any entry whose listed kind is a directory, a symlink, a reparse point or unknown, so an alias at any level still meets the caller's kind test. For the census walks the `lstat` of a folder entry is new (D1). It does not stat a plain file that the name rule refuses. The `lstat` decides the kind. So `walk_md`'s `on_error` no longer fires for a file that its name rule refuses, such as an unreadable attachment; such a file never held anything the walk yields.

**Junctions on every Python version.** `entry_kind` reads `st_reparse_tag` from the `lstat` that its caller already passes: on Windows a directory whose tag is `IO_REPARSE_TAG_MOUNT_POINT` is a junction, on every supported version, as `install_names.py:69-70` reads it. It drops `os.path.isjunction`, which makes its own `lstat`. So `walk_md` and `_walk_kb` stop entering a junction on Python 3.11 too, as they already do on 3.12 and later. The `windows-held-filesystem` CI job runs the junction case. That job runs only Python 3.13 (`ci.yml`, step "Native held-filesystem gate"), so the 3.11 case patches out `os.path.isjunction` inside the test, as `tests/test_import_selection.py` does, and checks that the walks still refuse the junction from `st_reparse_tag`.

`entry_kind` also serves `ownership.iter_owned` (`vault_store/ownership.py:291`) and `relayout/inventory.py:173,207,240`, so on Windows with Python 3.11 they change too. `iter_owned` skips a junction and reports it as `SkipReason.JUNCTION`, so the sweep stops importing pages below it; `importer._below_any` (`vault_store/importer.py:385,1475`) treats a stored page below a skipped entry as unread, so the sweep keeps it. The relayout inventory counts the junction as skipped and stops listing the files below it, as it already does on 3.12 and later.

**`_walk_kb` takes the shared reserved and kind tests.** `_kb_walk_member` (`working_set_index.py:1061-1077`) gains the conflict-copy and reserved tests, so a stored page is listed as its file would be. This fixes old debt in both modes. The activation index and the context catalogue stop following a symlinked folder, which can lead outside the vault. They stop listing symlinked files, hard-linked files, conflict copies and reserved files, which find and audit already leave out.

**The census walks.** `_disk_page_census` and `_build_identity_census` take the walker and the cache with their own entry rules. `_build_identity_census` still reads a hard-linked file, still fails closed on a file that it cannot read or decode, and still refuses the whole census when it meets an alias: its alias test runs on the fresh `lstat` of every folder and admitted file, at every level, cached or listed. The census and the read get each owned folder's entries from the same cache, so the census proves the cached corpus against what the read lists. When the cache is not `on`, both list as today.

`walk_entry_admits` keeps its own ancestry listings; it lists one path's ancestors, not a tree.

### D6. A native walker for the sweep is its own later decision

This change builds none. A later change may propose one only when it beats the same-shape Python traversal by a stated margin:

- The fixture holds 50,000 pages over at least 5,000 folders, built by the synthetic vault generator that `latency-measurements.yml` uses, with its folder fan-out stated. `scripts/latency_curve.py`'s default sizes stop at 5,000 pages. The store-mode work in `make-vault-store-canonical` already measures generated vaults of 20,000 pages, and a walker that wins only below that size buys nothing.
- The fixture runs on a CI runner, five repeats per arm, interleaved.
- The native traversal's median wall time is at most half the Python traversal's, and its slowest repeat beats the Python traversal's fastest.
- The same run shows that the traversal, not hashing or import, holds most of the sweep's time.

`move-store-hot-paths-to-rust`'s stop rule does not decide this walker: it stops other in-process native stages only when spike 1's native ratio is above 0.7. A later proposal states its own answer to that change's outcome.

**The sweep's traversals stay as they are.** An earlier version of this change merged the sweep's three traversals into one. That merge does not need the cache, but its parity rested on importer row rules (which unowned files keep lexical and identity rows) that this change no longer touches. It is dropped here, to keep this change to the read path, and is left to its own change.

### D7. Proof

The workflow that this change alters is a store-mode corpus read. The highest-level check is a find on a store-mode vault, repeated with no change in between, whose folder listings, folders only stated and listed entries the recorder counts, with results equal to today's walk.

- **Operation counts gate CI.** Count tests set every fixture folder's times older than the racy window, or inject the clock, so no folder is racy by accident of the test's speed. `record_store_reads` gains `listings` (folder and entry count), `stats` and `entries` events for every folder and path inside the vault, whatever the owner. Request tests run a find, an activation and an audit twice on an unchanged vault: the second run lists no owned folder and stats each owned folder once per corpus walk that it makes. At two vault sizes with the same unowned files, the second runs make the same numbers of `listings` and `entries` events, and `stats` grows with the owned folders only. After a file is created in one owned folder, the next run lists that folder and no other owned folder. Times never gate CI, as `find-recall-efficiency` requires ("Structural Scaling Is The CI Gate").
- **Parity.** For each of the five walks (`walk_md`, `walk_vault_md`, `_walk_kb` and both census walks), and once each through `corpus_paths` and `corpus_sources`, a test compares the cached read's output with today's walk. The callers only pass a walk function, so a test for each caller would repeat the walker tests. Each test compares on a cold cache and on a warm one, as sets of paths, and as sequences where the caller depends on walk order (`_walk_kb` and the activation index's link cap, D5), across: both managed-root layouts; an edit of `_Schema/vault-layout.yaml` that adds a top-level folder and a top-level file to `unmanaged`, with no listed folder's time moved, read once before and once after the server process rebinds the layout (`layout.bind`); collection layers; dot-named files and folders in the managed root and in owned folders; a folder named `X.md` at an owned path; a part folder with a surplus part, an orphan part folder and a raw-marked Source; the three cases of `_move_parts`; conflict copies; a hard link, and a hard link made in another folder after the cache was filled; excluded and reserved names; symlinked folders and files at every level, the managed root and the anchor included; new, removed and renamed subfolders; a folder replaced by another at the same path; an edit that keeps a file's size; and a racy folder changed twice within one tick, by an injected clock. The junction, reparse-point and case-variant cases run in the `windows-held-filesystem` CI job, on a case-folding filesystem: a junction at every level, on the job's Python 3.13 and on the 3.11 path with `os.path.isjunction` patched out, and a folder renamed by letter case, listed once, under the disk's spelling. The same job runs `iter_owned` and the relayout inventory over a junction below the managed root: both skip it, and a sweep keeps the stored pages below it. That job runs a fixed list of test files (`ci.yml`, step "Native held-filesystem gate"), so each new test module that it must run joins that list.
- **Direct callers.** A store-mode test runs one direct caller of `walk_vault_md`, `epistemic_graph._disk_vault_entries`, after a corpus read has filled the cache, and checks that it still yields the page files.
- **The guard over the existing uses.** A test turns a vault's cache `off` and checks that the artifact census and `vault_listing` list every folder and keep their output.
- **Self-disabling.** A test runs on a simulated filesystem whose folder times do not move: an injected stat keeps each folder's modification time fixed. The probe fails, and the cache reads `off`. A second test lets the probe pass, freezes the times afterwards, creates a dot-named file in an owned folder, and runs a sweep: the comparison finds the mismatch, the cache turns `off`, status shows the reason with its as-of time, and the next read lists the file. A third test checks that a later process honours the mismatch record: neither a passing probe nor a whole comparison turns the cache `on`, a new `st_dev` of the vault root with no probe target leaves the record, and only the rollback reset or a passing probe on the new `st_dev` clears it. A two-process test runs an HTTP runtime and a stdio server on one vault: after one writes the record, the other's next read lists as today and its cache turns `off`, and no write of either removes the record. A fourth test checks that a mismatch found by a read in `unproven` changes the state and writes the record off the request thread. A lease test checks that an `on` cache with no whole comparison in the last interval lists as today, that this read renews the lease when it reached every owned folder, and that the next read serves. A test without a sweep checks that a comparing read runs in a child process once the interval passed and a corpus read ran, only in `on`, and that none runs on an idle vault, in `unproven` or in `off`. A test checks that in `off` a read neither fills nor compares. A test checks that a vault with no watcher and no probe target stays `unproven` and never serves, even after whole comparisons that see changes with moved keys. A test checks that the probe runs on a background thread of each server process, and that a CLI process probes nothing and passes no cache.
- **Status.** A test reads `unknown` for each value before its first measurement, and each value with its as-of time after it. Two server processes on one vault each report their own state and counts. A CLI status shows the mismatch record and the CLI's statement about its own reads.
- **Timings.** `latency-measurements.yml` gains a non-gating store-mode trend for a repeated find on the synthetic vault. Measured numbers stay in the owner's private evidence.

## Risks / Trade-offs

- **The premise can fail on a filesystem.** The probe on the vault's own device, the racy rule, the comparison and the lease cover it (D3). A read serves only on a probed volume within a lease, and a mismatch record stops every process serving at its next read. Off costs today's walk, never a wrong answer.
- **A lease lapses.** After an idle gap, and while a sweep pass runs past the interval, reads list as today until a whole comparison renews the lease. That costs today's walk, never a wrong answer.
- **Each server process holds its own cache.** An HTTP runtime and a stdio server on one vault each fill, probe and compare, so memory and comparisons scale with the server processes. They share only the mismatch record.
- **Every read still stats every owned folder.** Stats grow with the owned folders: one `lstat` per owned folder per corpus walk, so a request that runs find and proves its corpus by both census walks stats each owned folder up to three times. `walk_md` and `walk_vault_md` already make that `lstat`. The census walks gain it: the loose census walk on POSIX, and all three census walks on Windows (D1). The listings and the listed entries are what this change removes. Task 1.1b measures this floor on Linux and in the Windows CI job, where a stat costs more.
- **Unowned subtrees are listed on every read**, as today: the collection layers, part folders and other dot-named folders. Their cost grows with the unowned part of the vault.
- **Memory.** The corpus entries hold folders, links, entries of unknown kind and non-page Markdown in owned folders, bounded per vault and by the eight-vault limit (D2). At the cap, the folders not held are listed on every read, as today, and status says "cap reached"; that costs listings, not correctness.
- **The comparison without a sweep costs one full listing of the owned folders per interval**, in a child process, at today's cost, and only while the cache is `on` and corpus reads arrive.
- **The artifact census and `vault_listing` stop reusing listings in `off`** (D3). That costs a full walk per call on a vault whose folder times do not move, where reuse was unsafe.
- **Junctions on Windows with Python 3.11 in the sweep and the relayout inventory** (D5): pages below a junction stop being imported; their stored pages stay.
- **`walk_md` stats fewer entries** (D5): an unreadable entry that the name rule refuses no longer reaches `on_error`.
- **Junctions on Python 3.11** (D5): `walk_md` and `_walk_kb` stop entering them, as on later versions.
- **`_walk_kb` drops entries in file mode too** (D5). The activation index and context catalogue lose symlinked, hard-linked, conflict-copy and reserved entries. Find never listed them.
- **Parity drift.** A later change to `owns_folder`, to `classify` or to a caller's entry rule changes what the cache must keep. The parity tests fail on any such drift.
- **Scale.** On an unchanged vault a request lists the unowned folders, stats each owned folder once per corpus walk and each admitted non-page file once, and lists only the owned folders that changed. The cache's memory is bounded per vault and per process. The sweep stays one pass over the tree per interval, off the request path; its hashing of every page per run is old debt that this change does not touch.

## Migration Plan

The change ships in two pull requests, split for a rollout reason: the cache must collect seven days of evidence on real filesystems before it serves a read.

1. The first pull request ships the shared walker, the junction test, `_walk_kb`'s entry rule, the parity tests, and the cache in comparison mode only. Reads and sweeps fill and compare the cache, the probe runs, the mismatch record is written and status reports it, but no state serves a corpus listing. The full kind gains the guard in this step. Its user note says that the activation index and the context catalogue no longer list symlinked, hard-linked, conflict-copy and reserved files, and that a junction is skipped on every Python version. The walker ships with the comparison mode, because it has no rollout or rollback reason of its own.
2. The second pull request lets the `on` state serve corpus listings, with the count tests, the rollback setting and the store-mode trend in `latency-measurements.yml`, which compares serving reads with today's walk. It starts after seven days of comparison-only evidence: the owner's service's status, read at least daily, shows whole comparisons with no mismatch and no mismatch record, including folders whose names changed with a moved key. Every run of the Windows CI job over those seven days shows the same. It adds its own user note, because a person notices faster recall on a large vault.

The cache holds nothing across processes but the mismatch record, which a release before it ignores. Rollback, to an earlier release or to file mode, needs nothing.

## Open Questions

- Unowned subtrees could take the same cache. The mechanism is the same, but this change keeps the read's change to owned folders. Deferred until the trend shows how much of a cached read the unowned listings hold.
- A CLI command passes no cache, so it gains nothing. Sharing listings across processes needs a store for them and its own freshness proof. Deferred.
