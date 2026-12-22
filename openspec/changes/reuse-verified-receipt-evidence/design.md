## Context

Receipts prove governed deletions, recoveries and disclosures. D7a of `make-vault-store-canonical` has the vector drain verify each producer chain for every sweep, and the request path verified the whole chain for each append that looks an id up.

## Goals / Non-Goals

**Goals:** verify unchanged evidence once per process, and weaken no check.

**Non-Goals:** no stored index, no format change. Audit, reconciliation, export and migration keep the full read.

## Decisions

**Reuse is bound to the bytes.** The key is the instance, the file name, the chain end before the file and the SHA-256 of the file's bytes. Delete, recovery, transition and terminal lookups and the drain read and hash the bytes on every use. Envelope checks and record hashing are skipped, and only the lines that may carry a wanted value are parsed.

**The marker reader keeps its attribute rule.** Ordinary reads run it while a delete or recovery is pending, so it must not cost more than before, and hashing every closed file grows with the history. On POSIX it skips a closed file whose device, inode, mode, size, modification time and change time are those under which the bytes verified. The attributes are noted only after they held across that read, and a retry under the lock notes none. An edit that restores the modification time still moves the change time. Windows reports the creation time there, so nothing is skipped by attributes. The shortcut is an argument of the one walk that only this reader passes, so no other reader takes it.

**A kept file holds no record.** It holds the digest, the chain end, a packed index from a hash of each event id, causation id and prepared digest to the start of the line that carries it, and one digest of the binding fields of each critical intent. A lookup parses the lines that the index names from the bytes that just matched the digest, then compares what they hold, so it finds every record type and a hash that two values share costs one more line. The marker reader takes only the binding digests and compares each marker's expected intent with them. Every reader gets records parsed for that read, which nothing else holds.

**Users.** Lookups of critical, deletion and recovery events, the terminal lookup, the lifecycle intents, the records that the delete and recovery paths read by event id or manifest digest and the drain's proof use the kept files. Every other event type parses the whole chain. An earlier intent of the same operation costs one more walk, for what ended it.

**Memory bounds the cache.** The process keeps at most 64 MiB for verified files. A record costs a few tens of bytes there, a small fraction of its line, so the bound holds far more history than the earlier marker cache, which kept 256 files. A walk never evicts a file of a history that is being walked, so a history past the bound keeps what fits, and the rest is read, parsed and verified on each use. The marker read then parses at most every file, which is what it did before once a history held more closed files than that cache.

**A serving process walks the history once after it starts.** Without this, the first delete or recovery after each start pays the full verification on the thread that applies writes. The pass starts with the other background workers of a process that serves HTTP, so a standby starts it at promotion, and a CLI, library or stdio process starts none. It uses the walk of the lookups and so keeps what they reuse. It waits for requests in flight, ends when the service stops, and records a file only after its bytes verified. A delete that comes first uses the files already kept and reads the rest itself.

**Each lookup reads and hashes the whole history.** The lookups with which a delete or recovery starts, before it appends anything, run outside the writer lock. A lookup inside an append or a terminal already holds the lock, so its whole walk runs under it, the first pass as well as a retry. A governed delete and a governed recovery each walk the history five times, four of them under the writer lock, and another receipt append waits for each of those walks. One proof for a whole operation would remove the repeats, but the drain's proof compares file attributes between its steps, which is weaker than hashing, and the operation spans several separate calls. This change keeps the hashing and the cost.

**The background pass holds the lock briefly.** The pass takes the writer lock once per instance, for the last part only. Under it, it reads and verifies at most one part of the bounded size (sixteen maximum-size records in bytes), checks the attributes of each file and lists the directory again, and it never waits for a request there. That is the longest hold. A larger last part is a legacy file and is read without the lock. A walker whose first pass fails tries once more with every step under the lock; the background pass does not, because that retry can parse closed files there. A damaged chain, a changed file or a rotation that it meets ends it with one log line, and the next lookup reads and refuses as it would without the pass.

**D7a.** The drain still verifies each chain for every sweep. For bytes that the process already verified, that verification is the digest comparison. The part stamps, the flush of the active instance, the check under the hold and the handling of the last part stay as D7a states them.

## Risks / Trade-offs

- A delete or recovery before the pass ends, and the first one in a process that does not serve, verifies the files that no walk has reached yet.
- The pass uses processor time after each start. It gives way to requests in flight, but each wait is capped, so it also runs beside a long request.
- The marker reader can miss an edit that keeps every attribute, as it could before. A delete, a recovery and the drain hash the bytes and refuse it.
- A delete or recovery holds the writer lock for longer as the history grows.
- What is kept uses memory until the process ends or another history needs the room.

## Migration Plan

Ordinary release. Nothing is stored, so a rollback needs no step.
