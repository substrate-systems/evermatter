## ADDED Requirements

### Requirement: An operator plans one exact removal

The platform SHALL admit only a hand-started operator Job with production permission for that run. `plan` SHALL read only and bind one account, cell, item reference and content hash to a digest. It SHALL show what goes, what stays and when managed copies expire. The operator SHALL check permission for that digest. `apply` SHALL recheck the plan under the hold before removal.

#### Scenario: Another writer changes the item

- **WHEN** the current item, owned copy set or surviving bindings differ from the approved plan
- **THEN** apply refuses and gives a code and the line ids that need a new plan

#### Scenario: A connector attempts removal

- **WHEN** a connector or serving cell attempts to start the Job
- **THEN** it cannot plan or apply a removal

### Requirement: The request and the answers lie in the account

The account holder SHALL name the item, the recipients and the answers in a note of their own account. The operator SHALL get the reference of that note and no title, path or word of the item. The approval SHALL be the digest of the plan with its answers, sent from the mail address of the account.

#### Scenario: Somebody holds only the mailbox

- **WHEN** a new request comes from the account's mail address and the account has no request note
- **THEN** the plan stops, and nothing about the account is answered

#### Scenario: An assistant writes the note

- **WHEN** a request note exists and no approval came from the account's mail address
- **THEN** apply does not start

#### Scenario: The item changed between two plans

- **WHEN** a place has other content than in the earlier plan
- **THEN** it has a new line id, and no earlier answer counts for it

#### Scenario: An answer is written into the note that has a line

- **WHEN** a line of the plan stands on the request note or on the log, and the owner writes an answer for it into the note
- **THEN** the line keeps its id, and the answer counts in the next plan

#### Scenario: A log entry moves to an archive between two plans

- **WHEN** the owner answered a line for a log entry about another page, and the entry moves to an archive of the log
- **THEN** the line keeps its id and its answer

#### Scenario: The request stands on the item itself

- **WHEN** the request note is the item, or a page that goes with it
- **THEN** the plan refuses and asks for a note of its own

#### Scenario: Two pages have the item's reference

- **WHEN** a page outside the item's set, live or in Trash, has the reference of the item or of a page that goes with it
- **THEN** the plan refuses and names both, and nothing is removed

#### Scenario: The item has a copy in Trash

- **WHEN** a page in Trash has the item's reference, and its record names a path that the item has or had
- **THEN** it belongs to the set, and the plan does not refuse for it

#### Scenario: The request stands on a page with other content

- **WHEN** the request note, or an entry of its history, holds other text
- **THEN** the note stays after the run, and the plan lists each place in it that holds a searched phrase, as for any other page

#### Scenario: A group gains a place

- **WHEN** a new copy shares the phrases of a group that the owner answered
- **THEN** the next plan shows the group as open, with the new place marked

#### Scenario: A mail with a forged sender

- **WHEN** an approval names the account's address, and neither DMARC nor, for a domain without a policy, an aligned DKIM or SPF check passed
- **THEN** it does not count, and the operator tells the address in the control database how to go on

### Requirement: A list names everything that goes

Each plan SHALL list each page, file, record, voice profile and kept copy of the account that the removal drops or takes words out of. The tree of an earlier restore on the volume SHALL be an entry with its date. The lines about the item on the product's own listing pages SHALL count as parts of the item. The plan SHALL name in words what else goes: saved replies and served context, the service's records of recent saves, and state that is temporary or built again.

#### Scenario: A recording loses copied words

- **WHEN** the removal clears a transcript that another recording page copied from the item
- **THEN** the list names that page

#### Scenario: Files of an earlier restore are on the volume

- **WHEN** the volume holds the tree of an earlier restore
- **THEN** the list names it with its date and says that it goes

#### Scenario: Something is saved between two plans

- **WHEN** the owner saves an unrelated page after the first approval, and the listing pages change
- **THEN** the list does not change, and no second wait starts

#### Scenario: A temporary file appears between two plans

- **WHEN** a job of the cell leaves a temporary file after the first approval
- **THEN** the list does not change, and no second wait starts

### Requirement: An approval waits before the item goes

Apply SHALL wait after an approval: 24 hours with a second factor that is at least seven days older than the request, and otherwise seven days. The wait SHALL cover each entry of the list of what goes. When the list of a later plan has an entry that the approved list lacks, the wait SHALL run again from the approval of that plan. The account's address SHALL hear of each approval.

