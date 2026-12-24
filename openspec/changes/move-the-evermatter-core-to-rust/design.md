## Context

An earlier change built Rust index tables that Python fed and followed. `move-store-hot-paths-to-rust` attributed the lexical stage and stopped, because the time sat outside the stages that a native call would replace. Both kept Python in charge of the command. Moving a stage leaves the crossings, the governance work and the interpreter wait where they were.

The interpreter wait is only one cost. Some passes do work that grows with the vault, and a port of such a pass stays slow in any language.

## Goals / Non-Goals

**Goals**
- Every sub-second command meets its latency row on the installed service, and stays there.
- A caller sees the same result from the core as from Python, including what a caller may not see.
- Every step before the last one can be undone by a setting.

**Non-Goals**
- No rewrite of the media pipelines, model-driven curation, the connectors or the terminal interface.
- No new product behaviour. A piece that must change behaviour names the change in its own proposal.
- No port of one-time migrations, file-mode synchronisation or measurement code. A piece ports what its commands need, not a module's line count.

## Decisions

### D1. Whole commands move, not stages

A command moves with everything between its arguments and its reply. No Python command commits rows through the Rust writer.

Reads 1 still ships with four kinds of help from Python. The door sends the first three with the request, and adds the last one to the reply:
- **Facts of its own process and release.** The caller and what the policy and the access rules say of that caller, the vault's root and layout, the names, limits and texts that Python's code holds, the owner's day, and how many of the caller's saves still wait.
- **Finished members of the list of collections.** The manifests that cannot be read, the older trackers, the count of notes that wait for a row, and the route to the contract.
- **The release decision for records.** Python's policy kernel computes whether the caller may see every collection whole (`released`), and what deletions took back (`tombstones`). The engine applies both, and the door checks the governance digest again before the receipt. That check is what protects the rows, and it stays until the kernel is in the core.
- **The note on coverage of a continued query.** It says that the first page tells how complete a connected collection is.

None of them ranks or chooses, and only `released` and `tombstones` decide a release. Where the facts leave room for a decision, the engine refuses, and the door's release step decides again on the finished reply. Each one moves into the core before Python's core paths retire.

One block needs a list that Python still makes: `relevant_due_refs` in `recall_context`. The worker computes which items are due, and the door holds a copy of its list (D10, *Recall state*). Nothing asks the worker during a recall.
- The engine asks the door once for each recall, with all reached pages in one frame, and the door answers from its copy.
- The wait has its own limit. When it ends without an answer, Python serves the whole recall under the refusal `due_rows_late`. The reply never leaves the block out on its own, because a missing block reads as "nothing is due".
- The answer carries the commit that the due list covers. When a later commit touches what the list is made from, the engine refuses with `due_state_behind`.
- The engine's status counts the questions, the late answers and the time they take, so that the shadow shows their cost.

The computation of the list has to move to Rust before the retirement piece removes a Python core path.

Alternative rejected: a PyO3 module in the serving process. It shares the interpreter lock. It also brings a second SQLite library into a process that already has the store open, which SQLite names as a cause of corruption.

### D2. The core is one process, and models run outside it

The core owns the writer, the indexes, governance and, at the end, the only listener. The encoder, the reranker and the Python extension run as supervised children. A model crash then cannot stop the writer or the listener.

### D3. Python is the oracle and the undo

Each command has a switch with three positions: `off`, `shadow` and `on`. A setting of the service holds the position of each command (D10).
- **Reads** run in shadow beside Python on live requests, and offline on a fixed corpus. The conformance scoreboard scores each case as matched, a difference with its class, or not served or not compared, with the reason. D10 says which results allow a switch.
- **Writes** never run in live shadow, because a rehearsed write would hold the store's write lock twice. A write command runs on twin fixture vaults instead. The canonical rows, the derived rows and the receipt content must be equal.
- A difference in what a caller may see blocks the switch.

**What CI catches.** A pull request runs the scoreboard only when it changes a path in `NATIVE_PATHS` (`scripts/ci_change_scope.py`): the engine, the door and a few modules that they share with Python. The next Full run on `main` catches any other change to Python's read path. A release needs a passing Full run, so such a change can reach `main` and no release.

### D4. One stored format, and a takeover that a drill proves

Both implementations read and write one schema version. Expression indexes in the store call a registered function, so the core carries an exact copy of it. A test compares the two on stored values and on generated edge cases before the core opens those indexes.

A drill runs before each release that touches the writer. The Rust writer runs a sequence of writes, Python takes the store over, its chain verifier and an integrity check pass, and Python serves the next write.

### D5. The writer's design replaces the store spike's verdict

`move-store-writer-out-of-process` waits for a spike that compares three store shapes. The core needs a Rust writer in any case, so three of that change's decisions no longer hold:
- Its Rust arm waits for `keep-saves-off-the-store-thread` S2. S2 does not start.
- It keeps derivation in Python. A whole write command includes its derivation.
- It starts no production work before the spike's verdict. A writer design with an independent critic replaces the verdict.

Its list of what a store process must settle stays, and becomes the input of that design. The design rewrites that change before any writer code starts.

### D6. Work that grows with the vault gets an incremental design first

A piece attributes its command's cost before it ports the command. A pass whose cost grows with the vault gets an incremental design inside the piece, and a critic checks it. The port of the old pass does not start.

### D7. The graph stays in the store's tables

The edges commit with the page that states them, and sensitivity spreads along them inside the same transaction. So the canonical graph stays in SQLite. The core serves reads from an in-memory index over those tables. Before the search piece builds it, an evaluation compares maintained embedded engines on fit, licence and measured cost. An adopted engine may hold only a derived index.

### D8. One latency class for each command, in the contract

The latency contract already holds every bar, so the class lives there and nowhere else. `programme-public-warm` lists the sub-second commands. `ancillary-public-observed` lists the others, without a threshold. A test fails when a public command is in neither row or in both. `core-scope.md` adds only the piece that moves each command.

