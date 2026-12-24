## Context

`request_latency_contract.json` holds the latency bars. `programme-public-warm` names every sub-second command, but the service does not observe that bar. At the live boundary, search and page read have a threshold, activation has its own, and every other command falls to `mcp-observed`, which has none.

`latency_watch.py` keeps recent samples in memory, so a restart loses them. The call ledger is on disk, and the doctor check reads it through the same module. A judge of both languages also needs to know what served each call, so this change adds that to the ledger row.

## Goals / Non-Goals

**Goals**
- A core command that gets slow on an installed service is noticed there, in either language, and stays visible until it is fixed.
- Every state says only what the calls show. What is unknown reads as unknown, never as met and never as zero.

**Non-Goals**
- The judge turns no switch, returns no command to Python, and stops no release or pull request.
- No judgement of ancillary commands.

## Decisions

### D1. An installed service judges every sub-second command

- **Source.** The judge reads the call ledger, so a restart loses nothing. It stores its counters and the last sequence number that it read, so a start reads only newer rows. Each row has `implementation`: `python`, `core`, or `fallback` when the core refused and Python served.
- **Name.** The internal command, the public name, and whether the search is deep. The internal command gives the latency class. One internal command can serve a read and a write, one public name can cover a fast and a slow command, and a deep search has its own bar. None of these may share a state, a line in a text, or a target of `close-item`. So a text shows the command too, unless the public name stands for that command alone.
- **Side.** Under one name, the calls of `python`, `core` and `fallback` are three sides. Each side has its own blocks, misses and item. Rows of the sides mix while the core serves a name, so the calls of one side neither reset nor cover the evidence of another. A refused call waited at the core first, and that time counts in its total.
- **Bar.** The contract gains two live bars at the dispatch boundary: 1000 ms at p95 for all sub-second commands, and 5000 ms for a deep search.
- **Blocks.** The calls of one side form blocks of 60. A miss is confirmed at 5 slow calls among the first 20 of a block, or at 8 among 60, when the slow calls span at least ten minutes. A block ends there, at its 60th call, or when it is 14 days old. A block passed when it is full and has at most 3 slow calls, because with a fourth its p95 is over the bar. A full block with 4 to 7 slow calls is neither a miss nor a pass. It reads `just under the mark`, closes nothing and arms nothing.
- **Start-up.** Calls in the ten minutes after a start form their own blocks. They can open an item, and they never read `met`.
- **Left out.** A call that failed or was refused within the bar does not count, because it did not do the work. Probe clients stay out.

| State | When | Counts shown |
|---|---|---|
| `slow` | A side has a confirmed miss that nothing has closed. | The block that missed, for each such side. |
| `slow in bursts` | The running block of a side, or its last ended one, has the slow calls of a miss, but they came within ten minutes. | That block. |
| `just under the mark` | The last ended block of a side is full and has 4 to 7 slow calls: its p95 is over the bar, and these are too few for a miss. | That block. |
| `late at the hook` | Only for the time of the hook's fetches in the service (D3). That time is within the bar, and the mark on what the hook saw is not. | The block of the time in the service. |
| `recovering` | Only for a mark on what the hook saw, and for the time in the service beside it. The last ended block passed, and the share of the last 14 days is still under the mark. | That block. |
| `met` | The last ended block passed, outside the start-up time. It is a block of the side that served most of the name's last 60 calls. | That block. |
| `not known yet` | Anything else. | The calls and the slow calls of the last 14 days. |

The first state that fits is shown. So `met` also needs that no other side has an open item, a miss, a burst or a block just under the mark. An open item holds the state until it closes. Each of the others holds it only while its side still serves the name, as D2 defines that. Otherwise a slow Python would keep a name at `slow` after the core took it over. The doctor check warns about every state except `met`, `recovering` and `not known yet`.

A block decides a state, and slow calls outside that block must not stay unseen. So the doctor also names every slow call of the last 14 days, whichever block or side it was in, and every call that the core refused. These counts come from a count per day, which no block and no closing changes.

