# Design

## Context

- The front of the Rust core takes every connection of the service and passes each request to the worker or answers it. Its hook `front/record.rs` is called once for a finished call, after the last part of the reply was handed to the connection. Today it keeps nothing.
- The hook gets the raw request. It gets the reply only when the comparison of both programs made a copy of it.
- The front asks the worker who the caller is with an internal header. The worker's answer to it is not built yet.
- `served_context.py` keeps references of served pages for 30 days. Other code reads them. The call ledger keeps one row per call without its words.
- In a cell, a backup takes `/data/vault` and `/data/host` less a list of names, and a volume snapshot takes the whole volume, whatever the list says.
- On an owner's machine, the backup stages only state families that are registered as not rebuildable.
- ChatGPT names the conversation in the call's `_meta`. Coding agents send a session id. Other apps may send neither.

## Goals / Non-Goals

**Goals**
- The owner finds within one minute what a call asked, what it got, and what recall left out and why.
- No caller notices the recording, in time or in answers.
- No new place outside the vault's own state can show a word of it.

**Non-Goals**
- Judging a reply, or saying what the agent thought of it.
- A record of calls that do not pass the front.
- Reasons for a recall that Python answers.

## Decisions

### D1. One file of its own, written by one thread

The recording is one SQLite file, `.call-recording.sqlite`, in the vault's state folder, with mode 0600. A single thread of the front writes it. Tables: `state` (on since, ends at, kind), `calls` (times, tool, client family, conversation, sign-in, status, sizes, program, mask and cut marks), `bodies` (request, reply), `candidates` (recall only), `names` (each page reference or path that a record names, indexed) and `gaps` (time, cause, count).

`secure_delete` is on, `auto_vacuum` is incremental, and each deletion ends with a truncating checkpoint, so the words leave the main file and the write-ahead log.

*Rejected: lines appended to the process log.* A log is rotated, shared with support and read by more people than the owner. *Rejected: new columns in `served_context`.* Its rows live 30 days for everybody and other code depends on them; a switch and a deletion would reach into that.

### D2. The hook hands over, and never waits

While the recording is off, the hook reads one atomic flag and returns. While it is on:

1. The front asks the module before a reply starts whether it wants a copy (`trace::wants`). The parts of the body are shared, not copied, up to 2 MiB.
2. After the reply, the hook puts the request, the reply and the times into a queue with room for 1,000 calls and 64 MiB. `try_send` never blocks. A full queue drops the call and adds to a counter.
3. The writing thread masks, finds the named pages, and writes up to 50 calls in one transaction.

A panic in the writing thread is caught at its top. The thread logs the place in the code, not the message, adds a gap and starts again, at most once a minute. The types that hold bodies have no `Debug` or `Display`, so no error message can print them.

*Rejected: writing from the task that serves the call.* A slow disk would hold connections.

### D3. Who called decides what is kept

The worker answers the front's existing question about the caller with the principal that it verified. The recording uses the same answer.

| Caller | Kept |
|---|---|
| The vault's owner | Everything in the specification |
| Another person | Time, tool, status, size |
| Not established | Time, tool, status, size |

So the worker's half of this question is a precondition. Without it the recording would hold no words at all, which is the safe failure, and the page says "caller not established" instead of showing an empty record.

The choice of "another person" needs no list: the worker compares the principal with the vault's owner, as it does for protected pages.

### D4. The switch and the page are addresses of the front, not tools

The front serves `/studio/recording` and a few addresses below `/api/recording/`. They are in no tool list, in no command registry and in no generated description for clients. So a client that only speaks the connector cannot name them.

Each request there is checked by the same worker that checks the owner page today. Two kinds of token are refused although they open other addresses: one that was issued to a connected client, and one that was derived from the owner's key for a purpose, such as an upload. The check also needs a same-site request, so that another web page cannot press the button.

Switching on takes two requests. The first returns the warning and a random number, valid once and for five minutes. The second returns that number with the chosen length. Nothing is stored about a warning that was not confirmed.

On the owner's machine, the command `evermatter recording` lists and shows calls. It reads the file as the user who runs it. It has no option that switches the recording on.

### D5. Time and length

`state` holds the start, the end and the kind. Every write and every read first compares the clock with both. The module also keeps the latest time that it has seen; a clock that moves back counts as that time. Deletion runs at each start before the addresses open, and then each hour.

A recording without an end is a kind of its own. On an owner's machine it is offered. In a cell it needs `EVERMATTER_RECORDING_WITHOUT_END=on` in the cell's configuration, which the operator sets for one cell and which is off.

