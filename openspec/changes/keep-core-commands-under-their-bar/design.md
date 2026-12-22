## Context

`request_latency_contract.json` holds the latency bars. `programme-public-warm` names every sub-second command, but the service does not observe that bar. At the live boundary, search and page read have a threshold, activation has its own, and every other command falls to `mcp-observed`, which has none.

`latency_watch.py` keeps recent samples in memory, so a restart loses them. The doctor check already reads the call ledger through the same module. No sample or ledger row says whether Python or the core served the call.

The conformance scoreboard has public cases for page read, records query, recall and search. It has no case for a write command or for the other reads.

## Goals / Non-Goals

**Goals**
- A pull request cannot add much work to a core command without anyone deciding to.
- A core command that gets slow on an installed service is noticed there, in either language, and stays visible until it is fixed.
- An ordinary pull request passes without a declaration or an approval.

**Non-Goals**
- No wall-clock gate on a hosted runner.
- No gate on a release or on `main`.
- No judgement of ancillary commands.

## Decisions

### D1. A pull request is compared with its base and with a fixed anchor in one job

The job runs each core case at the base revision and at the head, on the same runner, on two vaults. One vault is four times the size of the other. Background passes are off. It also has the counts of the anchor, which is one older commit.

| Result at the head | Effect |
|---|---|
| Up to 2% more work than the base | passes |
| 2% to 10% more | passes when the pull request body states the reason |
| More than 10% more | fails without the owner's approval |
| More than 20% more work than the anchor, when the head adds to its base | fails without the owner's approval |
| More than 5% more work on the larger vault, and 5% more than on the smaller one | fails without the owner's approval |
| A function that takes at least half a step more for each page than at the base | fails without the owner's approval |
| More walks of a whole table than at the base | fails without the owner's approval |
| A case whose repeated counts differ by more than 0.5% at the head, and not at the base | is counted again, then fails without the owner's approval |
| A case that the head removes, or that its engine no longer serves | fails without the owner's approval |

- **No stored count.** The job counts every revision that it compares, so no file holds a count and none goes stale. A pull request cannot raise a limit, because there is none to raise. The log, the report and each failure name the case and the ratio, and never the count.
- **The anchor.** This comparison stops many small rises from adding up, so the anchor must not move with a release. One small file of the check names its commit, and the job reads it from the base. While the file names none, the anchor is the oldest release that holds the check. So nobody has to remember to set it. Its limit is wider than the first, because the anchor has its own vaults and often its own runner.
- **Moving the anchor.** A pull request that changes the file has the new anchor counted too. The change is free when no case does more work there, within the 0.5% that a count can tell. Otherwise it needs the owner's approval.
- **An anchor that cannot be counted** fails the check by name. The way out is another commit in the file, with the owner's approval.
- **A case without a count at the anchor** may add no more than 0.5% to its base without the owner's approval. Nothing else bounds its small rises.
- **A base above the limit.** The step that crosses the limit fails, however small it is. A base that is already above it got there by an approval, so a later pull request may add up to 0.5%. Each run names that case until the anchor moves.
- **Counting the anchor once.** Its counts do not change. The CI cache keeps them under its commit and the checker's version. A push to `main` fills the cache, because every pull request can read a cache of `main`. A pull request counts the anchor itself only when the cache is still empty.
- **A new pass over the vault.** In a command that does much work for other reasons, a loop over all pages is a small share, and a ratio hides it. So the job also counts the steps of each function and compares how they grow from the small vault to the large one. A function that was only moved or renamed passes, because the sum over all functions must rise too.
- **What the count cannot show.** The engine's instructions have no function names here, so a new pass in the engine shows only in its total. The base builds the vaults for both revisions, so an index that the head drops from the schema still helps it. Work on the store's own thread is not counted, so a read that moves there looks like a gain. The check's README lists the smaller limits.
- **Trusted parts.** The checker and the cases come from the base revision, as in `user-note.yml`. A pull request can add a case, and the job then runs it from the head. The module that asks the engine comes from the revision whose engine it asks, because the request changes together with the engine.
- **The engine.** The engine declines page reads on a flat vault for now. So its cases also run on a nested store vault with the same pages and rows, which it serves for page reads and for records. When it serves page reads on the flat vaults too, the nested vault can go. The verdict names each kind of case that the engine does not serve.
- **The owner's approval.** The pull request body names the case, what the owner allows and the date of the approval. It allows only what it names: a ratio over the base and over the anchor, a table, a function, worse growth, an unsteady count or a removed case. So an approved ratio does not cover a new table walk. An agent can write that line, so this is a rule and not a lock. The independent review checks the approval itself. An approval step on the hosting service is no stronger, because an agent can hold the owner's login there. A signature from a key that only the owner can touch replaces the line if the rule is ever broken.
- **Merge queue.** A queue run compares the whole batch with `main` and with the anchor, and reads the approvals from the body of each member. It asks for no reason, because each member stated its own.
- **Missing cases.** The scope table of `move-the-evermatter-core-to-rust` lists the sub-second commands. The job lists each one without a case. That list can only get shorter, and a command needs its cases before it moves to the core.

A wrong failure costs the author of a pull request a sentence, or the owner a decision.

Alternative rejected: **a ceiling for each case in a file.** The file publishes counts from a real run. Someone must raise it for each approved rise and lower it for each gain, and a ceiling that nobody lowers lets a gain disappear unnoticed.

### D2. The count must see SQL and native code

A count of Python steps does not change when an indexed lookup becomes a full scan inside SQLite. So the first choice is Callgrind for both languages. It counts the instructions of the whole process, SQLite and numpy included. Each case runs once and then several times, and the difference leaves out the start-up.

