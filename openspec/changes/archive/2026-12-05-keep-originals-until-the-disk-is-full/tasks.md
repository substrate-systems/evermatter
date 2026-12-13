## 1. Floor

- [x] 1.1 Add failing tests: 3 MB and 10 MB originals between the floors, a small and a large hydration between the floors, a `small_save_bytes` setting, an unknown-length stream, one commit with a large original, and a move.
- [x] 1.2 Size the hard floor from the volume and apply it to every original; mark hydration through `original_pool.prepare`, and keep the hard floor for a hydration at most `small_save_bytes`.
- [x] 1.3 Refuse with the facts, wake the eviction worker and add `Retry-After` when the evictable copies cover the shortfall.
- [x] 1.4 Add failing tests: a pre-body check evicts an idle cached copy and admits the upload; an eviction that cannot cover the shortfall leaves the refusal standing and names the bytes evicted.
- [x] 1.5 Evict idle cached copies for the shortfall before a pre-body check refuses, outside the allocation lock and within about two seconds; build the refusal from recorded figures only.

## 2. Media total

- [x] 2.1 Add failing tests: a companion page that never named a stored copy leaves the total counted; a bound page edited to lose its binding keeps the total unknown.
- [x] 2.2 Record whether a page names a stored original and count only those rows; keep the total unknown for a page that lost a binding; keep the strict eviction check.
- [x] 2.3 Add the `evermatter doctor` finding that names the blocking companion pages.

## 3. Tickets

- [x] 3.1 Add failing tests: no ticket at issue without room or hold quota, a refused send then success on the same ticket, five sends, a cancelled resumable ticket stays spent.
- [x] 3.2 Admit a ticket at issue and before its claim; restore a one-shot ticket after a refusal that kept nothing.
- [x] 3.3 Restore a resumable ticket after a typed refusal before any session record; update the ticket reply text.
- [x] 3.4 Accept `description` on every lane and say where a ticket that stores none sends it.

- [x] 3.5 Add failing tests: four files in one call, a batch refused whole by the floor, by the quota and by the allowance total, a batch that saves on arrival past the hold quota, a ticket sent alone, `attach` with several files and with a refusal.
- [x] 3.6 Add `uploads` to `upload_files`, admit the files together, issue every ticket or none, and let `evermatter attach` take one file per ticket and print the reason.
- [x] 3.7 Admit a batch on its totals: the floor for every file, the allowance for the files it charges, the hold quota for files that stay held together; name the cap in the refusal.
- [x] 3.8 Carry a hold's refusal for room, with its figures and `Retry-After`, to the HTTP answer.

## 4. Disk report and warning

- [x] 4.1 Add one function for free space and bytes by category with cached copies as a part of the originals, as-of times, and a volume check for the state directory; print it in `evermatter doctor` and carry it in `media.status`.
- [x] 4.2 Add the owner-only warning to `read_instructions` and `recall_context`, measured from the volume-sized floor when the vault has no upload floor, and add the line for evicted originals below the upload floor.

## 5. Delivery

- [x] 5.1 Add the user note and run the scoped suites.
- [x] 5.2 Run the strict OpenSpec gate, the privacy validator and ruff.

## 6. Review round: eviction, floor, report

- [x] 6.1 Add failing tests: a personal install refuses at once and evicts nothing in a request; an unmounted store or an unauthorised policy counts 0 evictable bytes and offers no wait; the refusal reads a bounded window and reports "at least".
- [x] 6.2 Evict inside a request only on a store that checks by HEAD, under the worker's own gate; build the evictable figure from an index-bounded window of cached copies.
- [x] 6.3 Add failing tests: a personal vault with no upload floor or no policy meets the volume-sized hard floor; `small_save_floor_bytes: 0` switches it off.
- [x] 6.4 Apply the hard floor to every personal install; a hydration meets the hard floor where no upload floor is set.
- [x] 6.5 Measure the backups from the configured local repository on the vault's volume, else null with a reason; read the oldest open save by two index seeks for the owner's warning.
- [x] 6.6 Carry `Retry-After` on an owner's resumable create; keep a lost binding through the forced rebuild.

## 7. Review round 5

- [x] 7.1 Add a failing test: an install below its eviction target, refused for room that its idle copies cover, frees that shortfall on the woken pass. Carry the shortfall in the wake, coalesced to the largest and expiring, and honour it on a personal and a served pass.
- [x] 7.2 Add failing tests: a personal install with no media store switches its hard floor off by `small_save_floor_bytes` alone, and its refusal names only what that vault can do. Read the floor from a policy entry that needs no store, and keep any other store-less entry an error.
- [x] 7.3 Add failing tests: a store held by an earlier read is reported busy with a wait and `Retry-After`, not as unmounted; a window with no evictable copy and more beyond it reports that the others were not checked, with waiting unknown.
- [x] 7.4 Report a pending probe read as busy; report an empty window with copies beyond it as unchecked, with `waiting_can_help` null.

## 8. Review round 6

- [x] 8.1 Add failing tests: a refusal for room that no eviction can cover wakes nothing, and a pass drops a shortfall that the copies no longer cover. Wake only for covered room, and honour a shortfall on a personal pass only where the served pass's coverage check passes.
- [x] 8.2 Add a failing test: a shortfall that needs more than one page is freed without a second refusal. Post the unspent remainder again, keeping the first ask's expiry.
- [x] 8.3 Add a failing test: a store that missed the probe is reported slow, with waiting unknown, and the worker asks it again. Reserve "reconnect" for a store that is absent.

## 9. Review round 1

- [x] 9.1 Add failing tests: a refusal whose evictable count was unreadable, or stopped at its window short of the shortfall, reports waiting as unknown (null) and wakes the worker, which evicts what its own coverage check finds. Wake for room that may be covered.
- [x] 9.2 Add a failing test: the doctor says "at least 5" when more companion notes block eviction than it names.
- [x] 9.3 Replace the shortfall-and-remainder repost with an absolute free-space target, coalesced to the largest with the first ask's expiry; check the copies' coverage once per request; print GiB for 1024-based sizes.
- [x] 9.4 Add a failing test: a refusal in a process with no media supervisor wakes nothing and never says that eviction is freeing space now.
- [x] 9.5 Name the served-cell upgrade effect of the upload floor in the design's risks.