`ordinary-write-warm` gains the sub-second writes that it left out.

Alternative rejected: a class field on the command definition in code. It would be a second home for a bar.

### D9. Order of the pieces

| Piece | Outcome | Depends on |
|---|---|---|
| Judge | A core command that got slower stays visible on the installed service until it is fixed. No pull request is checked for it yet | none |
| Reads 1 | Page read and records query come from the core | none; its switch waits for the judge |
| Reads 2 | Search comes from the core | reads 1, the graph evaluation |
| Reads 3 | Recall comes from the core, with the hook's session fetch | reads 2, whose ranking it uses |
| Writer design | A design that a critic passed, with the store spike's open items settled | attribution of today's writes |
| Writes 1 | Note writes come from the core | the writer design, the gate |
| Reads 4 | The other sub-second reads | reads 3 |
| Writes 2 | The other sub-second writes | writes 1 |
| Ancillary | Maintenance, governance and transfer commands | writes 2 |
| Protocol | The core is the listener. A setting brings the Python listener and its filter back | all of the above |
| Retirement | Python's core paths, listener and door go, and Python loads only as the extension | an explicit approval, and a soak for each command |

### D10. Reads 1 runs through a door process beside the worker

The engine reads the store, and Python keeps the release: sign-in, the terminal filter and the receipt. A process of its own does that part, the read door `evermatter-door`. It runs the worker's own code from the same release, without a writer, warm-ups or models.

Alternative rejected: a door in the worker. Its time would again be a wait for the worker's interpreter lock.

**Serving (`on`)**
- The ingress offers the door a matching request of at most 64 KiB. The door serves it whole or passes it. A pass has written nothing, and the worker then answers as if there were no door. A door that is late, or whose finished reply is too long or fails, can have written its receipt. While a command is `on`, a request that the worker has received for its caller is never sent again.
- The door also passes a read that the time limit would cut, a records query that would lack a save which its caller has just sent, and a reply that is longer than the shadow compares (2 MiB). A page read sees the store's last commit, as Python's does.
- The door serves only the vault owner's page reads, records queries, searches and recalls.
- The door serves only for an ingress that compares served replies, and the ingress offers reads only to a door that keeps them for that. The two can be of different releases: the ingress runs in the launcher, and an upgrade or a rollback replaces only the worker and the door. The ingress says it with a header on each offer, which it takes off a caller's own request, and the door says it in its status (`keeps_samples`). Without the header the door passes the read (`launcher_compares_nothing`), and its status says to refresh the launcher. The shadow needs neither.
- The door serves only through an engine of its own release. With any other it never becomes ready (`engine_version`), so no older engine serves or counts under `this_release`.
- The door tells the caller of failed saves as the worker does, from the same store.
- A page read can ask for the whole file (`include_raw`), and the worker refuses that when the stored file holds a secret. The engine states the stored text where the reply shows it otherwise. The door scans that text as the worker does, and passes the read when it holds a secret or when the filter masks any part of the reply (`scrubbed`).
- The engine leaves every page read that ends in an error to the worker, and also a brief (`part: brief`) and a reference to a save that still waits.
- A read by name, and a page with links, also count the Markdown files that the store does not own. The engine keeps the vault's folder listing between reads, with an inotify watch on each folder, and takes in every waiting event before it answers. So it sees each change that ended before the request, as Python's walk of the vault does. It walks for each read where an event can be missing or a watch is refused: on an overlay or a file system that another system can write, with an encrypted folder or a mount inside the vault, after a refused watch, and outside Linux. Each request opens the vault's root once and reads below that handle, never across a mount, and it drops the whole listing when the root is another folder or mount, or when a mount came below it. A mount elsewhere on the machine costs no walk. The handle ends with the request, so a drive can be taken out. A title is read again only when its file's size or times change, so the engine can hold the old title of a file that a program writes through a memory mapping, until the kernel moves those times; this is accepted. A door that starts has the engine make the listing before it takes a request, and its status says what became of it (`listing`).
- The engine reads pages only in a vault of the nested layout so far. A new vault has the root layout, unless its owner chose the other. The worker answers its page reads, and the status counts each under `vault_layout`. A records query has no such limit.
- The receipt commits before the reply leaves. The door keeps no input of a release decision from one request to the next.
- A door that is told to end takes no new request and finishes a receipt that it has begun. When a door ends without a goodbye, the worker counts the one receipt that such an end can leave written and not counted. Any other fault in the receipts stays an alarm. The worker also gets the records of the replies that have left before the door goes. The manager waits two seconds for an end, so there the door waits for the worker at most 1.5 seconds. A door that ends because its worker is busy has no manager that waits. It gives the worker up to 30 seconds and leaves as soon as the worker has them all, is gone, or the manager asks for the end.
- The engine gets no secret of the service. The door gets only those that its sign-in check reads, and the lease credential: a records read asks the coordinator who owns the collection store. In the door's process every other call to the coordinator is refused, so the door takes no lease. The credential goes away again when the worker states the owner over the control link, before `on` becomes anybody's default.
- **The gate** protects a read against a change of writer. The worker writes an epoch, the store's identity and its fencing token to a file in the service's private runtime directory. The door holds that file's lock shared from its read until its receipt commits. A transition of the worker first announces itself, so that no new read starts. It then waits for the lock for at most half of the time limit that it already has, and writes a new epoch. The door reads the gate again before the receipt, and passes when the epoch or the token changed or its lease expired.

**A late door.** The worker starts at most 1.2 seconds after the whole request came, whatever the door does. A door that is late by then can have committed its receipt. The worker writes its own, so the chain can say twice that a reply went out, and never too few times. The ingress says with each request when it stops waiting, by the clock that all processes of the machine share. A door that stood still and gets the request after that moment reads nothing. One that finishes within 10 ms of it or later sends nothing, and leaves no row of the read. Without that moment a door counted the time from when it woke up, and one fetch could stand twice in the call ledger. A launcher of an earlier release says no moment, and then the door counts from the request, as before. A silent door is asked nothing until it answers the manager's probe, which comes once a second.

