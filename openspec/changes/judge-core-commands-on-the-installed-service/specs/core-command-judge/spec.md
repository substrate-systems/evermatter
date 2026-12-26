# Spec Delta

## Purpose

Judge each sub-second command from its real calls on each installed service, say only what those calls show, and keep each miss visible until evidence closes it.

## ADDED Requirements

### Requirement: An installed service judges every sub-second command

The service SHALL judge each sub-second command against a live latency bar, whichever implementation serves it, from records that survive a restart. It SHALL judge a command apart from every other command with which it shares an internal or a public name, and SHALL show and name it apart. It SHALL confirm a miss from the number of slow calls in a block of calls.

#### Scenario: Python serves a slow command

- **WHEN** a sub-second command that Python serves has 5 slow calls among the first 20 of a block, over ten minutes or more
- **THEN** the service confirms a miss for that command

#### Scenario: Two commands share a public name

- **WHEN** two commands that people call by one public name are both slow
- **THEN** each has its own line in the doctor check and its own item
- **AND** the owner closes each of the two items by its own name

#### Scenario: The service restarts within a block

- **WHEN** a service restarts after 10 calls of a block
- **THEN** the 10 calls still count in that block

### Requirement: Each implementation of a command is judged apart

Under one name, the service SHALL judge three kinds of calls apart: those of Python, those of the core, and those that the core refused and Python served. The calls of one kind SHALL NOT reset or hide the evidence of another. The time that a refused call waited at the core SHALL count as part of that call.

#### Scenario: A slow core among calls of Python

- **WHEN** every call that the core serves is slow for ten minutes or more, and every sixth call of the name comes from Python
- **THEN** an item opens that names the core

#### Scenario: A repaired core among calls of Python

- **WHEN** the core has an open item, and its next 60 calls are fast while Python serves every sixth call
- **THEN** the item closes at the core's 60th call

### Requirement: A state says only what the calls show

The service SHALL give each name one state, with its calls and its slow calls: `slow`, `slow in bursts`, `just under the mark`, `met` or `not known yet`. The fetches of the hook can also read `late at the hook` or `recovering`. `met` SHALL need a full block of 60 calls with at most 3 slow ones, so that the p95 of the block is within the bar. A count that is unknown SHALL NOT read as zero, and a command without enough calls SHALL NOT read as `met`.

#### Scenario: One call short of a full block

- **WHEN** a command has 59 calls, all fast
- **THEN** its state is `not known yet`, with 0 slow of 59 calls

#### Scenario: Every call is slow, in bursts

- **WHEN** a command gets 60 slow calls within eight minutes on each of five days
- **THEN** its state is `slow in bursts`, with 60 slow of 60 calls
- **AND** the doctor check warns and names the command

#### Scenario: A few calls, all slow

- **WHEN** a command has four calls, all slow
- **THEN** its state is `not known yet`, and the doctor check names it with 4 slow of 4 calls

#### Scenario: The ledger is off

- **WHEN** the owner turns the call ledger off while an item is open
- **THEN** the item stays open, and says that new calls are not counted
- **AND** every other command is `not known yet`, without a count

### Requirement: A full block over the bar says so

A full block with 4 to 7 slow calls of 60 SHALL read `just under the mark`, and the doctor check SHALL warn about it. `not known yet` SHALL stand only where calls are missing or unknown.

#### Scenario: A full block over the bar

- **WHEN** 4 of the 60 calls in a full block are slow
- **THEN** the state is `just under the mark`, with 4 slow of 60 calls
- **AND** the doctor check warns and names the command

### Requirement: The fetches of the retrieve hook are judged apart

The service SHALL judge the recalls that the retrieve hook makes over REST at the start of a chat, and those before a prompt, each under a name of its own. Every other recall over REST SHALL have a ledger row and no state.

#### Scenario: Slow fetches beside fast recalls of an agent

- **WHEN** the fetches at the start of a chat are slow in the service, and an agent's own recalls are fast
- **THEN** the item names the fetch at the start of a chat, and the state of the agent's recall stays `met`