### D6. Reasons come from the code that decides

Recall gets a collector that is `None` while the recording is off. Each place that leaves a candidate out already has the candidate in hand; it adds one line with the reference, the place in the reply, the stage and the reason. The reasons are one Rust enum. The compiler then finds each place that would need a new one, and the page translates each to one sentence.

| Stage where it stopped | Reasons |
|---|---|
| found | too few shared words; meaning too far; not read in time |
| matched | replaced by a later version; not in force on this day; already shown in this conversation |
| ranked | no room in the reply; the page had its share; enough of this kind |
| fitted | not allowed for this caller; withdrawn while the reply was made |
| released | none: it is in the reply |

The match and the room are separate because they are repaired in different places. A line that the match dropped needs a better match. A line that had no room needs a better order or more room. One reason for both would hide which.

These values describe branches of the code, not things that an owner names. So they are an enum and no vocabulary registry.

The collector keeps 2,000 candidates, those nearest to the reply first, and counts the others.

*Rejected: running the recall again when the owner opens the page.* The vault has changed by then, and the result would look like what the agent got without being it.

### D7. Masking is stricter than saving

The core knows the forms of credentials that Python takes out of a saved text. For a form whose place it can find, it masks that place. For one that it only suspects, saving hands the text to Python; the recording has nobody to hand it to, so it masks the whole JSON value. The structure of the request stays readable.

Kept headers: the client's name and version, the protocol version, the session id, the content type and length. All others are left out by not being in this list.

Addresses for sign-in, tokens and uploads are not recorded at all, except an upload's name, size and type.

### D8. Deletion follows the page

The writer stores every reference and path that a request or reply names. The store already tells its readers which paths a commit removed. For each removed path, the writing thread blanks the bodies and the candidates of the records that name it, and keeps their times. At a start, before the addresses open, it compares the names with the store once and blanks what is gone.

A quoted sentence without a reference is not found this way. The warning says so, and the time limit ends it.

### D9. In a cell: storage of its own first

Leaving the file out of the backup by name is not enough, since a snapshot takes the whole volume. So a cell gets a second, small volume for the recording, without a snapshot class and outside the backup's paths. cellctl adds it only for a cell whose owner wants the recording. The name is also on the lists of excluded names, in case a file ever lies in the old place.

For a cell under its owner's lock, that volume must be inside the same lock. Until it is, the switch is not offered there.

The operator's everyday identity cannot read a cell's content. Full administrator access to a serving cell reaches the recording, as it reaches the notes. The warning says both in plain words.

### D10. What the page shows

Conversations at the left, newest first, with the client and the number of calls. In the middle the calls in order. At the right one call: the request, the reply, and for a recall two lists, "did not match" and "matched, no room", then the other reasons. Each served page that a later call of the same conversation named carries a mark. A gap stands where it happened.

The page holds no data in its files and loads the records only after the check in D4.

## Warning text

> **Record full requests and replies?**
> Evermatter will keep every question that your apps send it and every answer it gives, word for word. That includes anything private in them.
> - **Where:** only in your own vault's storage. Not in backups, logs or exports.
> - **How long:** it stops after 7 days. Everything is deleted 7 days after that.
> - **Who can read it:** you, on this page. [Own machine: also programs that run as you.] [Cloud: our everyday access can't reach it. Someone with full administrator access could, as with your notes. We don't without your yes, but nothing technical prevents it.]
> - **Passwords:** known forms are hidden. One can slip through.
> - **Delete:** the button on this page removes everything at once. Deleting a page also removes the recorded texts that name it. A single deleted sentence can stay until the time is up.
>
> [Cancel] [Yes, I'm sure]

## Risks / Trade-offs

- **The recording is the most private file of the vault.** It is off, ends by itself, and lies in no backup. → D1, D5, D9.
- **Masks miss a form.** → The warning says it, and deletion is one action.
- **An agent on the owner's machine switches it on.** Possible, since it runs as the owner. → The page shows that it is on; the command has no such option.
- **The owner page looks complete while reasons are missing.** → "Reasons not recorded" stands in the place of the lists.
- **The collector slows recall.** → It exists only while the recording is on, and the check in task 5.3 compares both.

## Migration

Nothing is stored before the first confirmation, so there is nothing to migrate. Removing the feature means deleting one file. An older version ignores the file; it also does not delete it, so a downgrade note tells the owner to delete the recording first.

## Open Questions

- The price of a second volume and of more memory for a cell that is to show reasons. It is settled with the owner of the Cloud's budget before task group 6.