**A door that is late again and again** rests, so that a slow engine does not make every read wait. The rule and its numbers are the shadow's: three reads in a row without an answer in time begin a rest of ten minutes. Each command that is `on` rests for itself, because the quick reads of one say nothing about the slow reads of another. During the rest the worker answers the command's reads at once, and each counts as handed back (`resting`). After it, one read tries the door while the worker answers all others. If that read is late too, the next rest begins. If the engine never got it, the next read tries. Any other answer ends the rest, and so does a door of another release. The status names the command, the reason and the end of the rest.

**When something fails** while a command is `on`, the worker answers, and the caller loses only time:

| What fails | The worker starts | What the status says |
|---|---|---|
| The engine is not installed, or has no build for the platform | at once: no door runs | `platform`, or why the installer left it out, such as `no_wheel` |
| The engine is dead | at once | `engine_unavailable`, or `engine_exit` for a read that it had begun. The manager starts it again |
| The engine hangs | after 0.75 seconds at most | `engine_timeout`. The manager ends it after three probes without an answer |
| The engine has another release | at once: the door asks for no request | `engine_version` |
| The launcher is older than the door and compares nothing | at once | `launcher_compares_nothing`, and for each command that is `on` that the launcher needs a refresh |
| The door is older than the launcher, after a rollback of the worker | at once: the ingress offers it nothing | `door_keeps_no_samples` |
| The lease coordinator refuses the credential, or does not answer | after 1.2 seconds at most. A door that is still starting asks for no request | `coordinator_refused` or `coordinator_unavailable` |
| The door is dead | at once | `door_unreachable`. The manager starts another |
| The door hangs | after 1.2 seconds | `door_silent`. The manager ends it after three probes without an answer |
| Three reads of a command in a row are late | at once, for ten minutes | `resting`, with the reason and the end of the rest |
| A second read confirms that a served reply was wrong | at once, for the rest of the release or until its owner clears it | `withdrawn`, with the classes and the time |
| The owner sees a wrong reply and withdraws the command | at once, for as long | `withdrawn`, with the class `owner` and the time |
| The door cannot read which commands were withdrawn | at once: the door asks for no request | `withdrawals_unreadable` |
| The store has a schema that this release does not know | at once: a worker that cannot open the store gives no lease | The worker's own error, as without a door |
| The writer changes or the store is replaced during the read | after 1.2 seconds at most, and the door writes no receipt | `gate_moved`, `gate_closed` or `store_closed` |
| The service stops or upgrades | at once, while there is a worker | The new release starts its own engine and door |

**Comparing (`shadow`)**
- The worker answers the caller as if there were no door. The ingress sends the door a copy of the request, and then a copy of the worker's reply. The door runs the whole served flow on the copy, writes no receipt, hands the worker nothing to record, and compares the two replies.
- The shadow of a command rests for ten minutes after three of its reads in a row without an answer in time. The shadow of every command rests after one read under memory pressure. The reads of that time are counted as handed back.

Alternative rejected: a door that forwards the request to the worker. Every live read would gain a hop, and a door that hangs would hold the caller.

**Comparing what the door served (`on`)**
- Once a served reply has left, the ingress asks the worker the same request for nobody. The door compares the worker's reply with the one that it served, and asks no engine for that. The shadow's judge decides, and the result counts in the same store and under the same classes.
- Both replies must have seen the same store, the same settings of the person's, and the same rules of what a caller may see. When one of these changed between them and they differ, both processes read once more, as in the shadow. If one changed again, the pair counts as `store_moved`.
- One comparison runs at a time, and each read of the worker for it gets ten seconds. The next one of its command waits fifty times as long as the last one took. So for each command they take at most a fiftieth of one worker thread.
- It rests when the shadow rests, by the same rule: under memory pressure, and after three comparisons of its command in a row without an answer of the door in time. The canary's reads are not compared.
- A sampled reply counts as a comparison and in no share of the answered reads, because the door has counted it as served. `sampled` gives the number. The door logs a recall in a row of its own, so it compares the engine's note of that row with the worker's. `samples` in the ingress's status says how many replies the door kept for a comparison, and why others were lost.
- A served reply that was wrong is with its caller already. The door logs a warning with the classes, and both processes read once more. When the two replies differ again while nothing moved, in a class that forbids a switch, the difference is confirmed. A move explains no `governance` difference. So one in the second pair confirms a first difference that no move explained, also when the store moved: a withdrawal without cause costs time, and a missed one shows a page. The door then hands back every read of that command (`withdrawn`), and the other commands go on. The status and the log name the command, the classes and the time, and nothing of a reply.
- A withdrawn command stays with the worker until another release runs. A door also ends without anybody's decision (a slow worker, a memory limit, probes without an answer), so its restart brings nothing back. The door therefore keeps the withdrawal in the shadow's store, under its release, and reads it before it asks for a request. When it cannot read it, it asks for none. The service's owner can clear a command earlier: a POST to `/internal/read-door` on the door's private socket, with the command's name as its body. With `withdraw` before the name, the owner withdraws a command in the same way, without a restart, because the sample may take long to meet the reply that the owner saw. The door stops at once, and answers 503 while its store has not taken the withdrawal, because the next door would not know it. No later read tries the engine, as one does after a rest, because a right reply about one page says nothing about the page that was wrong. A withdrawal without cause costs what a door that is `off` costs: the worker answers that command's reads.
- Nothing is withdrawn for a difference that the second read does not confirm, for a store that moves both times unless the first pair counted as wrong and the second one differs in `governance`, for a worker that does not answer in time, or for a class in `EXPLAINED`. A wrong reply that was found once still counts.