#### Scenario: Somebody who holds the mailbox signs in too

- **WHEN** the account has no second factor, or one added in the seven days before the request, and an approval arrives
- **THEN** the account holder has seven days in which deleting the request note, or a mail, stops the run

#### Scenario: A page that stays changes during the wait

- **WHEN** a listed place changed after the first approval, and the owner answers that it may stay
- **THEN** apply needs the approval of the last plan and no second wait

#### Scenario: The item is filled with other words during the wait

- **WHEN** somebody edits the item after the first approval, so that it shares words with other pages, and answers for each of them that it goes
- **THEN** the last plan names them as new in the list of what goes, and the wait runs again in full from its approval

#### Scenario: One more place goes

- **WHEN** a later plan drops a voice profile, empties a collection or removes a copy that the first approved list lacks
- **THEN** the wait runs again in full

#### Scenario: The request note names another item

- **WHEN** the item or the recipients in the note changed after the first approval, or another note carries the request
- **THEN** a new case starts with its own wait

### Requirement: Only the account holder can read the words of the plan

The titles, paths and words of the plan SHALL be encrypted inside the pod to the recipients in the request note, and only to those. The operator SHALL get line ids, kinds, counts, codes, digests and dates. The request, the pod logs and the termination message SHALL hold no title, path or word of the account.

#### Scenario: The operator opens everything that a plan leaves

- **WHEN** the operator reads every file, Secret and log of a finished plan that they can decrypt
- **THEN** they find how many places share words with the item, and no title, path or word

#### Scenario: The account holder supplied no recipient

- **WHEN** the request note has none
- **THEN** the plan stops before it reads anything else

#### Scenario: A saved page has a title that looks like an answer

- **WHEN** the title of a listed page holds line breaks, control characters or the words of an answer
- **THEN** the owner's part shows it as one quoted title, and no line of the plan is hidden or added

#### Scenario: The recipient is the operator's own

- **WHEN** the request note names a recipient that belongs to the operator, or one that is not an age X25519 recipient
- **THEN** the plan stops before it reads anything else

#### Scenario: The owner answers a line

- **WHEN** the owner reads a place in their part of the plan and answers with its line id
- **THEN** apply acts on that place, and the operator never learned which page it is

#### Scenario: The routine reader reads the logs of a plan

- **WHEN** an identity that can read every pod log reads the log and status of a finished plan
- **THEN** it finds no title, path, reference or text of the item

### Requirement: An item includes the pages that the product made from it

The set of an item SHALL be the page that the owner names and every page that belongs to it by the page-fields registry, live and in Trash. The personal removal SHALL read the same definition. A pointer field without a value there SHALL stop the plan.

#### Scenario: A long text has further parts

- **WHEN** the owner removes a Source whose text was filed in several parts
- **THEN** every part goes with it, and no part is a place that the owner must answer for

#### Scenario: A video has frames

- **WHEN** the owner removes a video whose scenes were filed as pictures with pages of their own
- **THEN** those pages and pictures go, unless another filing holds the same picture

#### Scenario: A container has members

- **WHEN** the owner removes a signed container
- **THEN** the pages of its members go with it

#### Scenario: A recording's page copied a transcript

- **WHEN** the owner removes the transcript
- **THEN** the copied words leave the page of the recording, and the recording stays

#### Scenario: A collection was built from the item

- **WHEN** the owner removes a file that a collection's rows were imported from, and answers that the collection becomes empty
- **THEN** no reply, total, summary page or replica holds a value of its rows, and the collection keeps its fields
- **AND** the owner was told before that rows from other files go too and can be imported again

#### Scenario: Two filings name one page of comments

- **WHEN** the owner removes one of them
- **THEN** the page of comments stays, and it goes when the last of them is removed

#### Scenario: The owner names a part

- **WHEN** the named page belongs to another page
- **THEN** the plan refuses and names that page in the owner's part

### Requirement: One filing has a defined removal boundary

The Job SHALL support one live note, Source or evidence file in either storage mode, including older saves, with its Trash copies. It SHALL refuse schema, settings, access rules, collections, entities, plans, Records pages or rows and service pages. Ordinary navigational links without a citation or embed SHALL stay. An original or replica SHALL go only after a second check proves no surviving binding at commit.

