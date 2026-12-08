# personal-original-eviction Specification

## Purpose
Keep space available on a personal vault disk while preserving the owner’s ability to recover every evicted original from a declared store.

## Requirements

### Requirement: An owner command makes a declared store serve eviction

An owner command SHALL make one declared `filesystem` store serve eviction on a personal install, and SHALL set the vault disk's free-space floor. Eviction SHALL stay off until the owner runs it. The command SHALL refuse a store that was not declared, a store whose adapter is not `filesystem`, and a store that holds replicas.

#### Scenario: A store that holds replicas

- **WHEN** the owner names a declared store that holds a replica of any original
- **THEN** the command refuses and the configuration does not change

### Requirement: The owner learns the recovery path and can turn eviction off

The owner command's output SHALL say that an evicted original's plaintext leaves any mirror of the vault, and that the store and the exported key are then its recovery path. A second command SHALL turn eviction off, and the existing drain SHALL bring evicted originals back as space allows.

#### Scenario: The owner turns eviction off

- **WHEN** the owner turns eviction off while originals are evicted
- **THEN** no further original is evicted, and the drain hydrates evicted originals that fit while the rest stay readable from the store

### Requirement: A personal install keeps its media store configuration under its state root

When `EXOMEM_MEDIA_STORE_CONFIG` is unset, a personal install SHALL read its media store configuration from a file under its state root, and the owner command SHALL write the vault's entry there. A set variable SHALL take precedence.

#### Scenario: The owner turns eviction on

- **WHEN** the owner runs the command with a declared `filesystem` store and a free-space floor, and the variable is unset
- **THEN** the state root's configuration file names that store as the vault's `store`, with eviction enabled and a target derived from the floor
- **AND** the output names the recovery path of an evicted original

### Requirement: A personal eviction store lives on another device

A filesystem store declared for personal eviction SHALL reside on a different device from the vault. Declaration SHALL retain that device's open directory through marker publication and confirm the configured path still reaches it before recording the declaration.

#### Scenario: A store on the vault's own device

- **WHEN** the owner declares a filesystem store whose root is on the vault's device
- **THEN** the declaration is refused with `MEDIA_STORE_DECLARATION_REFUSED` and no store is recorded

### Requirement: Eviction on a personal install keeps every original recoverable

On a personal install, eviction SHALL NOT drop an original's local bytes unless the owner has confirmed an export of the decryption identity of its pointer's key version. Eviction SHALL require a settled publication and verify the size and SHA-256 of the whole ciphertext. A pointer without a recorded publication time SHALL keep its original. A configuration without `eviction_settle_seconds` SHALL read as 0.

#### Scenario: The key is not exported

- **WHEN** an idle original's confirmed copy is in the eviction store and the owner has not confirmed the export of its key version
- **THEN** eviction keeps the original, and the status names `key_not_exported` as the reason

#### Scenario: A copy that is still settling

- **WHEN** an original's copy was published less than the settle period ago
- **THEN** eviction keeps the original, and a later pass evicts it once the period has passed and the copy still hashes correctly

#### Scenario: The store is not mounted when an evicted original is read

- **WHEN** something reads an evicted original while the eviction store's volume is not mounted
- **THEN** the read fails with `MEDIA_STORE_UNAVAILABLE`, nothing is written at the original's path, and no replica is quarantined

### Requirement: Eviction keeps the verified copy durable and reachable through the unlink

Eviction SHALL retain the verified store and version through the unlink and confirm that they remain reachable at the configured path. Before a filesystem version authorizes eviction, the service SHALL flush its containing directory and the retained store root.

#### Scenario: The named store changes after verification

- **WHEN** the configured path loses its verified volume or version before unlink
- **THEN** eviction keeps the original and reports the store unavailable
- **AND** declaring a blank replacement under a recorded store name cannot claim the original identity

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

### Requirement: The floor covers the store writes an original causes

The floor SHALL cover the database, search and graph writes derived directly from a stored Markdown original, including the graph rows of pages that re-derive because they link to it and the rows that a move deletes at its source. Other pages that the same commit writes or deletes are outside the floor, as they are in a commit that carries no original. A move that updates lineage SHALL keep the original's floor protection for later projection.

#### Scenario: A small original in a large store

- **WHEN** a stored Markdown original is small and the store database is large
- **THEN** the floor reserves room in proportion to the records the write inserts and deletes, including the graph rows of pages that link to the original
- **AND** the size of the store database does not refuse the original

#### Scenario: An outside rename meets the floor

- **WHEN** the importer pairs an outside rename of a stored Markdown original and the move would cross the floor
- **THEN** it retains the source and destination pairing across restart and continues unrelated imports
- **AND** a retry revalidates both paths immediately before committing the move
- **AND** a replacement file with the same verified bytes retains the floor protection

### Requirement: The owner status shows what eviction keeps and why

The owner status SHALL report the count and plaintext bytes of local and evicted bound physical originals as of its last complete inventory. Filings of one shared object SHALL contribute one physical original. The status SHALL report the result and time of the latest attempt separately. The last eviction pass can report `key_not_exported`, `store_unavailable`, `settling`, `nothing_idle` or `below_target`. An unreadable value SHALL show as unknown.

#### Scenario: Eviction waits for the key export

- **WHEN** the vault disk is above its target and every idle original's key version is unexported
- **THEN** the status shows the local and evicted counts and the wait reason `key_not_exported`

#### Scenario: A later inventory cannot prove the custody of a shared original

- **WHEN** a complete inventory precedes a failed walk of the shared bindings
- **THEN** the status preserves the earlier counts and reports that the new attempt failed

### Requirement: Personal eviction measures pressure from the space available to the service

Personal eviction SHALL use the space available to the service for both the starting threshold and the low-water target.

#### Scenario: Earlier candidates keep their originals

- **WHEN** a bounded eviction pass encounters retained candidates while there is still storage pressure
- **THEN** later passes continue to other candidates and retain the original low-water target

#### Scenario: A personal import requests extra space

- **WHEN** an import requests extra space below the personal eviction target
- **THEN** the worker waits for the vault to reach its configured eviction target

#### Scenario: Pressure changes during a personal eviction pass

- **WHEN** the disk reaches the low-water target or the owner changes the admitted policy before unlink
- **THEN** the worker keeps the original and evaluates the current policy on its next pass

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

#### Scenario: The refusal is explained where it is answered

- **WHEN** an allocation is refused inside a lock and the code that answers with the refusal has released its locks
- **THEN** that code explains the refusal once, which reads the recorded figures and wakes the eviction worker where room may come, and a caller that reads only the code or the exception text meets the explained refusal

#### Scenario: A caller who is not the owner is refused

- **WHEN** a refusal for room reaches a caller whose principal is not the owner
- **THEN** it keeps the code, the outcome, whether waiting helps, `Retry-After` and who can act, and carries no free bytes, floor, originals' bytes or evictable bytes
- **AND** it still wakes the eviction worker where room may come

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

#### Scenario: A held resumable file meets the session limit

- **WHEN** `upload_files` is called for a file past the one-shot limit that ends as a held file, while the session already holds files
- **THEN** the hold quota is checked against the session limit that the commit applies, so a file that the commit would hold gets a ticket
- **AND** one function names the hold limit of each ticket kind for the hold, the quota check, the commit and the issue check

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

#### Scenario: The doctor line

- **WHEN** `evermatter doctor` prints the disk line
- **THEN** it says when the originals were last counted, and a non-zero size below 0.05 GiB reads "under 0.1 GiB", never "0.0 GiB"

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