Task 1.1 measures it before anything depends on it. A counted run must give the same reply as a normal run, because a slow run can meet a deadline. The choice stands when repeated counts of one commit stay within 0.5% and the job stays within ten runner-minutes. If Python under Callgrind misses either limit, Python uses two counts together:
- function starts, calls and jumps through `sys.monitoring`, on Python 3.13;
- the query plan of each SQL statement, where a new full scan fails.

Alternatives rejected:
- **Wall-clock pairs on hosted runners.** They need long series to see a small regression.
- **A hosted benchmark service.** Merge evidence would depend on a third party.
- **SQLite's progress handler.** The product already uses the connection's one handler.

### D3. An installed service judges every sub-second command

- **Source.** The judge reads the call ledger, so a restart loses nothing. The judge stores its counters and the last sequence number that it read, so a start reads only newer rows. With the ledger off, every verdict is `unknown`. Each row gains `implementation`: `python`, `core`, or `fallback` when the core refused and Python served. Fallback calls count apart.
- **Key.** The internal command, the public name and whether the search is deep. The internal command gives the latency class. One internal command can serve a read and a write, one public name can cover a fast and a slow command, and a deep search has its own bar. None of these may share a verdict.
- **Bar.** The contract gains one live bar at the dispatch boundary for all sub-second commands: 1000 ms at p95.
- **Rule.** Calls form blocks. A miss is confirmed at 5 slow calls among the first 20 of a block, or at 8 among 60, when the slow calls span at least ten minutes. A block ends there, or at its 60th call. Only a full block of 60 calls with fewer than 8 slow ones ends a miss. Every other block changes nothing: one that got too few calls, or one with a single burst of slow calls.
- **Start-up.** Calls in the ten minutes after a start form their own blocks. They can raise an alert and never move a command.
- **Failed calls.** A call that failed or was refused within the bar does not count, because it did not do the work.
- **Probes.** Probe clients stay out.

The limits come from the binomial distribution. Each cell is the chance that the check fires in one block:

| True share of slow calls | 5 of 20 | 8 of 60 |
|---|---|---|
| 2% | 0.004% | 0.003% |
| 5%, exactly at the bar | 0.3% | 1.0% |
| 20% | 37% | 93% |
| 50% | 99% | 100% |

Real slow calls come in groups, so a real service confirms more misses than the table says. The ten-minute span removes a single burst.

A p95 over 30 calls would rest on the second slowest call. A command with 4% slow calls would then miss a third of its windows.

A block lasts at most 14 days. A command with fewer than 20 calls in that time is `unknown`, and the doctor check says that only the pull request check protects it. While a miss stands, its next block has no time limit. So a command that people stop using keeps its item, and a rarely used one can still show that it recovered.

### D4. A confirmed miss is told

The service keeps one open item for each command that misses. It updates that item and does not repeat it. The doctor check fails while an item is open, and the bootstrap advisory names it to the client. The item names the command, the implementation, the counts, the longest stage, and the split between work and waiting. It also names the last release on which the command met its bar, so the owner can return to it.

An alert arms after three full blocks with fewer than 8 slow calls each and no miss between them, and the service stores that state. Until then the doctor check shows `not met yet`, which the latency report counts as a failure. A command that the core serves is armed from its switch.

### D5. A slow core read goes back to Python only when Python is faster now

- **When to compare.** A core read has a confirmed miss. No earlier figure for Python takes part, because it is older than the vault and the load.
- **How.** The service sets the read to `shadow` for 60 calls. Python serves, and the core runs beside it on the same calls. Both times include the door. These calls count in no block, so they close no item.
- **Decision.** The service decides after all 60 calls, and never at an early lead. Python keeps the read when the calls on which only the core was slow outnumber the calls on which only Python was slow by at least 5. Otherwise the core serves again, also when the comparison ends early or does not reach 60 calls in 14 days.
- **Limit.** One comparison for each read and release.
- **Return.** Python keeps a read across releases. The read returns after a `shadow` run of 60 calls with fewer than 8 slow ones.
- **Writes.** A write never moves by itself. It cannot run twice, and a takeover of the writer costs more than a slow save. The open item goes to the owner, who can turn the switch.
- **Further switches.** No further command moves to the core while a core command has an open item, or while Python holds a read that the core lost. The owner can override this.

Most misses will end with the open item and a fix, because Python is slower than the bar today.

Alternatives rejected:
- **Comparing with a stored figure.** It is older than the vault and the load.
- **An automatic return to the previous core build.** It would also undo each correctness fix that the newer build carries. The open item names the last good release, and the owner decides.
- **A merge freeze after a miss.** It blocks the fix, and a false alarm stops every contributor.
- **Copying the service to measure it.** A second copy needs the memory of the first and does not have its load.

### D6. After Python's path retires

Then no other implementation can take a command back. The retirement piece of `move-the-evermatter-core-to-rust` decides how a service returns to a safe earlier build, before it removes a path.

## Risks / Trade-offs

- **A core command can stay slow until a fix ships.** The open item and the stop on further switches put the pressure on that fix.
- **A busy machine can cause a miss that no code change caused.** The comparison runs both implementations under the same load. The item shows waiting apart from work.
- **Two equal implementations can still part.** With 5% slow calls each, the margin is reached in 3% of comparisons, and with 20% in 15%. This holds because the decision waits for all 60 calls. The person loses nothing then, because the two are equally fast.
- **A comparison can make a slow read slower for 60 calls**, when Python is the slower one. It happens at most once for each read and release.
- **The comparison adds load to a slow service.** It stops under memory pressure, and the core then keeps the read.
- **A small installation rarely fills a block.** Its protection is the pull request check, and the doctor check says so.