#### Scenario: Two filings share an original

- **WHEN** the owner removes one filing and a live or Trash filing still binds those bytes
- **THEN** the other filing and its bytes remain readable

#### Scenario: A copy is in a closed folder
- **WHEN** the access file of the cell excludes the folder that holds a copy of the item
- **THEN** the plan lists and marks that copy, the owner approves it, and the run removes it
- **AND** no reply of the service names it

### Requirement: One definition decides what copied text is

A searched phrase SHALL be a run of eight words of the item's text after normalisation, or of 24 characters where a script writes no spaces. In a text that mixes both, a word SHALL count as three such characters. Each text of the item SHALL be searched for itself. A text that is shorter than a phrase SHALL be one phrase when it has at least four words, or twelve characters where a script writes no spaces. The plan and the last message SHALL say what this search does not find.

#### Scenario: A page repeats the thought in other words

- **WHEN** a page tells what the item says without eight of its words in a row
- **THEN** the plan does not list the page, and it says that such places are not found

#### Scenario: A recording with a short transcript

- **WHEN** the item is a recording with a long page and a transcript of six words, and another page holds those six words
- **THEN** the plan lists that page

#### Scenario: A short note was copied

- **WHEN** the item is a note of six words and another page holds the same six words
- **THEN** the plan lists that page

### Requirement: A group of places goes only place by place

Places of one kind MAY form a group that one answer lets stay. The answer that a place goes SHALL count only for a single place, which the plan SHALL show with its title, its own matching words and how much other text it holds.

#### Scenario: A Trash copy shares only a signature

- **WHEN** the owner answers that a group of Trash copies goes
- **THEN** the plan removes none of them on that answer, and it names the copies to answer one by one

### Requirement: The owner answers for every place that shares text with the item

The plan SHALL list every place outside the item that holds a searched phrase, with the words. No rule and no date SHALL leave a place out, except saved replies, served context and the service's records of recent saves, which are removed. The owner SHALL answer for each: it goes, it may stay as their own text or as a separate filing, or they keep the quote and the plan refuses. The approved digest SHALL cover the answers, and the owner's part SHALL show each answer as the run read it, beginning with everything that goes.

#### Scenario: The item quotes an older page of the owner

- **WHEN** the owner says that the words on that page are their own
- **THEN** the page and its history stay, and the plan and the message name the place

#### Scenario: Many messages of a thread quote parts of the item

- **WHEN** one place holds all the phrases that another place of its kind holds
- **THEN** both are one group that one answer lets stay, and the line shows every word that matches in either

#### Scenario: The owner pasted a quote into an older page

- **WHEN** a page from last year holds a paragraph of the item
- **THEN** the plan lists that page with the words, whatever dates the store knows

#### Scenario: A line has no answer

- **WHEN** the owner answered for all places but one
- **THEN** apply does not start

#### Scenario: Another app changes an answer before the approval

- **WHEN** the owner wrote that a place may stay, and an app changed that answer to "it goes" before the next plan
- **THEN** the owner's part names the place at its beginning, among what goes, above the digest that it asks the owner to send

#### Scenario: An answer changes after the approval

- **WHEN** the answers that reach apply differ from those under the approved digest
- **THEN** apply refuses and changes nothing

### Requirement: The owner can free an item that a page cites

The plan SHALL list every blocking citation and the edit that frees the item.

#### Scenario: An old Source has provenance and a plain link

- **WHEN** one page cites the Source as provenance and another merely links to it
- **THEN** the plan refuses and names the provenance edit while preserving the plain link

#### Scenario: The item replaced another Source

- **WHEN** the owner removes the successor of a replaced Source
- **THEN** the replaced Source stays out of every reply, and the plan names it
- **AND** the owner can have it removed next, in either order

#### Scenario: The owner deletes the page that quotes the item

- **WHEN** that page is in Trash and holds the quote
- **THEN** the plan lists the Trash copy, and it goes with the item when the owner says so

#### Scenario: The owner edits a quote out of a page

- **WHEN** the kept history of that page still holds the quote
- **THEN** the next plan lists the history entry, the owner lets it go, and the item can be removed
- **AND** the page and its other history entries stay readable

### Requirement: A copy that no owner can edit can go

