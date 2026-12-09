## RENAMED Requirements

- FROM: `### Requirement: A small original meets a hard floor, not the upload floor`
- TO: `### Requirement: An original of any size meets a hard floor, not the upload floor`

## MODIFIED Requirements

### Requirement: Uploads keep a free-space floor on the vault disk

The service SHALL apply the configured `upload_floor_bytes` to the hydration of an original above `small_save_bytes` and the hard floor to every other payload allocation: multipart spools, resumable parts, final storage copies, signed-container extraction, archive members, client downloads, direct preserve and held uploads. A refusal SHALL report `MEDIA_SPACE_BUSY`. A personal install SHALL apply the hard floor without the key; a served cell without it applies no floor.

#### Scenario: An upload that would cross the floor

- **WHEN** the next upload allocation would consume the available room above the floor
- **THEN** the allocation is refused with `MEDIA_SPACE_BUSY` that names the free space, the floor and the size
- **AND** the listener retains any bytes it acknowledged on prior resumable requests

#### Scenario: Another write needs space reserved for a completed upload

- **WHEN** a final part has reserved space for its ordinary or pooled commit stages
- **THEN** another upload or hydration cannot spend that room
- **AND** a space refusal during commit leaves the full original available to the background retry

### Requirement: An original of any size meets a hard floor, not the upload floor

An allocation for an original SHALL meet only the hard floor: the owner's `small_save_floor_bytes` (0 switches it off), else 1 % of the volume between the larger of 1 GiB and `max_temporary_bytes` and 10 GiB, the lower bound winning. The upload floor never lies below it. The hydration of an evicted original above `small_save_bytes` (default 1 MiB) SHALL meet the upload floor, or the hard floor where none is set. The rows that an original causes follow its floor.

#### Scenario: A small save between the two floors

- **WHEN** free space is above the hard floor and below the upload floor and a 3 MB or a 10 MB evidence original is saved
- **THEN** the save succeeds

#### Scenario: Media between the two floors

- **WHEN** free space is in the same range and an evicted original above `small_save_bytes` needs hydration
- **THEN** the hydration is refused with `MEDIA_SPACE_BUSY` that reports the upload floor
- **AND** an original saved at the same time is kept

#### Scenario: A small hydration between the two floors

- **WHEN** free space is in the same range and an evicted original at most `small_save_bytes` needs hydration
- **THEN** the hydration succeeds

#### Scenario: A small save below the hard floor

- **WHEN** free space is below the hard floor and an evidence original is saved
- **THEN** it is refused with `MEDIA_SPACE_BUSY` that reports the hard floor

#### Scenario: Several small originals in one commit

- **WHEN** free space is between the floors and one commit writes four originals of any size
- **THEN** the commit succeeds

#### Scenario: One large original in the commit

- **WHEN** free space is between the floors and a commit writes a small original and one above 1 MiB
- **THEN** the commit succeeds and writes both

#### Scenario: A move of a large page

- **WHEN** free space is below the hard floor and a page above 1 MiB is moved
- **THEN** the move is refused with `MEDIA_SPACE_BUSY` and the page stays where it was

#### Scenario: Later graph work for a large original

- **WHEN** free space falls below the hard floor while the links to a moved original resume
- **THEN** that work waits with the reason `no_room` until the hard floor is met

#### Scenario: A stream of unknown length

- **WHEN** an upload of unknown length arrives with free space between the floors
- **THEN** it meets the hard floor for every write, whatever its length

#### Scenario: A personal install with no floor configured

- **WHEN** a personal install has no `upload_floor_bytes` and free space is below the volume-sized floor
- **THEN** a save is refused with `MEDIA_SPACE_BUSY` that reports the hard floor

#### Scenario: The floor is switched off

- **WHEN** the policy sets `small_save_floor_bytes` to 0
- **THEN** a save meets no hard floor

#### Scenario: The floor is set with no media store

- **WHEN** a personal install has no media store and its policy entry carries only `small_save_floor_bytes`
- **THEN** that value is the hard floor, and a policy entry that carries any other key without a store is still refused

#### Scenario: A setting that is not a whole number

- **WHEN** the policy sets `small_save_floor_bytes` or `small_save_bytes` to text, a negative number or a fraction
- **THEN** saves use the volume-sized floor and the log names the key once

## ADDED Requirements

### Requirement: A refusal for room evicts idle copies first and explains itself