Each name that the service serves has a state, also beside a used name of the same command. Without a call it is `not known yet`, with zero calls. Evidence lasts 14 days. With the ledger off, the open items stay, and every other name is `not known yet` without counts.

A missing row says that no call came only for a time in which each call got its row. The service's judge stores whether the ledger is on for its calls, and when it was on again. A reader such as the doctor uses what is stored, and its own setting only where nothing is. A failed write to the ledger leaves its own mark. While the ledger is off, no rule reads anything from missing rows. After that, 14 days without a call begin at the later of the two times.

The limits come from the binomial distribution. Each cell is the chance that a block has at least that many slow calls:

| True share of slow calls | 5 of 20 | 8 of 60 |
|---|---|---|
| 2% | 0.004% | 0.003% |
| 5%, exactly at the bar | 0.3% | 1.0% |
| 20% | 37% | 93% |
| 50% | 99% | 100% |

The table assumes that each call is slow or fast on its own. Calls that wait for the same cause are slow together, so a service can confirm more misses than the table says. The ten-minute span keeps a single burst from opening an item. The burst is still shown, because a command can be one that is called only in bursts.

A command at 5% slow calls, exactly at the bar, passes a block in about two of three cases, and one at 1% in nearly all. So `met` can come late for a command near the bar, and it never stands beside a p95 over it.

A p95 over 30 calls would rest on the second slowest call. A command with 4% slow calls would then miss a third of its windows.

### D2. A confirmed miss opens one item, and only evidence closes it

A caller waits for whichever side serves the call, so a miss of any side opens an item. The service keeps one item for each side of a name, updates it, and does not repeat it.

- **Where it shows.** The doctor check fails while an item is open, and the bootstrap names it to every client. The failed check does not fail the preflight of an upgrade or a restart, because the fix ships by one.
- **What it says.** The command, the side, the counts of the block that missed, the longest stage, and the split between work and waiting. It gives the date of the miss and the slow calls since then, such as 30 of 90. It names the last release that is known to have met the bar. A block with calls of two releases proves neither.
- **When it opens.** At the first miss of the core, or of the calls that the core refused. Python needs three passed blocks first, with no miss between them. Before that its miss reads `slow` without an item, so a new installation does not start with an alarm. A miss just after a start does not break the three blocks, because start-up calls form their own blocks. It becomes an item when the third block passes.

An item closes in one of three ways:
1. A full block of the same side passes. While the miss stands, that block has no time limit. So a command that people stop using keeps its item, and a rarely used one can still show that it recovered. A miss in the start-up time needs a passed block of start-up calls.
2. For calls that the core refused: a full block of the core's own calls passes, with no counted refused call during it. No block of refused calls would fill once the refusals are fixed. A refused call that then failed within the bar does not count (D1). A block that began before the ledger was on again does not close this item. Python's own calls say nothing about refusals, so their blocks do not close it either.
3. No call decides about it any more, and the owner runs `evermatter logs close-item NAME`. There are three such cases:
   - The name can get no call, because it was renamed or left the class.
   - No call of the side was counted for 14 days in which each call got its row.
   - None of the name's last 60 counted calls came from the side. A core that is switched off shows in this way. These calls can be from before a time without counting. If the owner then closes the item of a core that was switched on meanwhile and is still slow, a new item opens, and only the first date is lost.

The item says which case holds, and gives the command. The command refuses an item that calls still decide. The judge reads the last two cases from the rows and not from the switch, because the doctor and the command line can run with another environment than the service. While the ledger is off, neither of these two cases holds, and the item says that new calls are not counted. The serving process holds the state, so the command writes the closing to a file that the judge's next pass reads. A closing ends only what came before it. A later miss opens a new item, also when a replay reads the calls from before and after the closing together.

The doctor's advice states the first two rules.

Alternatives rejected:
- **Closing an item for its age.** A slow command that people avoid would look repaired.
- **A command that closes any item.** An item could then go away while its command is still slow.
- **One block over all sides.** A fast Python would hide a core that is slow for every sixth caller, and an item could not say what to fix.

