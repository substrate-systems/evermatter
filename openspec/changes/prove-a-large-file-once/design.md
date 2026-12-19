## Context

An access check compares the digest of an original with the digest in its companion page. `companions.prove_original` already computes a digest in chunks, and keeps it for one request. Only the check of an archive member uses it. The other readers load the whole file:

| Reader | When it needs the digest |
|---|---|
| `companions.py:146`, `155`, `478` | A rule that the path cannot decide; a frame also needs its video |
| `raw_protection.py:291` | A protected original, for a caller with a raw grant |
| `egress.py:3129` | A caller with an authorization session |
| `egress.py:9346` | The same, for a dataset query |
| `egress.py:2136`, `tokens.py:149`, `429` | A search notice that offers an escalation, and the use of its token |
| `egress.py:709` | The receipt of a decision |
| `tool.py:2147`, `6546` | Approval of a withheld file, and the return of such grants with an archived policy |
| `connector_boundary.py:982` | A write of a companion page, for the connector boundary |

`artifact_recovery.stage` holds an original for a download. It reads the whole file in chunks within 50 seconds, once for each request and each resumed part, and holds one of two slots meanwhile.

Two probes on an invented vault found these readers. The first watched only the shared read functions, and missed `egress.py:709` and `tokens.py:149`, which open the file directly.

## Goals / Non-Goals

**Goals.** The server reads each file version once for all checks. No check holds a whole original in memory. A read ends in time and says what it waits for.

**Non-goals.** A faster disk read, a proof that survives a restart, a change to what a rule releases, and a progress display.

## Decisions

### D1. One function, three sources

`companions.prove_original` becomes the one source for every reader in the table. It returns the digest, the size and the file version, from the first of these:

1. The file that the request holds, or the proof that it already has.
2. The proof that the server remembers for this exact file version.
3. A new read in chunks.

It also covers a shared object of the original pool. A frame's video is proven the same way, so its private copy on disk goes away.

**Receipts.** The receipt of a release names the digest. So a governed release waits for the proof also when the path alone decides it. Today that receipt reads the whole file at this point. A refusal starts no background proof for its receipt. It leaves out the digest of a large file that is not proven, as it does today for a file that it cannot read. Without a rule there is no receipt, and `read_media` waits for nothing.

### D2. The memory is in the process

One entry holds the path, the file version and the digest. The version is the one that `media_store.cached_sha256` compares today: the file's identity, size, modification time and change time. The memory sits behind that function, after its own records. So a download and a preview use it too.

The memory holds 4,096 entries, and past that drops the oldest. It is empty after a restart. Only digests are kept, never a decision.

Rejected: a table on disk. It would save one read after a restart, and would add stored state that must be trusted.

Rejected: to trust the recorded digest while size and time match. It cannot show a change that happened before the server first read the file.

### D3. Small files in the call, long ones in the background

An original of at most 64 MiB is read in the call, as today, now under the call's deadline. For a larger one, a read with a deadline uses a background proof:

- The proof belongs to the server, not to the call. It continues when the call ends.
- Every later read of the same version joins it.
- At most two run at once. The next starts in the order of the asks.
- A download of a large original waits for its proof before it takes a slot. A proof takes no slot itself.

The queue holds each file version once, so it cannot grow past the number of large originals.

Rejected: to share one reader among files in turns. Small files do not need it, and each long proof would take longer.

### D4. Who waits, and how long

| Caller | Wait |
|---|---|
| A read-only call with a request budget | Until 20 seconds before its deadline |
| Each download route, with the excerpt link | The same, from its limit of 50 seconds |
| A write, the REST API, the command line, a background job | None. It reads the file in the call, with today's limits |

The 20 seconds leave time to decode and to send. All waits of one request share one deadline.

A write keeps today's read, because a refusal in the middle of a write is a new state with its own risks. A process of the command line ends with its call, so its background proof could never finish.

The release check in `stage` runs in an empty context. So the deadline travels with the proof scope, not with the request budget. The gate of `/download` with a bearer credential runs on the event loop today and moves to a worker thread.

### D5. A proof always ends

A background proof records when it last got data. After one minute without data it fails for everyone who waits, and its place is free. The hanging read cannot be stopped, so a further ask for that file fails at once until the read returns. After that, the next ask starts a new proof. A failed proof answers as a missing file.

### D6. "Not ready" withholds

