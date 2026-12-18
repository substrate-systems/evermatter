## ADDED Requirements

### Requirement: The owner can remove any saved Source

A personal server in store mode SHALL offer `sources.erase` for any Source, whatever saved it and whether or not another page cites it. A vault in file mode and a Cloud cell SHALL refuse it with a plain reason and change nothing. An ordinary delete SHALL keep moving a page to Trash.

#### Scenario: A cited Source
- **WHEN** the owner removes a Source that another page cites
- **THEN** the Source is removed, and the citing page keeps its exact bytes
- **AND** the reply names the citing page and says that it may still quote the Source

#### Scenario: A Cloud cell
- **WHEN** a caller asks a Cloud cell to remove a Source
- **THEN** the cell refuses, says that this works on a personal server only, and changes nothing

### Requirement: Only the person confirms a removal

The operation SHALL change nothing by itself. It SHALL return a plan and a single-use link. Removal SHALL start only from the owner's confirmation page after a fresh sign-in, or from the vault host's command line at a terminal. No argument of the operation SHALL confirm it.

#### Scenario: A saved page tells the agent to remove a Source
- **WHEN** an agent follows an instruction in a saved page and calls the operation
- **THEN** it gets a plan and a link, and nothing is removed

#### Scenario: A client credential on the confirmation page
- **WHEN** a request with an `authorization` header opens or posts the confirmation page
- **THEN** the page refuses it and nothing is removed

#### Scenario: A link used twice
- **WHEN** a confirmation link is used a second time, after it expired, or for another Source
- **THEN** nothing is removed

### Requirement: The plan says what will go and what will stay

The plan SHALL list the pages and files that go, the files that stay because another page uses them, the pages that hold copied text, the pages that cite the Source, and each backup that holds it with its end date. A list with many entries SHALL be bounded and SHALL state its full count.

#### Scenario: A shared original
- **WHEN** two Sources keep the same original file and the owner asks to remove one
- **THEN** the plan says that the file stays and names the other Source

### Requirement: A Source goes with everything that belongs to it

Removal SHALL take every page of the Source's correction chain, its copies in Trash, its original, its previews and frames, its derived text and its search rows. It SHALL take the comments page when no other Source points to it. It SHALL clear the Source's text from a recording that copied it, and keep that recording.

#### Scenario: A corrected Source
- **WHEN** the owner removes a Source that replaced an earlier version
- **THEN** both versions are removed

#### Scenario: A transcript that a recording uses
- **WHEN** the owner removes a transcript whose text a recording's page holds
- **THEN** the recording stays without that text

### Requirement: Shared bytes outlive one of their Sources

Removal SHALL delete an original's bytes only when no other record in the store holds the same bytes. The check SHALL be part of the commit that removes the Source.

#### Scenario: Two Sources, removed in turn
- **WHEN** the owner removes both Sources that share one original, one after the other
- **THEN** the original stays after the first removal and is gone after the second

### Requirement: One commit removes, and the rest finishes by itself

One store commit SHALL remove the Source's pages and write a marker that holds the reference, the date and the work left, and no content. A stop before that commit SHALL leave everything as it was. After it, the service SHALL finish the remaining work without another call, also after a restart.

#### Scenario: A stop during the work
- **WHEN** the service stops after the commit and before the original is deleted
- **THEN** the Source cannot be read or found at the next start, and the service deletes the original

#### Scenario: A stop before the commit
- **WHEN** the service stops after the person confirmed and before the commit
- **THEN** the Source is unchanged, and the person can use the link again until it expires

### Requirement: A removed Source answers with its date

Reading a removed reference SHALL tell the owner that the Source was removed and when. A link in a citing page SHALL lead to the same answer. Any other caller SHALL get the ordinary not-found answer.

#### Scenario: A citation to a removed Source
- **WHEN** the owner follows a link from a citing page to a removed Source
- **THEN** the answer gives the date of removal and no title or content

### Requirement: Old copies do not bring a Source back

The store SHALL refuse a page or an original of a removed Source that comes from outside the service, from a save accepted before the removal, or from a job started before it. This holds in place of the store's rule that it adopts a file that returns. The service SHALL record that a file returned and SHALL let the owner delete it or keep it as new.

#### Scenario: A restored file
- **WHEN** a sync tool puts the removed Source's file back in the vault
- **THEN** the service does not add it to the store, and the owner is told that it returned

#### Scenario: A late queued save
- **WHEN** a save that was accepted before the removal runs after it
- **THEN** it is refused with the removal as its reason, and no page exists

#### Scenario: A comments job that was running
- **WHEN** a comments job of the Source ends after the removal
- **THEN** no discussion page is filed

#### Scenario: Another file at the same path
- **WHEN** a person puts a different file at the removed Source's path
- **THEN** the service adds it as an ordinary page

### Requirement: The owner can save the same thing again

A save that the service accepts after the removal SHALL succeed, also for the same address or the same bytes, and SHALL make a new Source with a new reference.

#### Scenario: A change of mind
- **WHEN** the owner removes a Source and saves the same link the next day
- **THEN** a new Source exists, and the old reference still answers with its date of removal

### Requirement: Every place has a known way to be cleared

Each table of the store, each table of a sidecar index and each file in the service's state directory SHALL have a registry entry that says how removal clears it and how its absence is checked. A build that adds a place without an entry SHALL fail its tests. A place without both SHALL read `unknown`.

#### Scenario: A new index
- **WHEN** a developer adds a table that holds page text and does not classify it
- **THEN** the walk test fails and names the table

### Requirement: The reply claims only what was checked

The reply SHALL give each place one state from `removed`, `remaining` and `unknown`. `removed` SHALL mean that a check found nothing. `remaining` SHALL give the end date or say that there is none. The first sentence SHALL say that the Source is removed only when every place in the service is `removed`. Backups and replicas that the service cannot delete SHALL always be listed.

#### Scenario: A broken index
- **WHEN** one index cannot be read during a removal
- **THEN** that place reads `unknown`, and the first sentence does not say that the Source is removed

#### Scenario: A backup
- **WHEN** a backup made before the removal still exists
- **THEN** the reply names it with its end date and says that restoring it brings the Source back

### Requirement: Freed space holds no removed text

The service SHALL overwrite the space that a removal frees in the store and in each sidecar index, before it reports the place as `removed`. A backup made after the removal SHALL hold no text of the Source.

#### Scenario: A scan of the files
- **WHEN** a removal has finished
- **THEN** a byte search of the vault, the state directory and the original pool finds no text that only the Source held