### D3. The hook tells what only it saw

The retrieve hook recalls over REST at the start of a chat and before a prompt, and gives up after a fixed time. The service cannot see that. It answers late, and its row reads like every other.

- **The row.** Each recall over REST that passed the key check leaves a row like that of an MCP call. It is written after the reply, so nobody waits for it. A caller who left still gets a row, because that call matters most here. The rows wait in a queue of a fixed size. When a stopped disk fills it, a further row is lost, and only memory notes the gap at that moment. The writer marks it beside the ledger with the next row. So nothing on the event loop waits for the disk or for the ledger's lock.
- **Whose word counts.** Only a header from the owner's own key goes into the row. The service ignores that of every other caller without an error.
- **Why the hook's own log was not enough.** That log stays on the client's machine, where neither the judge nor the doctor of the service reads it, and nothing in it joins a fetch with what served it.
- **The word of the hook.** The hook gives each fetch a random id, and keeps its end in a small file beside its other state, with the time that it waited. The end is one of five: the context arrived, no answer came before the hook gave up, the fetch failed, an answer in time brought no context, or the hook paused and asked nothing. The next fetch of any session of the same client profile tells the ends in a header. So there is no second request and no new wait. An older service ignores a header, while it would refuse an unknown field of the body. An end is told until a service answered the request that carried it, and for one day at most.
- **Names.** `chat start fetch` and `prompt fetch` are judged by their time in the service, as every other name. `chat start arrival` and `prompt arrival` are the marks on what the hook saw: in at least 95% of the cases the context arrives before the hook gives up. They use the blocks of D1, and a chat or prompt without its context takes the place of a slow call, whatever the reason. So they get the same states, items and rules for closing. Their calls are the chats and prompts whose end is known or given up as unknown. A miss at prompts is shown and makes the doctor warn, but opens no item yet.
- **No `met` beside a missed share.** The hook gives up on a prompt before the bar on the time in the service is reached. So that time alone never reads `met`: it does only when the mark on what the hook saw reads `met` too.
- **Unknown stays unknown.** A fetch without a word for two days counts in a block as unknown. A block with more than 3 calls that were slow or unknown does not pass. Until the two days are over, the doctor counts the fetch as unknown beside the state. Each fetch has its own two days, so a wrong time of one holds back no other.
- **What the judge keeps of the fetches.** It keeps those without a word, and for an hour the ids of those that no hook tells again. A told end can come twice only until the hook had an answer to a request that carried it. The hour is for another chat whose request carried it too and whose row comes later. The rest is in the counts of each block, so the file does not grow with the prompts of two days.
- **A fetch without a row.** It never reached a service. When the hook tells of it, it counts for what served the request that tells it.

Alternatives rejected:
- **A second request that reports the end.** It costs a request for each fetch, and it fails when the service is down, which is when the word matters.
- **An assumed limit on the time in the service.** It leaves out the way to the service and back and the hook's own work, and it would call a fetch in time that the hook gave up on.
- **One name for all recalls.** Fast fetches of the hook would then cover an agent's slow recalls.

### D4. Limits of the judge

