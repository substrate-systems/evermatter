## Why

Some access decisions need the SHA-256 of a saved original. Examples are a rule by tag or type, a protected original, a frame of a video, a member of an archive and an authorization session. Today each check computes it alone.

- **One read loads a long recording into memory several times.** The decision, the reply filter and the receipt each read the whole file.
- **A large file looks like a missing file.** A download that cannot read the whole file within 50 seconds answers as if the file did not exist. Each later try starts from the beginning.
- **An evicted file looks missing** under any rule, although the server can restore it.
- **`read_media` has no limit for this work.** The client can give up before the server answers.

## What Changes

- One function gives every access check the digest of an original. It reads each file version once, in chunks, and remembers the result until the file changes or the server restarts.
- A large original is read in the background. The read that asked waits within its own time. Then it says that the file is still being checked, and names the call to repeat.
- A withheld file never shows that state. It answers as a missing file does.
- An evicted original is decided from its stored record. Nothing is restored for the decision.
- The governance kernel says what identifies an original: a proof, not only an immutable snapshot.

No stored data, public tool or argument changes.

## Capabilities

### New Capabilities

- `original-proof`: how the server proves the bytes of an original, how long a read waits, and what it answers meanwhile.

### Modified Capabilities

- `governance-kernel`: an original is identified by a proof or, when evicted, by its stored record. An unproven original stays withheld.

## Impact

- `governance/companions.py`, `governance/raw_protection.py`, `governance/egress.py`, `governance/tokens.py`, `governance/tool.py` and `governance/connector_boundary.py` take their digests from the function.
- `document_containers.py`, `artifact_recovery.py`, `media_store.py`, `writer_lease.py`, `server.py` and `server_transfer.py` use the proof, the wait and the new answer.
- The shipped media skill names the new answer.