A check before an upload's body, on a store that proves a copy by HEAD, SHALL evict idle cached copies for the shortfall for about two seconds without a lock, then re-check. A personal install SHALL NOT evict in a request. A refusal SHALL answer `MEDIA_SPACE_BUSY` from bounded recorded figures; evictable bytes are 0 where the worker cannot evict. Where they reach the shortfall it SHALL say to retry and carry `Retry-After`; else it names the change. It wakes the worker where they may reach it.

#### Scenario: Eviction covers the shortfall

- **WHEN** the check at ticket issue, or before a ticket send's body, finds an upload short of room and idle cached copies hold at least the shortfall
- **THEN** the request evicts them, finds the room and admits the upload
- **AND** a check inside a stream only wakes the eviction worker

#### Scenario: Eviction cannot cover the shortfall

- **WHEN** an upload is short of room and the idle cached copies hold less than the shortfall
- **THEN** the request evicts what it can and refuses with `MEDIA_SPACE_BUSY` that names the bytes evicted
- **AND** the refusal offers no wait, carries no `Retry-After` and wakes the eviction worker for nothing, so no copy leaves below the owner's target
- **AND** a refusal whose count could not be read, or stopped at its window short of the shortfall, reports whether waiting helps as unknown (null), carries no `Retry-After`, and wakes the worker, whose own check of the copies decides

#### Scenario: A personal install is short of room

- **WHEN** a personal install is refused for room and its store verifies a copy by a full digest
- **THEN** the request evicts nothing, wakes the eviction worker with an absolute free-space target (the free bytes at the refusal plus its shortfall) and answers at once, and no lock outlives the request
- **AND** the worker checks once per request that the copies reach the target, and evicts nothing for one that they cannot reach
- **AND** the woken pass frees space until the volume has the target free, even when the install is below its own eviction target, from verified cached copies only, and stops there

#### Scenario: A shortfall needs more than one page

- **WHEN** a woken pass reads one page of copies, stops, and the volume has less free than the target while the request has not expired
- **THEN** the request stays and the worker goes on without a second refusal, checking the copies' coverage no more than once
- **AND** the request is dropped when its target is reached or ten minutes after its first ask, and a larger target from a later refusal replaces a smaller one without moving that expiry

#### Scenario: Eviction cannot run

- **WHEN** an allocation is refused and the vault has no media store, the policy does not authorise eviction, or the store is not mounted
- **THEN** the evictable bytes are 0 and the message names what to change: authorise eviction, mount the store, or free disk space
- **AND** a vault with no media store is told to add one, free disk space or set `small_save_floor_bytes`, never to turn on a store's eviction
- **AND** the refusal offers no wait and carries no `Retry-After`

#### Scenario: The store is busy

- **WHEN** an allocation is refused and an earlier read still holds the store, so its identity read is pending
- **THEN** the message says that the store is busy, not that it must be mounted, and counts the cached copies as usual
- **AND** where they cover the shortfall the refusal offers a wait and carries `Retry-After`

#### Scenario: The store is slow to answer

- **WHEN** an allocation is refused, the idle copies cover the shortfall, and the store did not answer the probe in time
- **THEN** the message says that the store is slow to answer and that Evermatter will evict once it does, and never says to reconnect it
- **AND** whether waiting helps is unknown (null), the refusal carries no `Retry-After`, and the worker asks the store again after a short delay

#### Scenario: More candidates than one read covers

- **WHEN** an allocation is refused and the cached copies outnumber the fixed window that the refusal reads
- **THEN** the message reports the evictable bytes as "at least" that sum

#### Scenario: Nothing in the window can be evicted

- **WHEN** an allocation is refused, the cached copies outnumber the window, and none in the window can be evicted now
- **THEN** the message says that the first copies checked cannot be evicted now and that the others were not checked
- **AND** whether waiting can help is reported as unknown (null), and the refusal carries no `Retry-After`

#### Scenario: Nothing can be evicted

- **WHEN** an allocation is refused and no local original can be evicted
- **THEN** the message says that no stored original can be evicted and offers no wait

#### Scenario: No worker in this process can take the request

- **WHEN** an allocation is refused in a process that runs no media supervisor, such as a media child, a command, or a service whose media runtime is off
- **THEN** the refusal wakes no worker and never says that eviction is freeing space now
- **AND** it says that no media worker in this process can take the request, that the worker evicts on its own schedule down to its own target, and how often it runs
- **AND** whether waiting helps is unknown (null), and the refusal carries no `Retry-After`

#### Scenario: Eviction is under way but short