- **A save of files includes their transfer.** `preserve_artifacts` and `capture_source` can fetch a file's bytes inside the call, and the judge reads the time of the whole call. `move-the-evermatter-core-to-rust` counts only the commit of `preserve_artifacts`. So an item for these commands can mean a slow transfer, and its longest stage does not name the transfer yet.
- **An abandoned call is not seen.** An MCP call that the client cancels before it ends leaves no ledger row. A command that is so slow that clients give up therefore shows fewer slow calls than people had.
- **Only MCP calls and the hook's fetches are judged.** Another recall over REST has a row and no state. Every other call over REST, and each one of the command line, has no row.
- **The last fetch of a client profile that goes quiet stays unknown.** The hook has no next fetch that could tell of it. The same holds for a hook that was stopped before it wrote the end, and for one of an older release.
- **A hook that sends the turn itself names no fetch.** Its recall has a row, and no state shows how often it came too late.
- **A prompt without its context counts against the mark, whatever the reason.** The hook tells two reasons beside a late or failed answer. `no_context` is an answer in time that brought nothing: the saved level alone, which the hook asks for after it gave up, a service that had nothing to give, or a new map without room. `paused` is a prompt in the hook's pause: after two fetches without an answer in a row it makes none at prompts for a minute, and for longer each time that this goes on, up to ten minutes. So the mark also counts the one prompt at which the hook learns that the person turned the context off. A context that the session already has counts as one that arrived. A hook without a key for the service asks nothing, and nothing tells of its prompts.
- **What the hook says is taken as it is.** Who has the key can tell any end. The mark guards against a mistake and not against its owner.
- **Rare refusals go on after their item closes.** 60 calls of the core without a refusal between them close the item for refused calls. A core that refuses one call in a hundred passes such blocks. The doctor still counts those refusals and their slow calls for 14 days.
- **A name with few calls shows a switched-off core late.** Below 60 calls, only 14 days without a call of the core show it. Until then the owner cannot close the item.
- **An item from just after a start can stay for months.** It closes after a passed block of 60 start-up calls, and a service that rarely restarts gets few of them. The owner cannot close it while its side still serves the name. A block of other calls does not close it, because it says nothing about a cold start.
- **A lost state file loses what is older than 14 days.** The judge then reads the last 14 days of the ledger again. Older items are gone, and so is the last release that met the bar. The judge also forgets that Python passed three blocks. A slow Python then reads `slow` without an item until it passes them again. A time with the ledger off is forgotten too, so a block of the core over that time can close the item for refused calls. The service notes at its first pass that the file was missing, could not be read, or came from another version, and the doctor says so for 14 days. When the ledger has no older judged row of an HTTP service, nothing is said. A file that is deleted beside a running service is written again at the next pass, and nothing is lost.
- **Without a service, only the doctor judges.** Where only stdio servers run, nobody stores a state. The doctor then says that no service judges calls here, and shows the last 14 days. An item from before that time is gone.
- **The setting of a stdio server is not known.** The service stores whether the ledger is on for its own calls. A stdio server that runs with the ledger off leaves out its calls, and nothing says so. What the service stored last holds until a service runs again.
- **The judge does not protect its files.** `close-item` does not check who runs it, and any program with write access to the state folder can change the judge's files. The rules for closing prevent a mistake, not a deliberate change.
- **An item waits for a reader.** Nothing is sent to the owner. The item shows when someone runs the doctor, or when a client starts a session and its agent tells the owner. Only the HTTP service runs the judge, so a client that starts its own stdio server is told no items.

### D5. Every place that leaves out a call or ends a count

The judge may leave something out only where the reader can tell. This table lists each place where the code does so, and what the reader of the doctor check then sees. A change to the judge updates the table.