Alternative rejected: to compare only a second read by the engine, as in the shadow. It would judge another reply than the caller got.

**What the shadow counts.** One row for each read of the owner's that it compared or handed back stays in a private store beside the vault's other state, and one for each sampled reply. It holds the verdict and the places that differ, and never a value from a reply nor a name that the owner gave a field. For two replies that differ it also holds the request, with the words and paths that the caller sent. A service that logs no private content keeps no request. Any other request adds only to a count, and one that the worker did not let in counts nowhere. The store keeps the newest 20,000 rows, and beside them the newest 5,000 that forbid a switch. An older read stays in every count, by its reason, its verdict and its classes. With both switches off nothing opens the store, so its owner can then delete `.read-door-shadow.sqlite`, with its `-wal` and `-shm` files, from the vault's state folder. That also clears every withdrawn command. The service status sums all of it up for each command:
- the share of the owner's reads that the engine answered, and the reason for each other read;
- the replies that are the same, and those that differ, by the class of the conformance scoreboard;
- what only the door kept back. The door's release check or filter can take out a part of the engine's reply that Python's reply still shows, or that Python would never have put there. The engine then sent too much, although the caller would not have seen it. This is a `governance` difference, also for a read that the door handed back. A read counts as merely handed back only when the worker's reply lost the same part;
- apart from these, and in no share: link titles that a worker did not have yet after its start (`python_cold_titles`), and each reason why two replies were not compared.

The one sentence for each command also says how many answers were not compared, and why.

`handed_back` in the status of the read door lists the reads that the running release handed back, by reason and command, for the commands in `shadow` and for those that are `on`. `switch` says which. The line with the most worker time stands first: its count times the worker's mean time for those of its reads that have one. A line without a time stands last and says so. For a command that is `on` the ingress counts, because it knows both the door's reason and the worker's time. Three limits follow from that:
- The count starts again when the service's manager starts or the door gets another release.
- Reads that came while no door was ready were never offered to it, so they are not in the list.
- The ingress does not know whose read it is. So it counts every read that the worker let in, except one that the door did not take for the owner's.

**What forbids a switch.** `blocks_a_switch` names every reason that still holds:
- a `governance` difference: the core sent what the caller may not see;
- a `truth` difference: another body, row, total, aggregate, order, version or statement of doubt, or an entry that only one reply has;
- a `notice` difference: one of the two replies did not tell the caller of a failed save, counted others, or gave another name or reason;
- each other class of difference that nobody has explained. `EXPLAINED` in `reply_judge.py` holds the explained ones, each with its reason. It starts empty, and it can excuse neither a `governance` nor a `truth` difference;
- a share of equal replies under 99.9%;
- fewer than 1,000 comparisons, or fewer than 100 different requests among them, as `not known yet`;
- `too_many_not_compared`: more than one in ten of the reads that the engine answered could not be compared. It gives the count by reason.

`this_release` counts only what the running release did, so it is the part that decides. A command can be `on` while it still holds reasons, for example after an upgrade. They do not stop that command: the door logs one warning when it starts, and the status names the command and the reasons as they are now. Only a confirmed difference in a reply that this door served withdraws it.

**Not compared.** Some reads are neither equal nor different. Each reason takes out of the comparison only the fields that it explains. The rest is compared, and a difference there counts under every reason. The pages that the engine names are judged first, on the whole replies.
- *A commit between the two reads* explains a difference as well as a fault does, and so does a change of the level or another setting, or of an access rule. The door sees each by the time and size of its file. The ingress then asks both once more, and that result takes the first one's place. If something changed again, the read is not compared (`store_moved`).
- *Two different notices of failed saves* are asked for once more in the same way, because a save can fail between the two reads. If they still differ, that is a `notice` difference. A process that had no time to count tells its caller so, and one that had no time for the names gives only the count. If that happens again on the second try, the read is not compared (`notice_unknown`).
- *Unknown marks.* Two equal replies are not compared when the worker no longer holds the read's receipt and log marks (`marks_unknown`). Two different replies still count as a difference.
- *A worker that cannot say yet what cites the page, or could not list a skill's files* explains its missing list. An equal rest makes the read one that was not compared (`worker_warming`).
- *A worker that could not read then* gives nothing to compare with (`worker_unavailable`). When its store has an unfinished change, such as the create of a collection, the read counts apart (`worker_busy`), because an engine that answers in the middle of that change may be wrong.

Before a switch, somebody reads the classes of the reads under `not_compared` and explains each `worker_busy` read.

A `governance` difference counts at once and is never excused. The worker's second read is a real one, so its release writes a second receipt. It leaves no other record of use: no query-log row and no heat, and the call ledger names it as the service's own probe.

**What allows a switch.** Three results, all with the engine that will serve:
1. **The corpus.** On the conformance corpus every case that the engine answers is equal. The baseline lists by name each case that the engine refuses or that cannot be compared, and that list may only shrink.
2. **The comparisons.** At least 1,000 of them, of at least 100 different requests, 99.9% equal, and none in a blocking class. They come from the shadow on the service, and from a replay of recorded requests on a copy of the service's store, which the same judge judges. The replay is not built yet (task 3.5).
3. **The service.** The shadow ran on it over one night and one restart, and the command meets its latency row. `this_release.blocks_a_switch` is empty. Only `not known yet` may stand in it, where the replay brings the comparisons to 1,000 and the different requests to 100. The list counts live reads only, never the replay.

**Whose evidence.** The setting belongs to one service, and every release ships it `off`. A service switches only on its own evidence. A default of `on` for everybody needs a separate decision, which this change then records. An upgrade keeps the setting and brings a new engine. So the door also compares a sample of the replies that it has served, and each later release is judged live as well.