- **WHEN** an allocation is refused in the process that runs the media supervisor, the evictable bytes reach the shortfall, and the eviction worker has been asked for a pass
- **THEN** the message says that eviction is freeing space and the HTTP answer carries `Retry-After`

#### Scenario: A hold is refused for room

- **WHEN** a held upload is refused for room
- **THEN** its HTTP answer carries the same figures, and `Retry-After` when waiting can help

#### Scenario: A resumable create is refused for room

- **WHEN** an owner or a delegated resumable create is refused for room and waiting can help
- **THEN** its HTTP answer carries `Retry-After`

### Requirement: A page without a stored copy reference does not stop the media total

The media total SHALL count a page that never named a stored original as 0 bytes, so such a page SHALL NOT make the total unknown. A page that had a binding and lost it SHALL keep the total unknown, also through a rebuild of the projection. Eviction SHALL keep refusing to evict an original whose companion page has incomplete identity. `evermatter doctor` SHALL name those pages by path.

#### Scenario: One companion page has no stored original

- **WHEN** a companion page names no stored original and offload checks the media allowance
- **THEN** the total is counted and offload is not refused with `MEDIA_ALLOWANCE_UNKNOWN`

#### Scenario: A bound page loses its binding by an edit

- **WHEN** a companion page that held a stored original's binding is edited so that it names none
- **THEN** the media total is unknown and names that page until a save restores the binding

#### Scenario: A rebuild meets a page that lost its binding

- **WHEN** the projection rebuilds while a page that held a binding names a broken reference
- **THEN** the page's unknown row keeps the original it held, so a later edit cannot drop it

#### Scenario: Eviction meets a page with incomplete identity

- **WHEN** a page that blocks an original's eviction has incomplete identity
- **THEN** that original is kept local and `evermatter doctor` names the page

### Requirement: An upload ticket is admitted before it is issued

`upload_files` SHALL check the disk floor, the size limit and the hold quota before it issues a ticket when it is given `size_bytes`, and the floor alone without it. A refusal SHALL issue no ticket and SHALL say why. The ticket route SHALL run the same checks before it claims a ticket, so that a refusal there spends none. A ticket issue, a ticket claim and a delegated resumable create SHALL evict first; the owner's resumable create and a direct `/upload` SHALL NOT.

#### Scenario: No room at issue

- **WHEN** `upload_files` is called while free space is below the hard floor
- **THEN** it refuses with `MEDIA_SPACE_BUSY` and issues no ticket

#### Scenario: The hold quota is full

- **WHEN** `upload_files` is called with a `size_bytes` while the session holds its quota
- **THEN** it refuses with `HELD_UPLOAD_QUOTA` and issues no ticket

#### Scenario: The collection store is busy

- **WHEN** `upload_files` is called while the collection store's writer is busy with other commits
- **THEN** it issues the ticket without waiting for the store, because the ticket commits no page

### Requirement: A send that kept nothing leaves its ticket usable

A one-shot send that is refused with no byte kept SHALL leave the ticket usable until it expires, for at most five sends. A resumable ticket SHALL come back only after a typed refusal raised before any session record exists. A cancel, an I/O error, a send whose outcome is unknown and a send whose login is no longer valid SHALL leave the ticket spent. A save kept as a `kept` state counts as bytes kept.

#### Scenario: Room returns after a refused send

- **WHEN** a ticket send is refused for room and room returns before the ticket expires
- **THEN** the same ticket sends the file and the file is held

#### Scenario: Five sends that kept nothing

- **WHEN** one ticket is refused five times with nothing kept
- **THEN** the fifth refusal says that the ticket is used and a sixth send is refused as an unusable ticket

#### Scenario: A cancelled resumable ticket

- **WHEN** a resumable session that a ticket opened is cancelled
- **THEN** the ticket stays spent

### Requirement: A description is accepted on every upload lane

`upload_files` SHALL accept `description` on every lane. A ticket that saves on arrival SHALL store it with the file. Any other ticket SHALL store none, and the reply SHALL say which save field takes it, or that the save has no such field and which field keeps free text.

#### Scenario: A description on a held Source upload

- **WHEN** `upload_files` is called with lane `source`, `expected_sha256` and a `description`
- **THEN** the ticket is issued and the reply says that no description is stored and names the `save_source` field for free text

### Requirement: Several files take one upload call