#### Scenario: A recall over REST that is not the hook's

- **WHEN** a program without the hook's header makes slow recalls over REST
- **THEN** each has a row, and no state changes

### Requirement: The context for a new chat arrives before the hook gives up

In at least 95% of the starts of a chat, and of the prompts, for which the hook gets context, that context SHALL arrive before the hook gives up. The service SHALL judge each share from what the hook saw, with the same blocks and states as the time in the service. A start or prompt that got no context SHALL count as a slow call does, whatever the reason. A miss at the start of a chat SHALL open an item. A miss at prompts SHALL make the doctor check warn and SHALL open no item.

#### Scenario: The hook gave up and the service still answered

- **WHEN** the hook gives up on a fetch at the start of a chat, and the service finishes that fetch later without an error
- **THEN** the fetch counts as one that did not arrive

#### Scenario: Prompts that the hook gave up on

- **WHEN** the service answers 60 fetches at prompts within its own bar, and the hook gave up on 12 of them, over ten minutes or more
- **THEN** the doctor check warns, and says that 48 of 60 arrived
- **AND** the time of these fetches in the service reads `late at the hook` and not `met`, and no item opens

#### Scenario: An answer in time that brings no context

- **WHEN** the hook gave up on a prompt, and its request at the next one brings only the saved involvement level
- **THEN** both prompts count as ones whose context did not arrive

#### Scenario: Prompts in the hook's pause

- **WHEN** the hook makes no request at some prompts, because the service did not answer the last ones
- **THEN** each of these prompts counts as one whose context did not arrive

#### Scenario: Contexts that come too late

- **WHEN** the mark held for three blocks, and then 5 of 17 fetches at the start of a chat do not arrive, over ten minutes or more
- **THEN** one item opens that says how many of them did not arrive before the hook gave up

#### Scenario: No service was there

- **WHEN** a fetch reached no service, so it has no row, and a later request of the hook tells of it
- **THEN** it counts as one that did not arrive

### Requirement: The share that arrived says what is known

The doctor check SHALL give the share of the known fetches that arrived, and how many are unknown. A fetch whose end no hook told within two days SHALL count as unknown, whatever the others do: never as arrived, and against `met`. Neither the mark nor the time in the service SHALL read `met` while that share is under 95%.

#### Scenario: The mark holds again

- **WHEN** a full block of fetches passes, and the share of the last 14 days is still under 95%
- **THEN** the state is `recovering`, beside that share

#### Scenario: The hook never told

- **WHEN** 4 of 60 fetches at the start of a chat have no known end after two days, and all others arrived
- **THEN** the state is `not known yet`, and the doctor check gives 4 as unknown

#### Scenario: A clock that ran ahead

- **WHEN** one fetch without a known end has a time in the future, and others have waited two days
- **THEN** the others count as unknown

#### Scenario: A hook of an older release

- **WHEN** every fetch comes from a hook that does not name its fetches
- **THEN** the state is `not known yet`, and the doctor check says that no end is known

### Requirement: Only the owner's hook decides about the marks

The service SHALL take the word of a hook only from the owner, and SHALL ignore that of any other caller without an error.

#### Scenario: Another caller sends the header

- **WHEN** a caller who is not the owner recalls over REST and sends the header of the hook
- **THEN** the recall is answered as without the header, and no mark counts it

### Requirement: The hook tells how its fetches ended with its next one

The retrieve hook SHALL keep how each of its session fetches ended, and for how long it waited, and tell it with the next fetch of any session that shares its state. A prompt in its pause SHALL have an end too. It SHALL make no request for this and SHALL NOT wait longer for the service because of it. It SHALL tell an end until a service has answered the request that carried it, for one day at most. What it keeps and tells SHALL hold only the kind of the fetch, a random id, the end and times.

#### Scenario: The service was restarting

- **WHEN** two fetches fail while the service restarts, and the next one is answered
- **THEN** that next request tells both ends, and the one after it tells neither