When the wait ends without a proof, the function raises a refusal of the type that each reader already handles. So membership is `UNRESOLVED`, and no grant on the bytes applies. No token is made, and nothing is released. `document_containers._require_identity` must not answer this refusal with its own read of the shared object.

No such outcome is kept after the request. `_PATH_MEMO` and `published_admission` keep only completed decisions today, and a test holds that.

### D7. "Still being checked" is one answer at one place

The function notes in the request's scope which files were not ready. The readers stay silent. `invoke_command` and the download routes look at that note once, at the end:

- **The read failed as for a missing file.** The answer becomes `ORIGINAL_CHECKING`. Any other error stays as it is.
- **A search succeeded without an item.** `budget.truncated` names `original_check`.

An agent gets: `This file is still being checked. A large file takes longer. Repeat <call>; it waits for the check.` A download link answers 503 with `Retry-After` and the reason `the file is still being checked; open this link again in a minute`.

Both appear only when the caller would get the file if its record is right. This check follows `permits_restore_notice`: a fresh scope, the recorded identity, no grant on the bytes, and the recorded size must match the file. Its result can produce only this answer, never content.

So a person whose release rests on a session grant or a raw grant still sees today's refusal until the proof is ready. The smaller choice is to accept this, because the notice would otherwise rest on a grant that the server has not checked.

Rejected: a check in each tool, which misses the next reader.

### D8. Evicted originals

`_read_artifact` already classifies an evicted original from its stored record, which needs no bytes. `egress._decide_path` refuses it earlier, because the file has no metadata on disk. It now takes the size from the record.

A grant on the bytes compares the recorded digest. That is safe here only: `_hydrate` verifies the restored bytes against the record before it installs them. `read_media` then answers `MEDIA_RESTORING`, and a download restores the file, as without a rule. `permits_restore_notice` does not change.

### D9. A replaced file is read again

The readers retry when a sync tool replaces a file during the read (`FLOOR_READ_RETRIES`, two more times). `prove_original` does not retry today. It now reads the new version from the start, with the same limit. This covers a replaced name and bytes that changed in place, because `prove_held_binary` reports the second as `IO_REFUSED`.

## What each current requirement means after this change

| Requirement | Result |
|---|---|
| `governance-kernel`, Query-time scope membership | Changed: a proof identifies the artifact. The companion still needs an immutable snapshot. Changed bytes stay `UNRESOLVED` |
| `release-gate`, an escalation token carries content fingerprints | Holds: the fingerprint comes from the proof, or there is no token |
| `release-gate`, `/download` gives one refusal for withheld, folder and missing | Holds: D7 shows the new answer only for a file that the record releases |
| `disclosure-evidence`, receipts carry applicable hashes and sizes | Holds: a release carries both. D1 names the refusal that carries none |
| `audio-moments`, minting an excerpt link does not re-hash the original | Holds: the access check asks for a proof, and the minting uses the record |
| `audio-moments`, the fetch verifies the held original before it decodes | Holds: the proof is of the version that the fetch holds |
| `audio-moments`, the fetch takes the slot without waiting | Holds: it waits for the proof before it asks for the slot |
| `audio-moments` and `video-frames`, `MEDIA_RESTORING` in 2 seconds | Holds: a decision on an evicted original reads no bytes |
| `connector-request-budget` and `call-ledger`, `truncated` names stages | Holds: `original_check` is a stage name, never a path |

## Risks / Trade-offs

- [A file changes and keeps its identity, size and both times] → The server does not see it until a restart. `cached_sha256` accepts the same risk today for originals with a stored copy.
- [The time of a refusal can show that a withheld file exists] → As today, when the check reads the file before it refuses. The wait is now bounded.
- [Two very large files keep both places for minutes] → Other large files answer "still being checked". Small files do not wait.
- [A refused large file has a receipt without its digest] → The receipt still names the item, the rule and the outcome.
- [A search notice for a large withheld original waits for its proof] → Today the search reads the whole file there, with no limit. Without a proof in time, the notice makes no offer to escalate. A later search has it.
- [A list other than a search leaves out an item] → It says nothing, because it has no `budget` block. The item appears after the proof.

Old debt, not changed here: `/download` with a bearer credential reads the file that it sends into memory (`server_transfer.py:3406`). Two slow downloads block a third. The frame worker of Evermatter Cloud reads a video again for each call, in its own process. A file that the command line cannot read in 50 seconds still answers as unavailable.

## Migration Plan

Nothing stored changes. A rollback brings back the old reads.
