# Design

## Context

- The front of the Rust core takes every connection of the service on an owner's machine. It is a process of its own and outlives the engine and every worker.
- Its hook `front/record.rs` is called once, at the end of a call that the worker answered. A call that is refused, times out in the queue or finds no worker returns earlier and never reaches it.
- The front keeps the body of an MCP call. It keeps the body of an `/api` call only when the comparison of both programs asks for it, and it keeps nothing of a body above its limit.
- The front's start order carries a key, its limits and a socket. It knows no state folder and does not read the store.
- The core can tell that a text may hold a credential (`save/secrets.rs`), not where. Python finds the exact places (`capture_redaction.redact`). Both leave an ordinary password, because it has no form of its own.
- ChatGPT names the conversation in the call's `_meta`. What other clients send is not proven; task 2.5 finds out.
- Evermatter's backup on an owner's machine stages only state families that are registered as not rebuildable.

## Goals / Non-Goals

**Goals**
- The owner finds within one minute what a call asked and what it got, also when it failed; in the second step, what recall left out and why.
- No caller notices the recording, in time or in answers.
- No place outside the vault's own state shows a word of it.

**Non-Goals**
- Judging a reply.
- Reasons for a recall that Python answers.

## Decisions

### D1. One file, and each process writes what it knows

The recording is one SQLite file in WAL mode, `.call-recording.sqlite`, in the vault's state folder, with mode 0600. The service manager names the folder in the front's start order.

- The **front** writes calls and bodies. It always mints the id of a record, because an id that a client chooses can repeat and would merge two calls. Only the front creates or changes tables. The file carries a version, since the front outlives an engine of another release; a process that does not know the version writes nothing, and the service's status says so, because the file cannot.
- The **engine** writes the candidates and reasons of a recall under that id, after its answer has left. It already knows the state folder. The id reaches it through the worker, which passes it on only for the owner's own call, only for the call whose answer is sent, and only while the recording is on. Without the id the engine collects nothing. So a guest's recall and a copy that only compares the two programs leave no reasons.

The page shows reasons only when the record says that the core's reply was sent.

Tables: `state` (on since, ends at, length), `calls`, `bodies`, `candidates` and `gaps` (time, process, cause, count). If the engine's part is missing, the page says "reasons not recorded". No message between the processes carries a reason, so none can delay an answer.

`secure_delete` is on, `auto_vacuum` is incremental, and each deletion ends with a truncating checkpoint, so deleted words leave the main file and the write-ahead log. That checkpoint fails while the other process reads or writes, so it is repeated until it succeeds, and the page says "deleting" until then.

*Rejected: sending reasons through the worker to the front.* It would need a new message format between three processes and a rule for each way in which it is lost. *Rejected: the process log.* It is rotated, shared with support and read by more people than the owner. *Rejected: new columns in `served_context`.* Its rows live 30 days for everybody, and other code depends on them.

### D2. Decide at arrival, write after the reply

While the recording is off, each place below reads one atomic flag and goes on: nothing is allocated. At its start the front asks
once whether the file exists. Without a file it opens nothing. With one it reads the state, since a recording continues after a
restart and its deletions stay due after it ended.

While it is on:

1. **At arrival**, before the body passes, the front decides whether the call is recorded (`trace::wants`). It then keeps the parts of the body up to 2 MiB and counts the rest. The parts are shared, not copied. The keeping for the recording is separate from the front's own, which drops a body that is too large. All calls in
   flight share one limit of 64 MiB for it. A call that finds no room under it passes as always; its record keeps what it has,
   says that the rest was not kept, and the gaps count it.
2. **Before the reply**, the same answer decides that the reply's parts are kept, up to 2 MiB.
3. **At every end** of a call the front hands over what it has: after a complete reply, after a broken one, and at each early return (refused at the door, queue full, body too slow, too large, no worker, client gone). A guard value that is created as soon as a request has its head, before any refusal, does this when it is dropped, so a new early return cannot forget it. An early return gives the guard the refusal that it sends. The guard is owned by the part that sends the reply and is dropped with it, so it hands over only after the last byte or after the connection broke.
4. The hand-over is a `try_send` into a queue with room for 1,000 calls and 64 MiB. A full queue drops the call and counts it. One thread masks and writes up to 50 calls in one transaction.