`upload_files` SHALL take up to eight files in `uploads`, each with `filename`, `size_bytes` and optional `expected_sha256` and `description`, under one lane, scope and category. Before issuing it SHALL check the disk floor for all files together, the media allowance for the files offload stores, and the hold quota for files held together, not tickets that save on arrival. It SHALL issue one ticket per file in order, or none and say why. A top-level file field with `uploads` is refused by name.

#### Scenario: Four files in one call

- **WHEN** `upload_files` is called with four items in `uploads`
- **THEN** the reply lists four tickets in the given order and one send line that sends all four files

#### Scenario: A batch that fits only file by file

- **WHEN** each file fits above the hard floor but the four together do not
- **THEN** `upload_files` refuses with `MEDIA_SPACE_BUSY` naming the four files and issues no ticket

#### Scenario: A held batch above the hold quota

- **WHEN** four files would be held together and the session may hold three
- **THEN** `upload_files` refuses with `HELD_UPLOAD_QUOTA`, says that one session holds at most three files and the stated bytes in all, and issues no ticket

#### Scenario: A batch that saves each file on arrival

- **WHEN** `upload_files` is called with a scope and category and more files than the hold quota allows
- **THEN** the tickets are issued, because each send saves its file and releases its hold

#### Scenario: A batch above the media allowance

- **WHEN** each file fits what remains of the media allowance and the files together do not
- **THEN** `upload_files` refuses with `MEDIA_ALLOWANCE_EXCEEDED` and issues no ticket

#### Scenario: One ticket of a batch

- **WHEN** a person sends the second file with its own ticket
- **THEN** the file is held and the other tickets stay usable

#### Scenario: A top-level file field with `uploads`

- **WHEN** `upload_files` is called with `uploads` and a top-level `filename`
- **THEN** it refuses and says to give `filename` inside each item

### Requirement: `evermatter attach` shows why a send was refused

`evermatter attach` SHALL print the refusal's reason line after its status and code, and SHALL take one file per ticket of a batch handoff in the order of its tickets.

#### Scenario: A refusal for room

- **WHEN** a send is refused with `MEDIA_SPACE_BUSY`
- **THEN** `evermatter attach` prints the floor and whether the upload still works

### Requirement: The owner can read the disk use by category

One function SHALL report free space and bytes for originals, state, backups and other use, with cached copies a part of the originals. `evermatter doctor` SHALL print it and the media status SHALL carry it. An unreadable figure SHALL be null, never 0, and each walk SHALL stop after a bounded time. Backups SHALL be the configured local repository on the vault's volume, else null with a reason. A figure from the inventory carries its time; the other use is null when figures disagree.

#### Scenario: A figure that was never counted

- **WHEN** the originals were never inventoried
- **THEN** the report shows the originals and the other use as null

#### Scenario: The state directory is on another volume

- **WHEN** the state directory is on a different volume than the vault
- **THEN** its bytes are not taken from the vault volume's used bytes

#### Scenario: Backups that use none of this disk

- **WHEN** no backup is configured, the repository is remote or it is on another volume
- **THEN** the backups figure is null with the reason, and the other use is not reduced

#### Scenario: A local backup repository on the vault's volume

- **WHEN** the configured repository is a local path on the vault's volume
- **THEN** its allocated bytes are the backups figure

#### Scenario: The inventory is older than the volume

- **WHEN** the recorded originals and the state exceed the volume's used bytes
- **THEN** the other use is null and the originals carry the time of their inventory

### Requirement: The owner is warned before saves fail

`read_instructions` and `recall_context` SHALL carry one owner-only line on a local personal service when free space is below the larger of twice the hard floor and 3 % of the volume, or the oldest open save is over 5 minutes old. Below the floor that a hydration meets, evicted originals SHALL be said to stay away until space frees. An unknown reading raises no warning. The line SHALL read only the volume, the policy, one recorded inventory and two index seeks, and SHALL NOT count the queue.

#### Scenario: Free space nears the floor

- **WHEN** free space is below twice the hard floor and above the hard floor
- **THEN** `read_instructions` and `recall_context` carry the line before any upload is refused

#### Scenario: A vault with no upload floor

- **WHEN** a vault with no `upload_floor_bytes` has free space below twice the volume-sized floor
- **THEN** the line reports the free space and the floor at which saves stop

#### Scenario: Evicted originals below the upload floor

- **WHEN** free space is below the floor that a large hydration meets and some originals are evicted
- **THEN** the line says that evicted files cannot come back until that floor is free

#### Scenario: A cloud cell or a non-owner

- **WHEN** the caller is not the owner of a local personal service
- **THEN** no warning line is added