**A busy worker.** The door ends when its worker takes more than five seconds to renew the lease, and the manager starts another. That costs the shadow reads, which are counted as handed back, and never the caller's time. The status counts the door's restarts by reason, and names this one `worker_slow`.

**Search (reads 2)** goes through the same door, with these differences:
- *Its own time limit.* A caller may wait one second for the door, and a copy in shadow may take five. A caller whose engine is late waits for that limit, for the 0.2 seconds that a silent door gets, and then for Python's whole answer. That is worse than no door. So the status gives, for each of five limits, the median and the 95th percentile of what callers would have waited with the switch `on` (`if_on_ms`), next to what they did wait. The searches that the engine hands back are in it too. The limit for `on` is chosen from these numbers before the switch, and the switch stays in shadow while no limit is better than the worker alone.
- *A `deep` search* is asked of the engine without `deep`, which finds the same hits. The door adds the pack with the worker's own function, over the revision that the engine read, or passes (`store_moved`).
- *No wait for a known refusal.* A `deep` search with its graph neighbourhood, a query within projects, and a search that the worker would rank again with its reranker go to the worker before they take a place in the door or reach the engine (`graph_enrich_unported`, `projects_unported`, `reranker`).
- *No question past its deadline.* SQLite looks at the clock only between its steps, and ranking one page by `bm25` is one step. Its work grows with the square of the question's words on a long page. So the ranking looks at the clock for each page, and the engine refuses a question before the ranking when one page, or going through the pages of its words, would take too many comparisons (`question_too_long`). It counts the question's own words in the pages that could pass the bound. Pasted texts pass it. A question of sixty words does not, even over a page with a hundred thousand words.
- *One search at a time.* A search may take one of the door's two places, so a slow one leaves the other to the page reads.
- *A rest for each command.* Late searches end the shadow of searches alone. Memory pressure ends the shadow of every command.
- *Every page that the reply names.* The engine sends a record of each hit and of each page that it shows beside one: the page that led to it, a page that cites it, a picture, the page that replaced it, a page whose title a link in an excerpt shows. The door decides the release of all of them, and passes the reply when one may not leave or when a hit has no record. The values of a dataset are raw content, so they leave at the full level or not at all. A search without hits names nothing, so nothing is decided, and it leaves with the receipts that the worker's own reply would write.
- *What is compared.* The hits, their order, their citations and every other member of the reply, and the row of the search log. Two processes that compute the same vector score can round it to neighbouring values in the fourth decimal place. A reply shows that score only with `detail` at `full`, and `EXPLAINED` names a difference of one such step. The log row is compared without these scores.
- *A search that the worker cut short*, because it was starting, ran out of time or lost a method, is not compared (`worker_cut`). Python tells its caller so in the reply. It may have found fewer hits, or other ones, so its hits, their order and how they were found say nothing about the engine's. What the two replies say of a hit that both hold is still compared, field by field, and a field that only one of them has is a difference. How that hit was found and shown stays out: its excerpt, matches, signals and which pictures it shows. A picture that both replies name is compared whole. So do its citations when its place decides whether it shows them, or when the worker cannot count them in full. Every page that the engine names outside its search results is compared too. What only the door kept back still counts.