The file notes a clean stop. If that note is missing at the next start, the page shows a gap of unknown size at the end of the earlier run.

A panic in the writing thread is caught at its top. The thread logs the place in the code and not the message, adds a gap and starts again, at most once a minute. The types that hold bodies have no `Debug` or `Display`.

### D3. Who called decides what is kept

The worker answers the front's question about the caller with the principal that it verified, whether that is the vault's owner, the kind of credential (a session, the owner's own key, a token derived from it) and a stable id. It never returns a key, a token or a plain hash of one. Which program made the reply is known to the front itself, because it decides there whose reply goes out.

The front treats a caller without a session as no login when it decides whether the core may answer a read. The new kinds must not change that: they describe a caller for the recording and open no read. A test holds this.

| Caller | Kept |
|---|---|
| The vault's owner | Everything in the specification |
| Another person | Time, tool, status, size |
| Not established | Time, tool, status, size, and the words "caller not established" |

A call that no worker saw has no fresh answer, and those are the failed calls that matter. So the front remembers, in memory only, a keyed hash of each credential that the worker has confirmed as the owner's, for ten minutes after the confirmation. The key of that hash is random for each run of the front. A failed call with a remembered credential is kept with its words. Any other failed call is kept as "caller not established". The worker's half of the question is a precondition and is built with the front.

### D4. The switch and the page are addresses of the front, not tools

The front serves the page `/studio/recording` and a few addresses below `/api/recording/`. They are in no tool list, no command registry and no generated description for clients.

Each request there is checked by the worker. It accepts the owner's own key. It refuses a token that was issued to a connected client, one that was derived from the owner's key for a purpose, and a Cloudflare Access sign-in: that proves who somebody is, not that they are the owner, and Access can admit other people. If an Access identity is ever bound to the vault's owner, that one can be accepted too. Today the check for `/api` accepts such a derived token like the key itself, so the kind of credential from D3 is needed here. A request that changes something must come from the same origin, as the Studio's do.

Switching on takes two requests. The first returns the warning for the chosen length and a random number, valid once and for five minutes. The second returns that number. Nothing is stored about a warning that was not confirmed.

`evermatter recording` lists and shows calls and deletes them. It is a command of the core that reads the file as the user who runs it. It cannot switch the recording on.

### D5. Time and length

Every write and every read first compares the clock with the end and the times of deletion. The file also keeps the latest time that it has seen; a clock that moves back counts as that time. Deletion runs at each start before the addresses open, and then each hour.

The owner chooses between seven days, which is marked, and no end.

### D6. Reasons come from the code that decides

Recall gets a collector that is `None` while the recording is off. Each place that leaves a candidate out already has it in hand and adds its reference, the place in the reply, the stage and the reason.

| Last stage that it reached | Why it stopped there |
|---|---|
| found | too few shared words; meaning too far; not read in time |
| matched | replaced by a later version; not in force on this day; already shown in this conversation |
| ranked | no room in the reply; its page had its share; enough of this kind |
| fitted | not allowed for this caller; withdrawn while the reply was made |
| released | none: it is in the reply |

The match and the room are separate because they are repaired in different places: a line that the match dropped needs a better match, and a line without room needs a better order or more room.

The reasons are one Rust enum. They name branches of the code, not things that an owner names, so they are no vocabulary. Recall's code is the authority for the final set: where a branch has no fitting reason above, the enum gets one.

The collector keeps 2,000 candidates, those nearest to the reply first, and counts the others.

*Rejected: running the recall again when the owner opens the page.* The vault has changed by then, and the result would look like what the agent got without being it.

### D7. Masking finds the place

The core gets a function that returns the places of what `capture_redaction.redact` would remove: card numbers by issuer, length and check digit, and every form of the credential patterns. It masks these places and nothing else. One shared file of examples runs through Python and through the core, and both must remove the same. A new Python form without one in the core fails that test.

It searches decoded text only. In raw JSON a line break is written as `\n`, whose `n` then touches a key at the start of the next line, and the patterns no longer see where the key begins. The text of a tool's reply is itself JSON, so a string that parses as JSON is decoded again, as deep as it goes. Each place is mapped back to the original bytes, and only those bytes are masked. A reply's text is one long string, so masking a whole value would hide the whole reply.

Where a reply is an event stream, its frames are read first. A body that was cut or broke off is decoded up to the cut, in the same way. The last value, which the cut left unfinished, is searched too, and its last unbroken run of characters is dropped with a mark, since a key could begin in it.

Kept headers: the client's name and version, the protocol version, the session id, the content type and length. All others are left out by not being in this list. Addresses for sign-in and tokens are not recorded at all.

### D8. A deleted page does not reach into the recording

An agent that wrongly deletes a page is a case for which the owner needs the recording. If the deletion of a page blanked the records that name it, that agent would erase the proof, and one page would take a reply about twenty others with it. So only the owner deletes records: one, or all.

The cost: text of a page that the owner deleted for good reason stays for at most 14 days, or 30 in a recording without an end. The warning says so.

### D9. What the page shows

Conversations at the left, newest first. In the middle the calls in order, failed ones marked. At the right one call: the request, the reply, and in the second step two lists, "did not match" and "matched, no room", then the other reasons. A gap stands where it happened. The page holds no data in its files and loads the records only after the check in D4.

## The warning

> **Record full requests and replies?**
> Evermatter will keep every question that your apps send it and every answer it gives, word for word. That includes anything private in them.
> - **Where:** in Evermatter's private folder on this computer. Not in Evermatter's backups, logs or exports. If you back up the whole disk, that copy will contain it.
> - **How long:** [7 days: It stops after 7 days. Everything is deleted 7 days after that.] [No end: It runs until you stop it. Each call is deleted after 30 days.]
> - **Who can read it:** you, on this page. Programs that run on this computer under your account can also read it, and could switch it on or off.
> - **Passwords:** card numbers and long keys are hidden. An ordinary password is not recognised and stays readable.
> - **Delete:** you can delete one call or everything here, at any time. Deleting a page from your vault does not delete it from the recording.
>
> [Cancel] [Yes, I'm sure]

## What a cell needs first

A later change brings this to a Cloud cell. It has to solve:

1. **The front.** A cell starts Python directly, without the service manager and the front.
2. **A way in for the owner's browser.** The Cloud's address passes no owner page and no command address to a cell, and a cell has no owner key. What the page shows would also pass the Cloud's web front.
3. **Storage.** A volume snapshot takes the whole volume, whatever the backup's list says. A second volume meets the limit on volumes and needs rules for moving and restoring a cell. A temporary volume with a size limit is in no snapshot and no backup, but is lost when the cell restarts.
4. **The owner's own cell first**, with a recording without an end, set for that cell alone.
5. **A warning of its own:** the people who run the service could read the recording if they deliberately broke in, as with the notes.

## Risks / Trade-offs

- **The recording is the most private file of the vault.** → It is off, ends by itself, is visible while it runs, and lies in no backup that Evermatter makes.
- **An ordinary password stays readable.** → The warning says it, and deletion is one action.
- **A process on the owner's machine switches it on.** Possible, since it runs as the owner. → The page and the status show that it is on.
- **The page looks complete while reasons are missing.** → "Reasons not recorded" stands in the place of the lists.
- **The collector slows recall.** → It exists only while the recording is on, and tasks 2.3 and 4.5 compare both.

## Migration

Nothing is stored before the first confirmation. Removing the feature means deleting one file. An older version ignores the file and does not delete it, so the release note tells an owner who goes back to delete the recording first.
