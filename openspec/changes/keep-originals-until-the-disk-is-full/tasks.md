## 1. Floor

- [x] 1.1 Add failing tests: 3 MB and 10 MB originals between the floors, hydration between the floors, a retired `small_save_bytes`, an unknown-length stream, one commit with a large original, and a move.
- [x] 1.2 Size the hard floor from the volume and apply it to every original; mark hydration through `original_pool.prepare`.
- [x] 1.3 Refuse with the facts, wake the eviction worker and add `Retry-After` when waiting can help.

## 2. Media total

- [x] 2.1 Add failing tests: a companion page without a stored copy reference leaves the total counted.
- [x] 2.2 Record whether a page names a stored original and count only those rows; keep the strict eviction check.
- [x] 2.3 Add the `evermatter doctor` finding that names the blocking companion pages.

## 3. Tickets

- [x] 3.1 Add failing tests: no ticket at issue without room or hold quota, a refused send then success on the same ticket, five sends, a cancelled resumable ticket stays spent.
- [x] 3.2 Admit a ticket at issue and before its claim; restore a one-shot ticket after a refusal that kept nothing.
- [x] 3.3 Restore a resumable ticket after a typed refusal before any session record; update the ticket reply text.
- [x] 3.4 Accept `description` on every lane and say where a ticket that stores none sends it.

- [x] 3.5 Add failing tests: four files in one call, a batch refused whole by the floor and by the quota, a ticket sent alone, `attach` with several files and with a refusal.
- [x] 3.6 Add `uploads` to `upload_files`, admit the files together, issue every ticket or none, and let `evermatter attach` take one file per ticket and print the reason.

## 4. Disk report and warning

- [x] 4.1 Add one function for free space and bytes by category; print it in `evermatter doctor` and carry it in `media.status`.
- [x] 4.2 Add the owner-only warning to `read_instructions` and `recall_context`.

## 5. Delivery

- [x] 5.1 Add the user note and run the scoped suites.
- [x] 5.2 Run the strict OpenSpec gate, the privacy validator and ruff.