**Recall state (reads 3).** A recall reads state that only the worker's memory holds. The worker stays its one owner. The door keeps a copy, and asks the worker nothing during a recall.
- *A fourth connection*, `state`, on the control link. The worker sends every part below when it opens, then each change under the next number. Each lease answer, about once a second, names the newest number. A door that lacks it, or lacks the connection, passes the recall (`recall_state_behind`).
- *Due items.* When the connection opens, the worker sends its whole list in pieces, with the commit that the list covers. After that it sends only the changed entries, with the commit that the list covers now. A commit without a due item moves that commit too. The engine compares it with the commit that it reads. Any later commit that touches what the list is made from passes the recall (`due_state_behind`): a page, a plan item or a record row that is new, changed or deleted, also one that the list does not name. No age in seconds counts as fresh.
- *A save that the core made* names its due items only when the worker's store thread follows it, in a turn after the commit. The list covers such a commit once that turn has offered every item of it. Until then the list keeps the commit before it, and a recall that the save touches passes to Python (`due_state_behind`).
- *Told once*: the upkeep item and the advice to save an episode. The door finds from its copy whether a recall may carry one, by session starts, Dreamer flags and episode counts. It passes such a recall, so the worker alone tells and records it. The door counts every other recall in its copy at once, and reports it after the reply under a number of its own. The worker's next message names the last report that it holds, and the door adds its later ones again. A lost report can shift an advice, or repeat the notice that the Dreamer failed.
- *Small facts*, sent when they change: the pages that use raises, and whether the page corpus is published.
- *How old a copy can be.* The due list is exact, by its commit. The worker looks at every other part once a second, and a lease answer names no state when the last look is more than two seconds old. So such a part is normally one second old, and never more than about three. The worst that this costs is an advice, or the rank that use gives a page, one recall later, or an upkeep item at the next start of a session. No reply says something wrong because of it.
- *What a recall leaves.* The door keeps no log and no sidecar of its own. After the reply it gives the worker the row that a later check of the packet's use needs, and the line of the activation log. The worker writes both as it writes its own.
- *What a conversation was told of the vocabulary* stays in its database, with a claim that must win before the reply leaves.
- *A second frame*, with a limit of 150 ms, is for what only the engine can ask: the due items of the pages that this recall reached. The door answers it from its copy.
- *In shadow* the judge leaves out the upkeep item, the episode advice and the vocabulary block, and counts each by name under `not_compared`.
- *Proof before `on`.* One test plays a session through Python alone and through the door: its start, a second recall, a due advice, a save in between, a restart of the door, a restart of the worker, and two recalls at the same moment. The parts that are told once come out the same, and once.
- *A reply cut to its caller's size.* The engine gives the whole packet. The connector's own step, which is Python in the door too, then cuts the short reply to the caller's size. A row about the packet is there by then, so the door leaves the worker the values of the smaller packet as well, and the worker amends the row. The vocabulary block is claimed only after the cut, by a reply that still holds it.
- *A recall that needs more room than its caller allows* goes back to the worker (`refused`), which words the refusal, logs it and counts it. The receipt of the engine's packet is written by then and stands beside the worker's own, as it does for a late reply.
- *A cut beside something that only one reply holds* (`told_apart`): a part that is told once, a notice, or the line that a link quotes. It takes room, so the two cuts leave out different blocks. Only the blocks that a reply names as cut are excused, with the words in which the fit tells of the cut. The facts of an entry that both replies hold are compared there too. The worker marks each page that its cut took out, so that the engine may name those and no other. Such a pair is asked again, and the copies that ask again are told nothing.
- *A worker without a current list of titles* (`worker_warming`) does not find the line that holds a link. It names the link alone, or quotes the first text of the linked page in place of that line. That is so after a start, and after any save until the list is built again. Only the quote is excused: the words before it, and all else, are compared. To drop the whole pair would leave out every recall after a save. When one of the two says that it had no room for a lead or a link, the quotes may have taken that room, and the pair counts as `told_apart`.
- *A worker that needed that list to choose its leads* marks the recall (`python_cold_leads`): to put a note ahead of its Source, to follow a replaced page to the current one, or to find the method that a collection names. The leads of the two replies may then differ (`told_apart`). What both say of the same lead is compared.
- *A worker that still serves the map of before a save* (`worker_behind`). Three jobs follow a save: the index, the catalogue and the owner's map. The engine answers from the rows once the first two are done. The worker serves the map that it holds until the third is, and marks that recall (`python_behind`). The mark excuses nothing, because a fault of the engine's looks the same: a cache of its own that is old and calls itself current, or a live page that it takes for gone. So a difference beside the mark only waits, and it neither confirms nor clears a wrong reply.
  - The worker answers the recall again without that map, from its sidecars, and every field of the engine's first reply is compared with that. The engine is not asked again: one that has caught up would hide that its first reply was wrong. Only after a commit, or a change of a setting or an access rule, since that reply do both read again. An equal pair then says nothing of the first reply, and neither does one after a restart of the door, whose new process never had that reply: an engine that was wrong may be right by now. Such a read is not compared (`first_reply_gone`). A pair that differs counts.
  - The notice of failed saves is judged apart. When the first two replies differ in it, the engine answers once more for that alone, so that both were asked twice, and its first reply is still the one that is compared in all else. When only the worker's second notice is another one, a save failed in between, and the pair is not compared.
  - A second pair that differs withdraws a served command at once, because both pairs differ and nothing moved.
  - A page that only the engine names waits only when the door's own release check let it go. Any other one, and all that only the door kept back, counts at once. A name of no page waits too: the map and its parts by topic, whose pages are entries of their own, and a project that only the registry knows, whose entry shows no path. What `generation` says of the vault's state is no name at all: its key, and whether the roles and conventions in force are shipped or the vault's own. A reference or a path always needs the record of its page. So the engine records each page that a recall names, also the one behind a replaced page, a page or collection that is named only as a link, and an entry that was cut to its name. A value of a collection's row is no link by its type, and leaves with its collection, also a plain text with a slash. One that is spelled as a reference, a wikilink, a Markdown file or a path below the managed root needs the record of its page.
  - The read stays `worker_behind`, so not compared, when the worker does not answer in time or has no time to build that map. `too_many_not_compared` counts it like any other.
  - The cost: one map from the sidecars for each second read that meets an earlier map, after the caller has its reply, and one second read at a time. After such a read of a shadowed recall, the next one waits ten times as long as the worker took, so these reads take at most a tenth of one worker thread, and only after a save. A served recall has the pause between two samples instead. The worker keeps nothing of such a read, so the maps, the askers and the jobs of its callers stay as they were.
  - A shadowed recall that comes within the pause waits for its turn, and so does the engine's first reply to it. The other choice was to leave that recall not compared. Recalls come close together right after a save, so that would leave out most of those that differ beside an earlier map, and could reach the limit of `too_many_not_compared` with no fault anywhere.
  - By this choice the pause alone leaves no recall not compared. What stays is a recall whose second answer the worker could not give, or one with a commit or a restart of the door before or during that answer. If one recall in ten differs beside an earlier map, and one second answer in ten fails so, that is one recall in a hundred, a tenth of that limit. Both shares are assumed and not measured.
  - What the wait costs: a recall that waits keeps one of the eight places that the copies of recalls have. When all are taken, the next recall counts as one that no door saw (`slots`). The reads of all other commands have eight places of their own, so no wait of a recall leaves them out.
- *A corpus that nothing published.* A change of the access rules makes the published page corpus useless for a recall, and the next save may be hours away. The worker's feed looks for that and asks for a new one, at most every 30 seconds.

Alternatives rejected: a new file that both processes write, and a question to the worker during a recall, which waits for its interpreter lock.

**Off** is the default. The service then starts neither the engine nor the door, holds no copy of a request, and writes none of the files above. The settings are `EVERMATTER_READ_ENGINE`, the engine's memory grant `EVERMATTER_READ_ENGINE_MEMORY_MB`, without which no engine starts, and `EVERMATTER_READ_DOOR_READ_MEMORY`, `EVERMATTER_READ_DOOR_RECORD_MEMORY`, `EVERMATTER_READ_DOOR_ASK_MEMORY` and `EVERMATTER_READ_DOOR_ACTIVATE_CONTEXT` for page reads, records queries, searches and recalls. The service reads them when it starts, so each change needs a restart. The owner's withdrawal of one command needs none.