A copy that no owner can edit and that holds a searched phrase SHALL go with the item when the owner answers so: a history entry, a Trash copy, a held edit, a kept save, an undo bundle, or an entry about another page on a page that the product writes to list pages or events (an index page, the log or an archive of the log). No other carried state is such a copy. The plan SHALL refuse when it holds a searched phrase, unless the owner answers that it may stay.

#### Scenario: A log entry quotes the item

- **WHEN** the reason of an edit of another page holds a searched phrase, and the owner answers for that log entry that it goes
- **THEN** the new volume has the log without that entry, and the other page stays

#### Scenario: Another kind of state holds a phrase

- **WHEN** a correction receipt holds a searched phrase, and the owner does not answer that it may stay
- **THEN** the plan refuses

### Requirement: A record that only refers to the item stays

A record version, a receipt or a page that nobody can edit SHALL stay when it only refers to the item. The plan SHALL list it with the words that stay readable. One that holds a searched phrase SHALL block the plan, unless the owner answers that it may stay.

#### Scenario: A record names the Source it came from

- **WHEN** a record's current or earlier version holds the Source's reference and none of its text
- **THEN** the plan lists that version as a place that keeps the name, and apply can run

#### Scenario: A record holds a sentence of the Source

- **WHEN** an earlier version of a record holds a searched phrase of the Source's text, and the owner does not let it stay
- **THEN** the plan refuses and names the record and the version

### Requirement: Live removal preserves all other items

The run SHALL build the state without the item on a new volume and only read the old one. It SHALL compare all other pages and originals, prove the absence of the item, and prove it again on the started cell before the owner can save. A failure before that SHALL start the cell on the old volume. The old volume SHALL be destroyed after a clean backup has restored.

#### Scenario: Remains on the disk

- **WHEN** the run is over and somebody reads every block of the serving volume
- **THEN** the item is found only in the places that the plan recorded as staying

#### Scenario: Remains of the run on another volume

- **WHEN** a volume of the run held a word of the item, also after a stop or a way back
- **THEN** it is destroyed, and the case does not close before the provider no longer has it

#### Scenario: A volume without a key of its own

- **WHEN** the cell's volume or a retained volume of the cell is on local storage or under the shared volume key
- **THEN** the plan refuses, names the volume to the operator, and changes nothing

#### Scenario: A large cell

- **WHEN** the plan computes that the cell would be away for longer than the limit
- **THEN** it refuses and tells the owner's part and the operator the time

#### Scenario: A purge changes an unrelated original

- **WHEN** the post-removal check finds an unplanned change
- **THEN** the cell starts on the old volume, and no history is retired

### Requirement: The state registry decides what is carried

The Job SHALL carry every canonical family and every family that the state registry marks as not rebuildable, without the item. It SHALL drop only rebuildable or temporary state. It SHALL carry every table of the canonical store that its owner did not mark as derived. State that neither the registry, the store schema nor the module that owns a table knows SHALL stop the plan. A setting or consent of the account SHALL survive the run.

#### Scenario: The account has face search on

- **WHEN** a run removes an item from an account that switched face search on
- **THEN** face search is still on after the run, with its consent record
- **AND** no vector of a face from the removed item is left, also not as the centre of a group, unless a staying filing holds the same original

#### Scenario: The item is a recording and the account knows voices

- **WHEN** the owner removes a recording
- **THEN** the plan lists every voice profile, and the owner drops it or keeps it knowing that it may contain a share of the recording

#### Scenario: A record refers to a removed item with a sensitivity class

- **WHEN** the item is removed and the record stays
- **THEN** the record keeps the sensitivity class that it had through the item

#### Scenario: A file is unknown

- **WHEN** the cell holds a state file that the registry does not name
- **THEN** the plan refuses and names the file's family

### Requirement: Earlier recovery points are retired

After verifying the clean backup, the Job SHALL forget all other snapshots, including tagged points, and prune with `--max-unused 0`. It SHALL verify the clean restore and run the existing collector after prune. The hold SHALL have a deadline and a recovery path. Apply SHALL require a proved managed expiry bound within 40 days of acceptance.

#### Scenario: A locked version outlives prune

- **WHEN** the live item is absent but a hidden version is still locked
- **THEN** the account holder gets the verified expiry date and the case awaits a version absence check