#### Scenario: Two chats write at the same time

- **WHEN** another chat replaces the hook's file while the hook reads it
- **THEN** the hook reads it again, and the ends in it are kept

#### Scenario: An older service

- **WHEN** the service does not know the header that carries the ends
- **THEN** it answers the fetch as before

### Requirement: Met holds for the implementation that serves the name

`met` SHALL come from a passed block of the implementation that served most of the name's last 60 calls. A name SHALL NOT read `met` while another implementation has an open item, or while one that still serves the name has a miss, a burst or a block just under the mark.

#### Scenario: The core was fast and Python serves now

- **WHEN** the core passed a block, and Python then served 40 calls of the name
- **THEN** the state is `not known yet`

#### Scenario: The core is slow in a burst

- **WHEN** Python passed its last block, and the core then has 5 slow calls within a minute
- **THEN** the state is `slow in bursts`

#### Scenario: The core takes over a command that was slow in Python

- **WHEN** Python has a miss without an item, and the core then serves 60 fast calls of the name in a row
- **THEN** the state is `met`, and the doctor check still counts Python's slow calls

### Requirement: No state hides a slow call

Beside the states, the doctor check SHALL count each slow call and each call that the core refused in the last 14 days, for each name. No block and no closed item SHALL change these counts. Each name that the service serves SHALL have a state, also when nobody called it.

#### Scenario: Slow calls after a passed block

- **WHEN** a block of 60 calls passes with 1 slow call, and 4 more slow calls follow
- **THEN** the state is `met`, and the doctor check names 5 slow of 64 calls

#### Scenario: Many fast refusals

- **WHEN** the core refuses every sixth call of a name, and Python answers each of them in time
- **THEN** the doctor check names how many calls of the name the core refused

#### Scenario: One name of a command is not used

- **WHEN** people read plans and nobody adds one, and both are names of one command
- **THEN** the name that adds a plan is listed as `not known yet`, with zero calls

### Requirement: A confirmed miss opens one item

On a confirmed miss, the service SHALL open one item for the command and the implementation that missed. It SHALL update the item while the miss lasts, and SHALL tell every client about it in the bootstrap. The doctor check SHALL fail while an item is open.

#### Scenario: A client starts after a miss

- **WHEN** a client starts a session while an item is open
- **THEN** its bootstrap names the slow command and says where to read the rest

#### Scenario: An upgrade while an item is open

- **WHEN** an upgrade or restart preflight runs the doctor while an item is open
- **THEN** the latency check fails, and the preflight still passes

### Requirement: An item says what was slow and what happened since

An item SHALL name the command, the implementation, the counts, the longest stage and the last release that is known to have met the bar. It SHALL give the date of the miss, and the calls and slow calls since then.

#### Scenario: The command stays slow

- **WHEN** a second block of an open item is slow
- **THEN** the item keeps its date, and its count of slow calls since then grows

#### Scenario: A block over two releases

- **WHEN** a passed block has calls of two releases
- **THEN** the service takes neither of them as a release that met the bar

### Requirement: Python opens an item only after it held the bar

A command that Python serves SHALL open an item only after three passed blocks on that installation with no miss between them. Before that, a confirmed miss SHALL read `slow` without an item. A command that the core serves, and calls that the core refused, SHALL open an item from their first miss.

#### Scenario: A new installation is slow from the start

- **WHEN** a command that Python serves has a confirmed miss before its third passed block
- **THEN** its state is `slow`, and the doctor check names it and warns
- **AND** no item opens

### Requirement: Only a full passed block closes an item or counts towards one

A block passes when it has 60 calls and at most 3 slow ones. Only a passed block of the implementation that missed SHALL close its item or count as passed. A miss in the ten minutes after a start SHALL need a passed block of such calls. No item SHALL close for its age. A call that failed or was refused within the bar SHALL NOT count.

#### Scenario: The command recovers

- **WHEN** a full block of 60 calls after a miss has at most 3 slow calls, all served as the slow calls were
- **THEN** the item closes