**Follow-ups:**
- A vault that the engine always refuses, for its root layout, its policy or its deleted collections, is still offered every read. The door should leave such a command out of its routes until that changes.
- The engine reads the keys of a stored header with a reader of lines beside its YAML parser (`header_value` and `field_order` in `records.rs`). One reader should answer both.
- The ingress goes on offering a withdrawn command, so its reads wait up to 1.2 seconds for a door that hangs. The door should leave a withdrawn command out of its routes.
- A launcher refresh that began with the script of an earlier release, and stopped, does not resume with this one: its receipt has a digest over the shorter list of modules (`supervisor-revision.py`). The earlier script still resumes it. The receipt should name the modules that its digest covers.
- Before `on` becomes the default of any read command, the engine needs a timed series of its own in `latency-measurements.yml`. `native/test_recall_day_time.py` runs in no workflow until then.

### D11. The engine is an optional package of its own

The engine ships as `evermatter-core`, a separate distribution with wheels only, at the version of the main package. Neither the main package's metadata nor `uv.lock` names it, so every install succeeds without it, and reads stay on Python.

The engine lives in a folder of its own in the directory of its release, and the folder's name holds the version. The service runs the binary there and imports nothing from the folder. An upgrade never finds the engine of another release there.

**Every install and upgrade on Linux fetches the engine.** The release that was just installed does it itself (`evermatter.read_engine_install`), so the version, the folder and the platform are its own. It asks PyPI for its wheel and for the publisher of that wheel, and takes it only from this repository's release workflow. uv fetches the wheel by its hash. The program must then name the same release. The folder gets its name last, because the launcher starts an engine as soon as it finds one.

An engine that is there stays when it does not say its version in time and no other one can be had: it may be a good one on a busy machine. One that names another release goes. A lock in the environment lets one step run at a time, so that no step deletes what another one is about to use. The kernel gives the lock back when a step ends in any way.

**An engine may come later.** Its wheels reach PyPI after the main package, so an upgrade right after a release finds none. When the switch is on and the memory is granted, the launcher keeps looking for the engine of the serving release and starts it when it is there. The worker of such a launcher runs the step again four times within a day. The worker does it because the launcher proves at every start of a worker that it has no unknown child, and uv would be one.

Whatever fails leaves the install as it is: the folder then holds the reason, and the status shows it. A managed upgrade fetches while the old worker serves. An install, and an upgrade in place, fetch only once the service runs again, because the fetch can take minutes. An operator that predates this step hands the staging to the one of the checkout. The publisher is PyPI's statement, which the step does not verify against the signature log: whoever could forge it could also replace the main package.

The release publishes the package in jobs that no other job needs. A wheel on the GitHub release is the original of its platform, and a retry publishes it and never builds it again. When PyPI holds a file that is not the release's copy, the run fails and the main package still goes out.

Alternatives considered: a dependency of the main package, which would make every install fail where no wheel exists; a hash of the engine in the main wheel, or the wheels on PyPI before the main package, which would both make the main package wait for the engine's builds, and a build that waits for a runner has no time limit; the engine among the service's own packages, which would put its files on the service's import path.

The first wheels are for Linux on x86_64 and aarch64. macOS has no build yet. Windows needs another transport first, because the engine answers on a Unix socket. Hosted images need a build step that installs the wheel.
### D12. A daily audit judges the core's real saves

The conformance run compares both implementations on invented vaults. A fault that only a real page shows needs a check on the real store, so the service audits the core's saves once a day. It checks the canonical text beside the receipt chain and the derived rows, because neither of those reads the text.

The audit compares rows with the same code and the same classes as the conformance run. It derives a page again in a transaction on a private copy of the store and rolls it back. A child process does the work, so its memory has its own bound and the service can end it at any time. A sample of the pages that Python itself wrote runs beside the core's. A difference that both show at the same rate neither blames nor clears the core, so the status names it apart from the core's own.

The core keeps a save's outcome and journal for seven days. Each night the audit looks again at every page and row that a save of those days names, and compares it with the newest entry of its own history, whoever wrote that entry. It therefore sees a page that is lost or spoiled after a sound first night. It also asks whether the store grew from the one that the last audit saw. A lower revision, or a changed row in the store's trail, means that an older copy was put back. A journal without an outcome counts as a possibly lost save. A save whose journal is missing is still judged, but without the name of its command.

One night derives a limited number of pages, for a limited time. The audit records by name what it did not reach, and the next audit takes that first.

The scope set of a page decides who may read it, and it depends on the owner's policy. The child has a state root of its own and cannot compile that policy. The service hands the compiled policy to the child, together with the manifest that says that the store holds the pages. Without a policy that held all through the copy, the audit judges no scope set and is incomplete. No sample of Python's pages clears a difference in a scope set.

The audit writes a page's own rows again as well: the header fields, the hash and size, the origin and the keys of its path, in the way that Python's commit does. It asks whether the file's row says that the file holds this text, once no change of the page waits. Some columns have no second source, such as a time, a reason or a value drawn at random. The audit's record names them, so that "equal" is not read as more than it is.

The audit proves that a page holds what its save committed, and that its rows follow from those bytes. It does not plan the save again, so a wrong edit of the text that the core committed and reported consistently stays unseen. That includes a link that leads to another page than Python would have chosen, a count in an index page that does not match the pages, and a plan that another commit had overtaken. The conformance run covers the plan, also with another commit between the plan and the commit (D13). The audit also misses rows that are spoiled after their page was judged, and a store that was put back together with the audit's own record. A wrong scope row whose page still waits for the scope pass counts as waiting until the pass has run.

The folders of the journals and of the audit's record are not reserved paths. A reserved name is also refused to the user's own folders in the vault. Neither folder belongs in a backup. A journal is of use only beside the store that it was written for, and an audit record from another store would report a sound store as put back.

Alternative rejected: check in the audit that the saved links lead where Python would lead them. The right target depends on the pages that existed at the save. The copy has the pages of the audit's own time, so a page that came later would make a right link look wrong.

