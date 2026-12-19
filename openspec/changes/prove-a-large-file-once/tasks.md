## 1. The function

- [ ] 1.1 Make `companions.prove_original` the one source of a digest, as D1 to D3 and D9 say. Put the memory behind `media_store.cached_sha256`, and add the background proof with its two places, its order and its end.
- [ ] 1.2 Move every reader in the table of the design to it, also for shared objects. Let `_decide_path` take the size of an evicted original from its record. Remove the private copy of a frame's video, and update the test that counts that copy.
- [ ] 1.3 Carry the deadline with the proof scope, into the empty contexts of `stage` too. Open a scope in each download route. Move the gate of `/download` with a bearer credential off the event loop.
- [ ] 1.4 Make the refusal "not ready" withhold in each reader. Let `invoke_command` and the routes turn it into the answer of D7. Put the wait for a large original before the download slot.

## 2. Proof

Run these through `invoke_command` or the real route, under a rule that only a tag decides. Build the files in the test. Make "large" small with a lower limit, and hold the background read with an event instead of a sleep. Watch every way to open the file, `Path.read_bytes` included.

- [ ] 2.1 Call `read_media`, `download_files`, the grant download, the bearer download and the excerpt fetch. Get a search notice for a withheld original and query a dataset. Do each with and without an authorization session. Cover a plain file, a shared object, an evicted and a protected original, a frame, and a member of an archive. Assert that no check reads a whole file at once, and that the server reads each version once. Failures it catches: a reader that nobody named loads a recording into memory, or calls an evicted file missing.
- [ ] 2.2 Let a proof outlast the request, in each call of 2.1 that names a large file. Assert `ORIGINAL_CHECKING` before the deadline, then success from the same proof. Failure it catches: a long recording looks missing, or each try starts again.
- [ ] 2.3 While a proof runs, compare the answer for a withheld file with the answer for an unknown path. Do the same for a release that rests only on a session grant or a raw grant, and repeat it after the proof. Failure it catches: the new answer reveals a withheld file, or a grant on the bytes releases an unproven file.
- [ ] 2.4 Change bytes at the same size, before and after a proof. Replace a file once, and then at every read. Failures it catches: changed content leaves under an old digest, and a sync tool makes a file unreadable.
- [ ] 2.5 Let the disk stop during one proof, with a second large file waiting and a small picture read beside them. Failure it catches: one bad disk blocks every read.
- [ ] 2.6 Search for a page inside a large archive before the archive is proven. Assert that `budget.truncated` names `original_check` without a path, and that the next search returns the page. Failure it catches: results vanish without a word, or stay withheld after the proof.
- [ ] 2.7 Save a file and run a command in a new process while its original is not proven. Failure it catches: a write refuses halfway, or the command line waits for a proof that cannot finish.

## 3. Ship

- [ ] 3.1 Add `ORIGINAL_CHECKING` to the shipped media skill, beside `MEDIA_RESTORING`, and regenerate its copies. Add the user note: "Large recordings and videos no longer look missing while Evermatter checks them."
- [ ] 3.2 Ask a real model, within an agreed budget, to quote a large recording before its proof is ready. Failure it catches: the agent tells the person that the file is gone instead of repeating the call.
- [ ] 3.3 Release. On a personal server, read a long recording twice after a restart. Compare the server's memory and the time of both calls with the release before.
- [ ] 3.4 If `derive-sensitivity-lineage` is archived first, refresh the block of `Query-time scope membership`. Then archive this change with `openspec archive`, with the strict gate before and after.