#### Scenario: People stop using a slow command

- **WHEN** a command with an open item gets 25 fast calls and then none for a month
- **THEN** the item stays open

#### Scenario: One burst of slow calls

- **WHEN** 8 of the 60 calls in a block are slow, all within one minute
- **THEN** the block opens no item, closes none, and does not count as passed

### Requirement: An item for refused calls closes when the refusals end

The item for calls that the core refused and Python served SHALL also close when a full block of the core's own calls passes with no counted refused call during that block. A block that began before the call ledger was on again SHALL NOT close it.

#### Scenario: The refusals are fixed

- **WHEN** 60 calls that the core served have at most 3 slow ones, with no counted refused call meanwhile
- **THEN** the item for its refused calls closes

#### Scenario: The core still refuses some calls

- **WHEN** the core refuses a call within that block, and Python serves it
- **THEN** the item stays open

### Requirement: The owner closes an item that no call decides

An item SHALL say so when no call decides about it any more. This holds when the name can get no call, when no call of the implementation was counted for 14 days, or when none of the name's last 60 counted calls was one. The owner SHALL then be able to close the item by name. The service SHALL refuse this for any other item.

#### Scenario: A renamed command

- **WHEN** a command with an open item is renamed
- **THEN** the item says how the owner closes it, and it closes when the owner does so

#### Scenario: The core is switched off

- **WHEN** the core has an open item, and then Python serves 60 calls of the name without asking the core
- **THEN** the item says that no call decides about it any more, and the owner can close it

#### Scenario: The command is slow again after a closing

- **WHEN** the owner closed an item, and later calls of the same implementation have a confirmed miss
- **THEN** a new item opens with the date of that miss, also where only the doctor reads the calls

#### Scenario: Calls still decide

- **WHEN** the owner asks to close an item whose implementation still serves the name
- **THEN** the item stays open, and the answer says what closes it

### Requirement: A call that nobody counted is unknown

A time in which calls can have come without a record SHALL NOT read as a time without calls. While the call ledger is off, only an item whose name can get no call SHALL be open to closing by the owner. After such a time, the 14 days without a call SHALL begin anew. The doctor check SHALL say for 14 days which calls its counts can miss.

#### Scenario: The ledger is off for a fortnight

- **WHEN** the call ledger of the service is off for 15 days while an item is open
- **THEN** the item does not say that no such call came, and the owner cannot close it

#### Scenario: Only the doctor's own ledger is off

- **WHEN** the doctor runs with the call ledger off, and the service with it on
- **THEN** the states and counts are the same as when both have it on

#### Scenario: The ledger is on again

- **WHEN** the call ledger was off, and has been on again for three days
- **THEN** the doctor check says up to which day calls can be missing
- **AND** the owner can close an item for want of calls only 11 days later

### Requirement: The doctor tells of a lost state

When the service finds the judge's stored state missing, unreadable or of another version, and the ledger has older calls that a service judged, the doctor check SHALL say so for 14 days. It SHALL name what the judge no longer knows. Where no service stores a state, the doctor check SHALL say that no service judges calls there, and SHALL NOT warn for that.

#### Scenario: The state file is gone

- **WHEN** the state file is deleted while the ledger has judged calls older than 14 days, and the service then starts
- **THEN** the doctor check warns, and says that older items are gone

#### Scenario: Only stdio servers run

- **WHEN** no HTTP service ever ran, and the ledger has judged calls older than 14 days
- **THEN** each doctor check says that no service judges calls there
- **AND** none says that a state was lost

#### Scenario: A first start

- **WHEN** a service starts with a judge for the first time
- **THEN** the doctor check says nothing of a lost state

### Requirement: The judge changes nothing by itself

A state or an item SHALL NOT move a command between implementations. It SHALL NOT stop a release, an upgrade or a pull request.

#### Scenario: A core command misses

- **WHEN** a command that the core serves has a confirmed miss
- **THEN** the core still serves it, and the item stays open