#### Scenario: Prune times out after forget starts

- **WHEN** the cell serves from the new volume
- **THEN** it goes on serving, and a recovery starts from the clean backup or a later one while the operator finishes prune

### Requirement: Every copy that the run makes has an end

The run SHALL name each copy that it makes, delete it at a named step and verify that it is gone. No phase SHALL write content of the account to a node's own disk. The expiry date SHALL cover the longest time that a deleted copy can remain in a snapshot. The case SHALL stay open while a copy is left.

#### Scenario: A plan is given up

- **WHEN** the owner decides against the removal after a plan
- **THEN** the Secret of the request, both parts of the plan and every scratch copy are deleted, the owner's note stays, and the same happens 30 days after a plan was sent that nobody answered

#### Scenario: A run stops in the middle

- **WHEN** a step fails before the cell serves from the new volume
- **THEN** the new volume and every list that the run wrote are deleted, and the cell serves from the old one

#### Scenario: Somebody searches the node after a run

- **WHEN** a plan and a run have ended and the node's own disk is searched for marked words of the item
- **THEN** none is found, because temporary files were in memory or on the scratch volume that the run destroyed

#### Scenario: A scratch copy is left

- **WHEN** live removal and expiry are verified and one copy of the run still exists
- **THEN** the case does not close, and the operator is told which copy it is

### Requirement: The account holder hears what is gone and what is not

Acceptance SHALL be the time at which apply starts, after the wait. The account holder SHALL hear what is gone, where the item's name or shared words stay readable, which voice profiles were kept, that earlier restore points are gone, which earlier volumes can have left remains, and the latest expiry date. The case SHALL close only after verified absence.

#### Scenario: A record still names the item

- **WHEN** live removal is verified and a record version keeps the item's title
- **THEN** the message says that the title stays readable in that record

### Requirement: Restores honour the private case record

The operator SHALL retain the opaque item reference, reason code, requester, dates, outcome, and the id and time of the clean snapshot in a private case record outside the cell, with an encrypted copy outside the cluster. The record SHALL exclude item titles, paths and text. A copy that is older than the clean snapshot of a completed removal SHALL NOT be opened or delivered, unless the account holder agrees, under the rule for approvals, that each item removed since that copy comes back.

#### Scenario: An older recovery image contains the item

- **WHEN** a recovery, an original offer or a delivery would use a copy that is older than a removal
- **THEN** it is refused before anything opens, and the operator is told to use a later copy

#### Scenario: Every later copy is lost

- **WHEN** only a copy from before one or more removals is left, and the account holder agrees by a proven mail that names each of those items and repeats the code of the question
- **THEN** the restore opens with them, their cases are recorded as undone by the owner, and a new request can remove an item again

#### Scenario: The account holder does not agree

- **WHEN** only a copy from before the removal is left, and the account holder refuses
- **THEN** a refusal without a proven sender does not count, the copy stays closed, and the account holder can take the refusal back until the copy ends

#### Scenario: The account holder wants the last copy gone sooner

- **WHEN** a proven refusal asks for the copy to go before its last day
- **THEN** it goes seven days after the account's address was told, and a mail in that time stops it

#### Scenario: The account holder does not answer

- **WHEN** only a copy from before the removal is left, and no answer has come
- **THEN** the copy stays closed, an encrypted copy of it is kept for 90 days from the first mail, and the account holder has been told that day and that it is the last copy

#### Scenario: The account never removed anything

- **WHEN** a manual recovery starts, and a complete case table or a complete export store, neither brought back from an older copy since the date of the backup copy, holds no case of the account
- **THEN** the recovery goes on

#### Scenario: The case record cannot be read

- **WHEN** a manual recovery starts, and neither the case table nor the export store proves that it is complete
- **THEN** nothing is decrypted until one of them does or, when both are lost for good, until the account holder says by a proven mail with the code of the question that no item was removed since that copy

#### Scenario: The export store is older than a removal

- **WHEN** the export store was itself brought back from an older copy after the date of the backup copy
- **THEN** it does not count as proof that there is no case, however complete it looks

#### Scenario: The control database is older than a removal

- **WHEN** the case table came back from a backup and its running number is lower than the one of the export store, or the export store cannot be read
- **THEN** the table does not count as proof that there is no case