Alternative rejected: turn a command's switch back by itself. A fault of the audit would then change which implementation serves the owner's saves.

### D13. The core commits only a plan that holds at its commit

The core plans a save before it takes the write boundary, so that no other writer waits for the plan. Another writer can commit in between. A plan reads more than the pages that it writes: a link depends on every page that has or could have that name, and a count depends on every page in its folder. A check of the read pages alone therefore misses a page that is new, gone or renamed.

Inside the write boundary the core compares the point of the store with the one that it planned from. When they differ, it plans the save once more there, on the state that it will commit to. When the time that the boundary allows does not suffice, or when the change touches a registry, the access rules or another page that Python states rules or names from, the core hands the save back whole.

A count in an index page is a count of pages. The core counts the sources from the stored pages with each save of a source. The counts of notes and entities stay Python's: the core serves a save that touches the index pages only while those counts match the pages. For a new note it then writes the number of pages with the new one, and the store must still have as many pages in each counted folder as Python found.

The core hands back a save whose relation names a page that it cannot find, or one that several pages could be. A link of that kind in the text is saved with the warning that Python gives. Python also asks whether such a name deserves a page, and keeps that it asked. The core does not ask. It tells the door which names the page linked before the save. After the commit the door runs Python's own steps, on the page index that its process keeps in memory. Without that index the reply carries no question and says that advice is missing.

The core also hands back each save of a note whose text links to a page that the access rules exclude, or to the page of a method. Python counts such a link by other rules.

Alternative rejected: ask in the core. The record of what was asked is a file of the vault that Python writes under a lock of its own.

Alternative rejected: list every page and every name that a plan looked at, and check that list at the commit. Each new kind of input would need its own entry, and a missing entry would be a silent error.

### D14. The service confirms a save inside its transaction

Python's writer asks its coordinator again before each transaction, and it decides under the policy that stands then. The core cannot see either, so it asks the service over the save's own connection, inside the transaction and under the time limit of the transaction. Without a coordinator no other machine can take the lease, and the grant ends with the service's process, so then a save asks only because it rests on a policy. A coordinator that answers slower than the time limit sends every save to Python.

What can end from outside while the transaction runs is asked in one place, directly before the COMMIT: the service's answer, the grant, the store's gate and the time limit. Everything else that a save rests on is a row of the store. The write lock keeps those rows as they are, so the transaction reads them where it begins, and a refused save does no work.

Follow-up, after the first command's saves have moved: one function that states every condition of a save and that the transaction calls once, directly before the COMMIT. Until then the order of the transaction stays as it was tested.

Each save of a page rests on the policy, because the core stores under which scopes the page falls. The policy is not in the store, so the check of D13 does not see it change. The stored scopes carry the policy's own mark, so rows from before a change of the policy count as missing until Python derives them again.

### D15. A row's save is proven before it commits

One wrong event makes Python refuse a collection's history from then on, and no later save can repair it. A comparison of finished saves finds such a fault too late. So the core reads its new event back from the stored rows in the same transaction, with code of its own. This costs a few indexed reads for each save, and a fault costs a slower save instead of a history.

The proof and the writer share the decoder of a row with its memo (`cells::Memo`), the JSON text (`J::canonical`), the hash function and the Unicode tables. A fault in one of these gives the same wrong value on both sides, so the proof cannot see it. The random histories that Python's verifier reads after the core cover these parts (`native/test_record_save_history.py`).

The proof reads the newest event and its links to the last one. The mark `verified_through_txn` stands for all before it. A Python that has just started trusts no mark and verifies from the first event. With damage in an older event the core therefore goes on saving where that Python refuses. The daily audit reads the whole history with Python and finds the damage.

### D16. One list of the rows that stop every save

Python's writer refuses every save while certain rows stand in the store, for example the mark of a replica that diverged. The core holds the same rows in one list and looks for them inside its transaction (`FENCES` in `save/txn.rs`). A copied rule can be forgotten, so a test sets each row and asks both writers. It also fails when Python asks for a row that neither the list nor the test knows. What the store cannot show, the service answers in the same transaction (D14).

## Risks / Trade-offs

- **Two implementations of each command exist for a while.** Every behaviour change in that time lands in both. The scoreboard fails a change that lands in one, on the pull request or in the next Full run (D3). Retirement ends this cost.
- **Exact governance parity is hard.** The core refuses any request that it cannot decide, and Python serves it. The terminal filter stays outside the core until the protocol piece, so the core does not check itself. After it, a setting brings Python's filter back until retirement.
- **Three processes need more memory than one.** Each piece reports the resident size of all of them against the grant. The shadow rests under memory pressure.
- **The first save after a start reads relations from the disk.** To find the pages that name a note otherwise than by its title, a save reads the ends of every relation that a header states. Later saves find them in memory. The timed comparison on a large vault decides whether an index or a list in memory is worth it.
- **A live fault may show only on a large vault.** Before a write command switches, the same case runs through both implementations on a copy of a real store, and the changed rows must be equal.

## Migration Plan

1. A piece merges with its switch `off`.
2. The switch goes to `shadow` for reads. Writes complete the twin-vault comparison and the takeover drill.
3. A service switches to `on` when it has the three results of D10. The saves open one command at a time: a release names the ones that can switch on, and the first names `add_observation` alone. Every other save stays in Python by name, because a setting left from a test must not send a save to code that only the tests have run.
4. To undo at once, the owner withdraws the command (D10). To undo for good, set the switch to `off` and restart the service. Python then serves every request. This holds until the retirement is approved, also after the protocol piece: a setting then brings the Python listener and its filter back. After a write command's undo, Python rebuilds the derived rows of every page that the core wrote.
5. The retirement piece removes a command's Python path after its soak.

## Open Questions

- Does the writer pass between the two implementations for each command, or do the core writes switch together? The writer design measures the cost of a handover and decides.
