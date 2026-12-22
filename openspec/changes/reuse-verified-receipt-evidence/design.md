## Context

Receipts prove governed deletions, recoveries and disclosures. D7a of `make-vault-store-canonical` has the vector drain verify each producer chain for every sweep, and the request path verified the whole chain for each append that looks an id up.

## Goals / Non-Goals

**Goals:** verify unchanged evidence once per process, and weaken no check.

**Non-Goals:** no stored index, no format change. Audit, reconciliation, export and migration keep the full read.

## Decisions

**Reuse is bound to the bytes.** The key is the instance, the file name, the chain end before the file and the SHA-256 of the file's bytes. Delete, recovery, transition and terminal lookups and the drain read and hash the bytes on every use. Only JSON parsing, envelope checks and record hashing are skipped.

**The marker reader keeps its attribute rule.** Ordinary reads run it while a delete or recovery is pending, so it must not cost more than before, and hashing every closed file grows with the history. On POSIX it skips a closed file whose device, inode, mode, size, modification time and change time are those under which the bytes verified. The attributes are noted only after they held across that read, and a retry under the lock notes none. An edit that restores the modification time still moves the change time. Windows reports the creation time there, so nothing is skipped by attributes. The shortcut is an argument of the one walk that only this reader passes, so no other reader takes it.

**A kept file hides no record.** It holds the chain end, every record except disclosures and credential blocks, and the ids of those that it leaves out. A lookup for one of those ids parses the file again. A reader gets copies.

**Users.** Lookups of critical, deletion and recovery events, the terminal lookup, the lifecycle intents, the records that the recovery path reads and the drain's proof use the kept files. Every other event type parses the whole chain.

**Memory bounds the cache.** A walk never evicts a file of the history that it walks, so a history larger than the bound is reused in part and not evicted file by file just before each use.

**A serving process walks the history once after it starts.** Without this, the first delete or recovery after each start pays the full verification on the thread that applies writes. The pass starts with the other background workers of a process that serves HTTP, so a standby starts it at promotion, and a CLI, library or stdio process starts none. It uses the walk of the lookups and so keeps what they reuse. It waits for requests in flight, ends when the service stops, and records a file only after its bytes verified. A delete that comes first uses the files already kept and reads the rest itself.

The pass takes the writer lock once per instance, for the last part only. Under it, it reads and verifies at most one part of the bounded size (sixteen maximum-size records in bytes), checks the attributes of each file and lists the directory again, and it never waits for a request there. That is the longest hold. A larger last part is a legacy file and is read without the lock. The walk of a lookup retries a failed pass with every step under the lock; this pass does not, because that retry can parse closed files there. A damaged chain, a changed file or a rotation that it meets ends it with one log line, and the next lookup reads and refuses as it would without the pass.

**D7a.** The drain still verifies each chain for every sweep. For bytes that the process already verified, that verification is the digest comparison. The part stamps, the flush of the active instance, the check under the hold and the handling of the last part stay as D7a states them.

## Risks / Trade-offs

- A delete or recovery before the pass ends, and the first one in a process that does not serve, verifies the files that no walk has reached yet.
- The pass uses processor time after each start, between requests.
- The marker reader can miss an edit that keeps every attribute, as it could before. A delete, a recovery and the drain hash the bytes and refuse it.
- Each delete or recovery still reads and hashes the whole history at each lookup.
- The kept records use memory until the process ends or another history needs the room.

## Migration Plan

Ordinary release. Nothing is stored, so a rollback needs no step.