| Place | What goes | What the reader sees |
|---|---|---|
| **Calls** | | |
| No ledger row: the client cancelled the MCP call, or it came over the command line, or over REST for another command than the recall | The call | Nothing. D4 names this limit. |
| A recall over REST without the name of a fetch that is judged | Its state | Nothing. It has a row. |
| A recall over REST that its key, its query or its credential kept out | The call | Nothing. The counters of the latency watch have it. |
| More rows wait than the queue takes, because the disk stopped | The row | The same as for a failed write, once the next row is written. |
| No hook tells how a fetch at the start of a chat or at a prompt ended | Whether it arrived | It counts as unknown beside the share, and after two days also against `met`. |
| A hook does not name its fetch, or the header has another form | Which fetch it was, and the ends that it tells | The mark counts nothing for it. Without any other fetch, it says that no end is known. |
| A fetch reached no service, and the hook told of it for a day in vain | The fetch | Nothing. No service saw it. |
| The hook has no key for the service, or the person turned the context off | The prompts of that time | Nothing. Nobody waits for a context. |
| The hook asks for the saved level alone, or pauses, and its next fetch does not come within a day | The prompt | Nothing. The ends of other prompts tell that context is missing. |
| More ends wait than the hook's file takes | The oldest ends | Those with a row count as unknown after two days. The others leave no trace. |
| Another caller than the owner sends the hook's header | The header | Nothing. The recall has a row, and no mark counts it. |
| A recall over REST has an argument that the command does not have | Its name and its text | The row says that the call was refused, and why. |
| Row of a probe, or of a command outside the class | The call | Nothing. No person waited, or the bar is not for that command. |
| Call that failed or was refused within the bar | The call | Nothing. A command whose calls all fail at once looks like one without calls. |
| Row that cannot be read | The call | The source coverage of the doctor counts recent rows of this kind. |
| Call without a total time | The call | Nothing. |
| A write to the ledger failed | The call | The doctor names the day of the last failed write for 14 days. The calls of that time can also be missing from a block that closes the item for refused calls. |
| The ledger is off | Every new call | The doctor says so, and each open item whose name can still get calls. Counts are absent, not zero. |
| The ledger is on again | The calls from while it was off, for good | The doctor says for 14 days up to which day calls can be missing. A running block goes on over the gap. |
| First pass of the judge | Calls older than 14 days | Nothing on a first start. For a lost state, see the last group. |
| A command joins the class, or gets a new public name | Its earlier calls | `not known yet` under the new name. The old name keeps its item. |
| **Blocks** | | |
| A miss is confirmed | The running block, and the ended one before it | `slow`, with the counts of that block and of the calls since. |
| Another miss follows | The counts of the earlier block | The new block. The date and the calls since are still those of the first miss. |
| A block ends for its age | Its calls from before the last 14 days | The 14-day counts have the others. |
| A new block ends | The ended one before it, also a burst | The state of the new block. The 14-day counts have the slow calls of the old one. |
| A block has calls of two releases | The proof for either release | The last release that is known to have met the bar. |
| Slow calls without a CPU time | Their share of the work and waiting times | The two averages are of the other slow calls. |
| **States** | | |
| The first state that fits is shown | A burst or a passed block of another side | The slow side. The 14-day counts add up all sides, and the doctor's details split them. |
| One side has a miss just after a start and another miss | The one just after a start, until the other closes | The other miss. The 14-day counts have both. |
| Python has a miss before it passed three blocks | The item | `slow`, with the reason why it has no item. |
| Too many prompts got no context in time | The item | `missed`, and that this mark opens no item yet. |
| Evidence turns 14 days old | A burst, a passed block, or a miss without an item | `not known yet`. An open item stays. |
| A side serves none of the name's last 60 calls | Its burst, or its miss without an item | The state of the side that serves. The 14-day counts have the slow calls. |
| A name that is no longer served has no call for 14 days | Its row | Nothing, unless it has an open item. |
| **Items** | | |
| A passed block closes an item | The item | The new state. The 14-day counts have the slow calls. |
| The core's block closes the item for refused calls | The item | The 14-day count of refused calls. A refused call that failed within the bar is not in that count. |
| The owner closes an item | The item | The 14-day counts. A new miss opens a new item. |
| **What is kept** | | |
| The state file is lost, cannot be read, or is of another version | Items older than 14 days, the last good release, Python's three passed blocks, and the note of a time with the ledger off | The doctor says so for 14 days, once the service has noted it. |
| The state file and the ledger are lost together | Everything | The same as on a first start. |
| No HTTP service runs | Everything older than 14 days | The doctor says that no service judges calls here. |
| A release changes a bar | Nothing, and nothing is counted again | Older calls stay slow or fast by the bar of their time. |
| The latency line of the compact core | The public name, and the items after the first | The command, and how many more items there are. Several names can share that command. The section that the line points to has the full name. |
| The compact bootstrap | The items after the first five | The oldest item in words, four names, and how many more there are. The full profiles have all. |

## Risks / Trade-offs

- **A busy machine can cause a miss that no code change caused.** The item shows waiting apart from work.
- **A small installation rarely fills a block.** Its commands stay `not known yet`, and the doctor names the slow calls among them.
- **A rename or a switched-off core leaves work for the owner.** The item stays until the owner closes it, and its text gives the command.
