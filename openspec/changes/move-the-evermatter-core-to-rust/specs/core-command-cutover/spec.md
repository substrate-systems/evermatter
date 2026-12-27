# Spec Delta

## Purpose

Define how a public command moves from the Python implementation to the Rust core, what evidence the move needs, and how the command goes back.

## ADDED Requirements

### Requirement: A command moves to the core whole

The core SHALL compute a command that it serves from the command's arguments to the content of its reply. A command that Python serves MUST NOT commit rows through the core's writer. When the core cannot decide a request, it SHALL refuse the whole request before anything of the reply leaves, and Python SHALL serve it whole.

#### Scenario: The core cannot decide a caller's request

- **WHEN** the core receives a request from a caller whose permissions it does not yet support
- **THEN** it refuses the request with a counted reason and writes nothing
- **AND** Python serves the same request from its start

### Requirement: What Python hands the core decides nothing but a release

Until Python's core paths retire, Python MAY hand the core facts of its own process, finished members of a reply, and the release decision of its policy kernel. The design SHALL list them, and none of them may rank or choose. The core SHALL apply that release decision, and SHALL check before the receipt that the policy behind it is still the same.

#### Scenario: A list of collections

- **WHEN** the core lists the owner's collections, and Python hands it the count of notes that wait for a row
- **THEN** the core reads and orders the collections itself, and the release step decides on the finished reply

### Requirement: The worker names what is due until the core can

Until Python's core paths retire, `recall_context` MAY take the rows of `relevant_due_refs` from the read door, which answers from its copy of the worker's list. A recall MUST NOT ask the worker for them. When the rows come late, or do not cover the recall's store snapshot, the core MUST refuse the whole request by name. It MUST NOT leave the block out for that reason.

#### Scenario: The door does not answer in time

- **GIVEN** a recall that reaches pages, and a door that does not answer the core's question within its limit
- **WHEN** the core serves the recall
- **THEN** the core refuses it with `due_rows_late`
- **AND** Python serves the same recall from its start

#### Scenario: Something became due since the list was made

- **GIVEN** a list of due items that covers the store up to one commit
- **WHEN** a later commit adds, changes or deletes a page, a plan item or a record row, and a recall that reaches a page comes before the list covers that commit
- **THEN** the core refuses the recall with `due_state_behind`, also when the list names nothing about that page, item or row
- **AND** Python serves the same recall from its start

### Requirement: A recall names collections as they are now

The key by which an index says how current it is covers the pages of the vault and not the manifests of its collections. So before the core serves a recall it MUST compare every collection that the activation index or the catalogue names with the manifest that the store holds, or with the manifest's file where the store holds none. The core MUST refuse the recall when one differs. Python reads such a manifest again and serves the recall.

#### Scenario: A collection was renamed after the index was written

- **GIVEN** an index whose key equals the vault's, and a collection whose manifest was revised since the index read it
- **WHEN** the core is asked for a recall
- **THEN** the core refuses it with `index_behind`, or with `catalogue_behind` when only the catalogue names the older manifest
- **AND** the core serves the same recall with the new title once the index has read the manifest

### Requirement: A recall says which state it answers from

A recall MAY be answered while the activation index or the catalogue has not followed the last saves. The reply MUST then say so in both processes, in the same fields and words: `map.stale`, `generation.index_stale`, the state that the older rows were built from, and one sentence in `limits`. That sentence MUST say that entries may be old or missing. No other sentence and no cut to the caller's size may displace it.

#### Scenario: A note that has nothing to do with the turn was saved

- **GIVEN** a note that was saved after the index and the catalogue were built
- **WHEN** a recall about another subject comes before they follow
- **THEN** the core serves the reply that Python builds from the same index and catalogue
- **AND** the reply says that it is stale, and names the state that they were built from

#### Scenario: Four other sentences apply

- **GIVEN** a recall from older rows whose reply has four other limits to tell, or is cut to its short form
- **WHEN** either process serves it
- **THEN** `limits` still says that recent changes may be missing or shown as they were before

### Requirement: The core leaves a recall that a later save can touch

Before the core answers from older rows, it MUST find by the store's change log every page that changed since. It MUST refuse the recall when it cannot name them all, when the index or the catalogue records a state that this store never had, or when one of them can touch the recall: a page that every recall reads, one whose old or new name has a word of the caller's, one that the recall reached or leads to, or one that the reply shows or quotes.

#### Scenario: The turn names a page that was just saved

- **GIVEN** a new page about a person, which neither the index nor the catalogue has
- **WHEN** a recall names that person
- **THEN** the core refuses it with `index_behind`, or with `catalogue_behind` once the index has the page

#### Scenario: The store was put back from a copy

- **GIVEN** a store that was put back from a copy older than the index, and written to until its revision is past the one that the index records
- **WHEN** a recall comes before the index follows
- **THEN** the core refuses it, because the change log has another entry at that revision

#### Scenario: A page that every recall reads has changed

- **GIVEN** a stance, the owner's page, a profile, a skill or a collection that was saved after the index and the catalogue were built
- **WHEN** any recall comes before they follow
- **THEN** the core refuses it, and Python answers

### Requirement: The core shows no row that the store has moved past

A row of a page, a collection or a plan item that the reply shows MUST be compared with the store. The core MUST NOT show one that has moved, also where Python would show it in its new form. No reply of either process shows the date of a deleted page on a topic or a project, nor a project that has left the registry. Those rows bear the newest date of the pages below them.

#### Scenario: A shown page is gone

- **GIVEN** a page on the map that was deleted, moved or excluded after the catalogue was built
- **WHEN** a recall comes before the catalogue follows
- **THEN** no reply of the core names that page

#### Scenario: The newest page about a topic is gone

- **GIVEN** a topic on the map whose newest page was deleted after the catalogue was built
- **WHEN** a recall comes before the catalogue follows
- **THEN** the core refuses it, and Python shows the topic with the newest date of the pages that are left, or not at all

#### Scenario: A project left the registry

- **GIVEN** a project that was removed or renamed after the index and the catalogue were built
- **WHEN** a recall comes before both follow
- **THEN** the core refuses it, and Python shows no removed project and no name of before

#### Scenario: The caller holds the map already

- **GIVEN** a caller that holds the map, and a page on it that was changed since
- **WHEN** that caller's next recall comes before the catalogue follows
- **THEN** the core does not say that the map is unchanged

#### Scenario: A page was closed after the catalogue was built

- **GIVEN** a reply of the core from older rows, and a rule of the owner's that closes a page between the read and the release
- **WHEN** the reply is to leave
- **THEN** the whole of it is kept back, and not only the entry of that page
- **AND** the core refuses every later recall while the rule stands

### Requirement: A recall from older rows asks for the missing build

After a recall that was answered from older rows, by either process, the worker MUST ask for the builds that would bring them forward, unless one of those runs or waits, or the rows have moved on since. No reply of the core waits for that. A build that keeps failing MUST NOT run more often than its usual gap allows.

#### Scenario: The build after a save failed

- **GIVEN** a save whose index or catalogue build failed, and no later save
- **WHEN** a recall is answered from the older rows
- **THEN** the worker schedules the missing build
- **AND** once it is done, the next recall no longer says that it is stale

### Requirement: A caller is told once, whichever process answers

An upkeep item, the advice to save an episode and a new vocabulary entry SHALL reach a caller as often as they would from the worker alone. A worker that starts again beside a door SHALL still know what a caller was told; a worker without a door forgets it. The worker SHALL stay the only owner of the state that decides the first two. A process that holds a copy of that state MUST NOT answer a recall that may carry one of them, or any recall while its copy may be out of date.

#### Scenario: Two recalls open one session together

- **GIVEN** an upkeep item that waits for the caller, and a read door that serves recalls
- **WHEN** the caller's first two recalls arrive at the same moment
- **THEN** exactly one of the two replies carries the item

#### Scenario: A process starts again in the middle of a session

- **GIVEN** a session in which the caller was told of an upkeep item and of a new vocabulary entry
- **WHEN** the read door or the worker starts again, and the caller recalls once more
- **THEN** the reply carries neither of them again

#### Scenario: The reply has no room for a new vocabulary entry

- **GIVEN** a recall of the core that holds a new vocabulary entry
- **WHEN** the connector cuts the entry out of the reply to keep to its caller's size
- **THEN** the entry does not count as told, and a later reply with room for it carries it
- **AND** the record of what the caller holds names only what the reply kept

### Requirement: Conformance with Python precedes the switch

A command SHALL switch to the core only after its results match Python's. The comparison SHALL cover the reply and every effect of the command, including receipts. A difference in what a caller may see SHALL block the switch, whatever the overall match rate is. An uncompared or unported case SHALL count as neither matched nor passed.

#### Scenario: One case shows a withheld item

- **WHEN** every case but one matches, and in that case the core's reply names an item that Python withholds
- **THEN** the command does not switch

#### Scenario: A write command is compared

- **WHEN** the same sequence of writes runs through both implementations on twin vaults
- **THEN** the canonical rows, the derived rows and the content of each receipt are equal, apart from the declared generated identifiers and times
- **AND** both receipt chains pass the verifier

### Requirement: A read command needs three results to switch

A read command SHALL have three results with the core that will serve:
- Every corpus case that the core answers is equal. The baseline names every other case and may only shrink.
- The shadow and a replay on a copy of the store give at least 1,000 full comparisons of at least 100 different requests, 99.9% equal, with no blocking difference.
- After at least one night and one restart in shadow, the service names no reason but too few comparisons or different requests. The command's bound fits.

#### Scenario: The corpus alone is equal

- **WHEN** every case of the corpus is equal and no shadow has run on the service
- **THEN** the command does not switch

### Requirement: A hosted cell qualifies each read command locally

The image SHALL pass the home gate and 1,000 rehearsal comparisons per command across three invented vault sizes. Each cell SHALL earn 300 distinct equal reads in one night or match all distinct reads it can generate if it has 30 to 299. The cell SHALL restart its engine child and match 20 further reads that night. Qualification SHALL survive worker restart on the same image. An upgrade or restore SHALL require qualification again. This threshold replaces the service's own.

#### Scenario: Another cell qualifies

- **WHEN** another cell qualifies the image but this cell has yet to qualify its command
- **THEN** Python answers this cell's command

#### Scenario: A small cell finishes its inventory

- **WHEN** the cell has 30 to 299 distinct requests, all match, and 20 further reads match after the child restarts that night
- **THEN** the command may switch if its settings allow it

#### Scenario: The worker returns

- **WHEN** the worker restarts with a previously qualified image and valid local state
- **THEN** the command keeps its qualification
- **AND** an upgrade, restore or unreadable local state requires new qualification

### Requirement: A hosted cell generates its own night reads

The cell SHALL compare owner replies and generate whole, unit and continuation page reads and plain, filtered and sorted record queries at night. It SHALL vary the starting position by date, wrap, and stop after the 300-match target and a margin of 30 candidates. It SHALL bound optional work and yield to traffic and anonymous memory pressure. A stopped cell or limited reader SHALL generate no copies.

#### Scenario: A reader is active at night

- **WHEN** foreground work arrives during night comparisons or the cell runs short of memory
- **THEN** optional work yields and the reader continues

### Requirement: Hosted comparisons keep only counts

The cell SHALL hold comparison requests, replies, marks and distinct-input keys in memory. Persist only image-local eligibility and totals by command, verdict and fixed class. The operator SHALL receive only daily totals. Both copies SHALL leave no receipt, query log or use marks. Compare SQLite temporary data SHALL stay in memory, with a 16 MiB allowance. Restore SHALL exclude the counters.

#### Scenario: A difference or a crash occurs

- **WHEN** an in-cell comparison differs or the cell stops while holding a pair
- **THEN** no request, reply, derived key or per-request trace reaches logs, disk, receipts, dumps, swap or backups

### Requirement: A cell counts only fully judged requests

The cell SHALL use the home judge and count each distinct full match once. Unknown or changed state, incomplete Python replies, oversized replies and ordinary hand-backs SHALL earn no credit. A new pair SHALL give no credit to a moved pair. A warm oracle may verify the original reply at the same state. A hand-back where only the engine withheld content SHALL keep the home blocking verdict.

#### Scenario: A duplicate follows a move

- **WHEN** a request matches twice and a third attempt spans a commit
- **THEN** it earns one distinct match
- **AND** the moved attempt earns none, even if a fresh pair matches

### Requirement: A hosted cell withdraws only the affected command

A first unexplained difference SHALL durably block the command on that image, discard its qualification and close routing immediately. After activation only an equal second pair at the same store state may reopen it. A counter write failure SHALL leave routing closed. Dead, late or absent children SHALL leave Python and store readiness available.

#### Scenario: A sampled reply differs

- **WHEN** the first sample of a delivered engine reply has a blocking difference
- **THEN** later calls to that command use Python while confirmation is pending
- **AND** failure to confirm equality leaves it closed across worker restart

#### Scenario: The optional engine dies

- **WHEN** the child dies mid-read or fails each start
- **THEN** the cell stays ready if Python and the store are ready, and Python serves reads and saves

### Requirement: Hosted read switches start off

The cell SHALL default `EVERMATTER_CLOUD_READ_ENGINE`, `EVERMATTER_READ_DOOR_READ_MEMORY` and `EVERMATTER_READ_DOOR_RECORD_MEMORY` to off. A command in shadow SHALL use Python. An on setting SHALL permit promotion only after qualification. With the engine off or both commands off, the cell SHALL start no child and do no comparison work.

#### Scenario: The engine is enabled for one command

- **WHEN** the master switch and only the page-read switch are on
- **THEN** record queries stay with Python and the engine sees no copies of them

### Requirement: A service switches on its own evidence

A switch SHALL belong to one service and rest on that service's own evidence. Every release SHALL ship it `off`.

#### Scenario: The evidence comes from another service

- **WHEN** one service has all three results for a command, and another service has none
- **THEN** only the first may switch, and the default of the next release stays `off`

### Requirement: A sample of what the core serves is compared

While a read command is `on`, the service SHALL compare a sample of the replies that the core served with Python's. The rules and counts of the shadow SHALL decide, and the sample SHALL rest as the shadow does. A comparison SHALL begin after the reply left, and its number and time SHALL be bounded. A difference that forbids a switch SHALL show in the status and the log. The core SHALL serve no reply while the part of the service that takes the sample, or keeps the reply for it, is missing.

#### Scenario: The core goes wrong while it serves

- **WHEN** a release of the core serves replies with another body than Python's, and the command is `on`
- **THEN** a sampled reply counts as a difference, and the status names the command and the class of the difference
- **AND** no caller has waited for that

#### Scenario: One part of the service is of an earlier release

- **WHEN** a command is `on`, and an upgrade or a rollback leaves either the service's launcher or the core's door at a release that takes no sample
- **THEN** Python answers every read, and the core serves none
- **AND** the status gives that reason, and says to refresh the launcher when it is the older part

#### Scenario: A save comes between the two replies

- **WHEN** the store changes after the core has served a reply and before Python has read, and again while both read once more
- **THEN** the pair counts as not compared and not as a difference

#### Scenario: The machine is short of memory

- **WHEN** the service has too little memory for a comparison
- **THEN** the core goes on to serve, and no comparison runs until the rest is over

### Requirement: A command goes back to Python once a served reply is proven wrong

When a sampled reply differs in a class that forbids a switch, both sides SHALL read once more. Python SHALL answer the command from then on if they differ in such a class again at an unmoved store, or if no move explains the first difference and the second one is in what a caller may see. A move explains no such difference, except a page of a recall that the core's own release check let go. A second read in which only Python refuses a login that it took before confirms nothing.

#### Scenario: A second read confirms the difference

- **WHEN** a served reply differs in a class that forbids a switch, and both sides read once more at an unmoved store and differ again
- **THEN** Python answers every later read of that command, and no read tries the core
- **AND** the status names the command and class
- **AND** outside a hosted cell, the status and log also name the time
- **AND** the core still serves the other commands

#### Scenario: A second read does not confirm the difference

- **WHEN** the second replies are equal, Python does not answer in time, or the store moves again and the replies do not differ in what a caller may see
- **THEN** the core goes on to serve the command, and a difference that was found once still counts

#### Scenario: The core shows twice what a caller may not see

- **WHEN** the served reply and the core's second reply both hold a page that Python's hide from the caller and that the core's release check did not let go, and the store moves during both reads
- **THEN** Python answers every later read of that command

#### Scenario: Pages of a recall go one after the other

- **WHEN** a page that the core's reply to a recall names is deleted before Python reads, and another one during the second read
- **THEN** the core goes on to serve recalls, and the difference that was found once still counts

#### Scenario: The core's release check is wrong

- **WHEN** the core's recalls name a page that its release check wrongly let go, while the store moves during each read
- **THEN** Python answers every later recall after the first second read during which the store stood still

#### Scenario: A login ends between the two replies

- **WHEN** the core has served a reply, Python refuses the login when it reads, and both refuse it in the second read
- **THEN** the pair counts as not compared
- **AND** Python answers every later read of that command when the core lets that login in again

#### Scenario: A login ends between Python's two answers

- **WHEN** a served reply differs from Python's, and Python refuses the login only in the second read
- **THEN** the second read confirms nothing, and the core goes on to serve the command
- **AND** the difference that was found once still counts

### Requirement: Only clean comparisons of another release or the owner bring a withdrawn command back

Outside hosted cells, a withdrawn command SHALL stay with Python until the release ends or the owner clears it. In the next release it SHALL stay in shadow until that release has no blocking result or undecided `governance` difference, or the owner clears it. Restart SHALL preserve withdrawal. Hosted cells use their own qualification and withdrawal rules.

#### Scenario: The door starts again at home

- **GIVEN** a service outside a hosted cell
- **WHEN** Python answers a command because of a confirmed difference, and the core's door ends and starts again in the same release
- **THEN** Python still answers that command, and the status still names the class and the time

#### Scenario: The next release starts

- **WHEN** Python answers a command because of a confirmed difference, and another release starts whose switch for that command says `on`
- **THEN** Python still answers that command, and the core's replies to copies of its reads are compared
- **AND** the status names the release that gave the command back, and each reason that still forbids a switch

#### Scenario: The next release proves itself at home

- **GIVEN** a service outside a hosted cell
- **WHEN** the comparisons of the next release hold no reason that forbids a switch any more, and no undecided `governance` difference
- **THEN** the core serves the command again, also after the core's door starts again, and its replies are compared as before

#### Scenario: The owner brings the command back at home

- **GIVEN** a service outside a hosted cell
- **WHEN** Python answers a command because of a confirmed difference, in this release or in an earlier one, and the service's owner clears it
- **THEN** the core serves the command again at once, and its replies are compared as before

#### Scenario: The service goes back to the release that was wrong

- **WHEN** a command was served again in a later release, and the service goes back to the release that gave it back
- **THEN** Python answers that command there

### Requirement: The owner can withdraw a command, and the status names each withdrawn one

The service's owner SHALL be able to give a command back to Python without a restart of the service, and SHALL be told when a restart of the core's door would undo that. The status SHALL name each command that went back, the release that gave it back and what still forbids it. When the door cannot read which commands these are, Python SHALL answer every command.

#### Scenario: The owner sees a wrong reply first

- **WHEN** a command is `on` and the service's owner gives it back to Python
- **THEN** Python answers every later read of that command without a restart of the service, also after the core's door starts again
- **AND** the status counts the owner withdrawal, and outside a hosted cell says since when

#### Scenario: Nobody can tell what was proven wrong

- **WHEN** the core's door starts and cannot read the store that keeps the confirmed differences
- **THEN** Python answers every command, and the status gives that reason

### Requirement: The status names every reason that forbids a switch

The shadow's status SHALL name every reason that forbids a command's switch, apart for the running release, which decides:
- a difference in what a caller may see, in what a reply says or in what it tells of a failed save, and any class that the repository does not explain
- fewer than 1,000 full comparisons or 100 different requests among them
- less than 99.9% equal among the full comparisons and all differences
- more than one in ten of the core's answers without a full comparison.

#### Scenario: Every reply says something else

- **WHEN** the core's replies hold another body, row, total or order than Python's
- **THEN** the status names that difference as a reason that forbids the switch

#### Scenario: Nothing was compared yet

- **WHEN** a command has fewer comparisons than a switch needs, and none of them differs
- **THEN** the status says that it does not know yet whether the command may switch

#### Scenario: One reply is silent about a failed save

- **WHEN** Python's reply tells the caller that a save failed, the core's reply does not, and both do so again when they are asked once more
- **THEN** the status names that difference as a reason that forbids the switch

#### Scenario: Many reads could not be compared at home

- **GIVEN** a service outside a hosted cell
- **WHEN** the core answered 100 reads, and 11 of them could not be compared because the store moved or what they leave to record is unknown
- **THEN** the status names that as a reason that forbids the switch, with the count by reason
- **AND** none of the 11 counts as equal

### Requirement: The comparisons count what the core answered

The status SHALL count each answer that the core gave in shadow and each selected sample once, including lost samples and partial comparisons. It SHALL count a read that the core handed back apart, by its reason, because Python answers its caller. It SHALL keep canaries separate. It SHALL count only the current version of the comparison rule, also after rows become tallies.

#### Scenario: An answer lacks two parts of its comparison

- **GIVEN** 999 full matches and one difference that the repository explains
- **WHEN** another answer matches in all but two parts, which nobody could compare
- **THEN** the status reports 999 equal replies of 1,000 full comparisons, and one of 1,001 answers as not wholly compared

#### Scenario: The core hands many reads back

- **GIVEN** enough comparisons of enough different requests, all of them equal
- **WHEN** the core handed back more reads than it answered
- **THEN** the status names each reason and its number, and none of them forbids the switch

#### Scenario: The rule changes in the same release

- **WHEN** a door with a new comparison rule opens a store with rows and tallies of an older rule
- **THEN** those observations remain readable and give the new rule no comparisons

### Requirement: The comparison keeps nothing that was said

Outside hosted cells, the comparison store SHALL keep only lengths for turns, conversations, and people or speakers named by a search. This applies to arguments, filters and conditions. It SHALL keep no text or digest of those values and no authorisation session key. Query words, including SQL, may stay as sent. Other retained request fields SHALL pass the shared egress scrubber.

#### Scenario: A recall with a conversation differs

- **WHEN** the two replies of a recall differ, and the recall came with a conversation and the key of an authorization session
- **THEN** no file under the vault's machine-local state root contains the turn, a text of the conversation, the key or a digest of any of them
- **AND** the row of the read still names the places that differ

#### Scenario: The store was written by an earlier release

- **GIVEN** a store in which a release without this rule kept requests as they came, before an upgrade or after a rollback
- **WHEN** a door opens it
- **THEN** no request of that release and no digest of one stays in its files, also none of a row that is deleted already
- **AND** a request that a release with this rule kept stays
- **AND** every count stays, but that of the different requests leaves out the rows of that release

### Requirement: A commit between two reads is no difference

When two replies differ beside a change of the store, settings or access rules, or tell of a failed save differently, both SHALL read once more if possible. The shadow SHALL keep both observations linked and count the original request and timing once. A correct new reply SHALL NOT turn a wrong or unverified first reply into a match. A second read of Python's SHALL leave its receipt and no other record of use.

#### Scenario: A second pair agrees after the store changes

- **WHEN** a commit came between two different replies and both readers now agree
- **THEN** the original difference remains visible and the read earns no match

#### Scenario: Only the first answer shows a page

- **WHEN** a page is saved or closed between the two reads of a shadow, only the core names it, and the second pair agrees
- **THEN** the status counts that read as undecided and as one without a full comparison, and it forbids no switch by itself
- **AND** it forbids the switch when the core names a page too many in the second pair as well

#### Scenario: An earlier message or a date differs

- **WHEN** the final result agrees but an earlier message, a repeated field's order or a date in the page or records differs
- **THEN** the judge reports a difference
- **AND** it permits a generated time to vary only in its declared place and within the interval of the corresponding read

#### Scenario: Python lacks its title table on a page read

- **WHEN** a link or its picture warning differs while Python has no current title table
- **THEN** only Python's warm rendering at the same store can confirm the original answer
- **AND** a contradiction counts as a difference and a missing table leaves the read unverified

#### Scenario: The person changes the level between the two reads

- **GIVEN** a recall that the core served, and whose reply waits for Python's second answer
- **WHEN** the person changes the level or an access rule before Python gives that answer, and the two replies differ in what a page says
- **THEN** the pair counts as not compared, and the core goes on answering the command

### Requirement: A recall that Python answered under other conditions is no measure of the core

The shadow SHALL count two recalls that differ as not compared, by a reason of its own, when Python has no current list of the vault's titles, or when a reply was cut to its caller's size while only one of the two had to hold something more, such as a notice. In the second case, and when Python chose its leads without that list, the shadow SHALL ask both again. Each reason SHALL excuse only the fields that it explains. A difference in any other field, or in what a caller may see, SHALL count.

#### Scenario: Only one reply had to make room

- **GIVEN** a recall whose reply is cut to its caller's size
- **WHEN** Python's reply carries a new vocabulary entry and lost a block to it, and the core's reply kept that block
- **THEN** the pair counts as not compared, and both are asked again without anything to tell

#### Scenario: The core names a page too many

- **GIVEN** any reason for which the shadow does not compare a part of two replies
- **WHEN** the core's reply names a page that Python's reply does not name, and that reason does not explain it
- **THEN** the pair counts as a difference in what a caller may see, on the first read and on the second one

#### Scenario: Python cannot quote from a linked page

- **GIVEN** a recall that Python answered while it had no current list of the vault's titles
- **WHEN** the core's reply quotes a line behind a link that Python's reply only names, or behind which it quotes another line, and another field differs too
- **THEN** the quote is excused, and the other field counts as different

#### Scenario: A short reply differs with nothing to tell

- **WHEN** neither reply had to tell its caller anything once, and the two cuts differ
- **THEN** the pair counts as different

### Requirement: A recall that Python answered from an earlier map is judged by a second answer

When the two replies to a recall differ and Python's read says that it served the map of before a save, the shadow SHALL ask Python once more without that map, and SHALL compare the core's first reply with that answer. No field is excused there, and the pair SHALL count as any other. Nothing that the core says about itself SHALL start that second read. Until Python has answered, the difference SHALL neither confirm nor clear a wrong reply.

#### Scenario: A page was saved after the map was built

- **GIVEN** Python still serves the map of before a page was saved
- **WHEN** the core's reply names that page, and Python's answer without that map equals the core's reply
- **THEN** the read counts as equal, and the core goes on answering the command

#### Scenario: A fault looks like an earlier map

- **GIVEN** Python still serves an earlier map
- **WHEN** the core answers from an older state that it calls current, leaves out a live page, or states a wrong current state
- **THEN** the read counts as different, also when the core would answer right if it were asked again

### Requirement: A second answer that proves nothing leaves the recall not compared

When the store, a setting or an access rule changed since the core's reply to a recall that waits for Python's second answer, both SHALL read once more. When the core's first reply is no longer there, because of such a change or a restart, an equal second pair SHALL count as not compared, by a reason of its own, and one that differs SHALL count as different. When Python cannot answer without the earlier map, the pair SHALL count as not compared, by a reason of its own.

#### Scenario: The core restarts while a recall waits for its turn

- **GIVEN** Python answered a recall from an earlier map, and the core's reply differed
- **WHEN** the core restarts before Python's second answer, and the second replies of both are equal
- **THEN** the read counts as not compared, by a reason of its own

#### Scenario: Python has no time for another map

- **WHEN** Python answers the second read from the earlier map as well, or not at all
- **THEN** the read counts as not compared, and the reason says why
- **AND** an earlier wrong reply of the command still counts

### Requirement: The notice of failed saves is judged apart from the rest of a recall

In a recall that Python answered from an earlier map, the notice of failed saves SHALL be judged apart from the rest. When the first two replies differ in it, the core SHALL answer once more for that notice alone, and its first reply SHALL still be the one that is compared in all else.

#### Scenario: A wrong recall also differs in its notice of failed saves

- **GIVEN** Python still serves an earlier map
- **WHEN** the core's first reply is wrong and lacks the notice, and its second reply is right in both
- **THEN** the read counts as different for what the first reply said, and not for its notice

### Requirement: Only a page that the release step let go waits for the second answer

A page that the core's recall names, that Python's does not name, and that the release step did not let go SHALL count at once as a difference in what a caller may see. Every name SHALL count as a page, and the reference of a profile as the page that it is about, except the map and its parts by topic, an entry for a project that shows no path of a page, and a value in a row of a released collection that is not spelled as a reference or a path of a page.

#### Scenario: The reply names a project without a page

- **GIVEN** Python still serves an earlier map
- **WHEN** only the core's reply names a project, and its entry shows no path
- **THEN** the pair waits for Python's second answer

#### Scenario: The release step did not let the page go

- **GIVEN** Python still serves an earlier map
- **WHEN** the core's reply names a page that the release step did not let go
- **THEN** the pair counts at once as a difference in what a caller may see

### Requirement: The second answers to recalls hold nobody up

Python's second reads for recalls SHALL run after the caller has its reply, and one at a time. After one for a recall that the core did not serve, a pause SHALL follow that grows with the time that Python took. A recall that comes within the pause SHALL wait for its turn and then be compared, and SHALL NOT hold up the second read of another command or take the place of a copy of one. These reads SHALL leave the maps that Python holds and builds for its callers as they were.

#### Scenario: Many recalls follow a save

- **GIVEN** Python still serves an earlier map, and answered one recall of the comparison without it a moment ago
- **WHEN** the next recall that the core did not serve differs from Python's
- **THEN** Python is asked again only after the pause, and the core's first reply is compared with that answer

### Requirement: What the release step keeps back is compared too

When the release step keeps back a part of the core's reply, and Python did not keep the same part back, the comparison SHALL count a difference in what a caller may see. It SHALL do so also when Python then serves the request.

#### Scenario: Only the release step kept an item back

- **WHEN** the core's reply names an item, the release step takes it out, and Python's reply never held it
- **THEN** the comparison counts a difference in what a caller may see
- **AND** the command does not switch

#### Scenario: Both replies lost the same item

- **WHEN** the release step takes the same line out of the core's reply and out of Python's
- **THEN** the read counts as handed back, and not as a difference

### Requirement: A reply of the core leaves after its receipt

While a read command is `on`, the core's reply SHALL leave only after the gate still names the writer that the read began under, and after its receipt has committed. The core SHALL NOT serve a reply that its shadow could not compare. The release step SHALL decide each page that the core records for a recall; that every page which a recall shows has such a record is checked by the comparison, and not while the core serves.

#### Scenario: The core serves a read

- **WHEN** the owner reads a page while page reads are `on`
- **THEN** the receipt commits before the reply leaves
- **AND** Python receives the request at most later, for a comparison that no caller waits for

#### Scenario: The writer changes during a read

- **WHEN** another writer takes the store over between the core's read and its receipt
- **THEN** the core writes no receipt and passes, and Python answers

#### Scenario: A Source is replaced during a read

- **WHEN** a correction replaces a Source between the start of the core's read and its receipt
- **THEN** the core writes no receipt and passes, and Python answers without that Source

#### Scenario: The reply fails after its release

- **WHEN** the core's reply was released, and an error comes up while the reply is put together for the caller
- **THEN** the caller gets Python's answer and not that error

### Requirement: Python answers when the core does not

While a read command is `on`, Python SHALL answer each request that the core cannot answer, answers late, or gets while it is gone or of another release than the service. The wait before Python starts SHALL have a fixed bound, and the core SHALL learn with each request when that wait ends. A request that Python has received for its caller SHALL NOT be sent again. A restart with the switch at `off` SHALL bring every request back to Python.

#### Scenario: The core hangs

- **WHEN** the core does not answer within its bound
- **THEN** Python answers, and the caller has lost no more than that bound
- **AND** Python gets the request once
- **AND** a receipt that the core still commits can stand beside Python's, and no reply leaves without one

#### Scenario: An engine of another release is installed

- **WHEN** the engine beside the service has another release than the service
- **THEN** the core serves and compares nothing, and the status names the reason

#### Scenario: The command goes back to Python

- **WHEN** the switch goes from `on` to `off` and the service restarts
- **THEN** Python answers every request, and the store needs no step for it

### Requirement: A read stands once in the record of use

The core SHALL leave no record of use for a request that Python answers, unless its reply left in time and did not arrive whole. A core that ends SHALL first hand over the records of use of the replies that have left, within the time that its end may take. One that dies MAY leave its last reply without a record.

#### Scenario: The core wakes up after Python answered

- **WHEN** the core's process stood still, and gets or finishes a request after the wait for it has ended
- **THEN** its reply goes to nobody, and the read stands once in the record of use

#### Scenario: The core ends beside a busy Python

- **WHEN** the core ends while Python has not yet taken the records of use of replies that have left
- **THEN** the core waits for Python to take them, within a fixed bound, and then ends

### Requirement: A wait for the core never costs more than it saves

Each read command SHALL bound the engine wait. At home the shadow status SHALL compare actual wait with projected wait at several engine bounds, including Python after a late engine. These times SHALL show that the active bound fits. Unsupported requests SHALL go directly to Python.

#### Scenario: The core is slower than the bound at home

- **GIVEN** a service outside a hosted cell
- **WHEN** the shadow measures a search that takes the core longer than a bound
- **THEN** the status counts that bound, the wait for a silent core and Python's own time for this search

#### Scenario: The bound of a command fits

- **WHEN** the shadow has measured a command with the running release
- **THEN** its bound fits only when the 95th percentile at that bound is under one second and not above Python's own
- **AND** the median at that bound is not above Python's own
- **AND** a command whose bound does not fit stays in shadow

#### Scenario: A search that only Python can answer

- **WHEN** the owner asks for a deep search with its graph neighbourhood while searches are `on`
- **THEN** Python gets the request without a place in the core's queue and without a question to the core

### Requirement: The release of every page that a search names is decided

The core SHALL name each page and file that a search reply shows, a hit or beside one. The release step SHALL decide each of them before the reply leaves. When one of them may not leave, or a hit is not named, Python SHALL serve the request whole. The values of a dataset SHALL leave only when the whole file may. A search that finds nothing SHALL leave too. The receipts of a search SHALL be the ones that Python's own reply would write.

#### Scenario: A page beside a hit is closed

- **WHEN** the owner may see a hit, and not the page whose link led to it
- **THEN** no part of the core's reply leaves, and Python answers

#### Scenario: A link in an excerpt shows the title of a closed page

- **WHEN** a hit may leave, and an excerpt of it shows a link by the title of a page that may not
- **THEN** no part of the core's reply leaves, and Python answers

#### Scenario: Only an excerpt of a dataset may leave

- **WHEN** a search finds a value in a file of which the caller may see an excerpt only
- **THEN** the value does not leave

### Requirement: A search that Python cut short is no measure of the core

When Python tells its caller that a search is incomplete, the shadow SHALL count that search as not compared, by a reason of its own. What both replies say of a hit that both hold SHALL still be compared. A recall that Python cut short SHALL count as not compared when the two replies differ, unless the core states the same gap of its own reply. A difference in what a caller may see SHALL count in every case.

#### Scenario: The service has just started

- **WHEN** Python answers a search before its index is ready, and says so, and the core finds more
- **THEN** the search counts as not compared, and neither as equal nor as different

#### Scenario: Python ran out of time during a recall

- **WHEN** Python cut a recall short because its time was over or a part of its search failed, and the core names a lead that Python's reply lacks
- **THEN** the recall counts as not compared
- **AND** an equal reply counts as equal

#### Scenario: A recall that was cut short beside a page that is closed

- **WHEN** Python cut a recall short, and the core's reply shows a page or a line that Python's release or the release step kept back
- **THEN** the recall counts as a difference in what a caller may see

#### Scenario: A hit that both found has another status

- **WHEN** Python cut its search short, and the core gives another status for a hit that both replies hold
- **THEN** the search counts as different

#### Scenario: Only one reply says that a page has a successor

- **WHEN** Python cut its search short, and only one of the two replies names the successor of a hit that both hold
- **THEN** the search counts as different

### Requirement: A core that is late again and again rests

While a read command is `on`, repeated deadlines SHALL begin a rest of that command, by the same rule as in shadow. A command whose caller stops asking after slow answers MAY rest after its first deadline, for a shorter time. During the rest Python SHALL answer the command's reads without a wait for the core, and the status SHALL name the rest and its end. After the rest one read SHALL try the core while Python answers all others. That read's end SHALL decide whether the next rest begins.

#### Scenario: An engine is out of time

- **WHEN** three reads of a command in a row get no answer of the core in time
- **THEN** Python answers the next reads of that command at once, and the status counts them and names the end of the rest
- **AND** the reads of another command still go to the core

#### Scenario: The engine is quick again

- **WHEN** the rest is over and the read that tries the core gets its answer in time
- **THEN** the core serves the command's reads again, without a restart or a setting

### Requirement: A shadowed read costs its caller nothing

While a read command is in shadow, Python SHALL answer every request as if the core did not run. The core SHALL work on a copy, and the caller MUST NOT wait for it. The core MUST NOT write a receipt or any other record of a read that Python has recorded. What the shadow keeps MUST stay in the vault's private state and MUST NOT hold a value from a reply. After repeated deadlines, or under memory pressure, the shadow SHALL rest and count the reads that it left out.

#### Scenario: The core hangs during a shadow

- **WHEN** the core stops answering while a command is in shadow
- **THEN** each caller gets Python's reply without a wait for the core
- **AND** the shadow rests, and its count names the reads that it left out

#### Scenario: The core's process ends during a shadow

- **WHEN** the process that holds the shadow ends, or its worker is too busy to renew its lease
- **THEN** each caller gets Python's reply without a wait for a new process
- **AND** the status counts the restart by its reason, and the reads that no process saw

### Requirement: A command that is switched off costs nothing

The switch of each command SHALL be `off` by default. With that default, the service SHALL NOT start a process of the core, SHALL NOT copy a request, and SHALL NOT write a file that only the core or its shadow uses.

#### Scenario: A new release runs with the defaults

- **WHEN** a release that contains the core starts with no setting for it
- **THEN** the service runs the same processes and writes the same files as without the core

### Requirement: Either implementation can open the store until retirement

Until Python's core paths retire, both implementations SHALL read and write the same schema version, vault files and sidecars. A release that changes the core's writer SHALL first prove that Python can take the store over: the receipt chain verifies, the integrity check passes, and Python serves the next write. A schema migration that only the core performs SHALL NOT ship before retirement has an explicit approval.

#### Scenario: A write command goes back to Python

- **WHEN** the switch of a write command goes from `on` to `off`
- **THEN** Python serves the next write without a store migration
- **AND** it rebuilds the derived rows of every page that the core wrote since the switch

#### Scenario: A migration arrives before retirement

- **WHEN** a release contains a schema migration that Python cannot perform or read, and retirement has no approval
- **THEN** the release does not ship

### Requirement: A setting brings Python back until retirement

Until Python's core paths retire, a setting SHALL bring back Python's implementation of every command. Once the core is the listener, a setting SHALL also bring back Python's listener and its release filter.

#### Scenario: The core is the listener and a fault shows

- **WHEN** the core is the listener, retirement has no approval, and the setting goes back to Python
- **THEN** Python's listener takes the requests after a restart, and its filter checks every reply

### Requirement: Each release fetches the core of its own version

On a platform that has a build, every install and every upgrade SHALL put the core of exactly its own release into that release's folder, without a build. It SHALL take only a package that the index names as published by this repository's release workflow, with the hash that the index gives. The core SHALL name the same release before the service can find it. The step SHALL start nothing and SHALL change no setting.

#### Scenario: The core cannot be fetched

- **WHEN** the index does not answer, or has no core of this release for this processor
- **THEN** the install or the upgrade ends as it would without this step
- **AND** Python serves every command, and the status names the reason

#### Scenario: Somebody else published the package

- **WHEN** the index names another publisher for the core of this release, or none
- **THEN** the release gets no core, and the status names that reason

#### Scenario: The core names another release

- **WHEN** the fetched program does not start, or names another release than the service
- **THEN** the service never finds it, and the status names that reason

### Requirement: A failed fetch costs no core that works

A core that is there SHALL stay until another one can take its place, unless it names another release. In one environment one fetch SHALL run at a time, and it SHALL delete no file of another one.

#### Scenario: A core that is there does not say its version

- **WHEN** the step runs again, the core that is there does not answer in time, and the index does not answer either
- **THEN** that core stays in its place

#### Scenario: Two fetches at once

- **WHEN** an upgrade and a run by hand fetch the core of the same release at the same time
- **THEN** the second one waits for the first and keeps what it brought

### Requirement: A core that comes after the upgrade starts by itself

While the owner's settings let a core run and the release has none, the service SHALL try to fetch it again, a bounded number of times. It SHALL start the core as soon as it is there, without a restart.

#### Scenario: The core's package comes after the upgrade

- **WHEN** a release is installed before the index has its core, and the owner's settings let a core run
- **THEN** Python serves every command until the service has fetched the core, and then the core starts
- **AND** nobody restarts the service or runs a command for that

### Requirement: No release and no install depends on the core's package

The core's program SHALL ship in a package of its own, at the version of the main package. A build or a publication of that package that fails SHALL NOT delay or fail the main package, the images or the registry entry. No install or upgrade SHALL need it. The service SHALL run only the program in the folder of its own release, and SHALL import nothing from that folder. A later publication for the same release SHALL use the wheels that the first one built.

#### Scenario: A release has no core beside it

- **WHEN** an install or an upgrade finishes without the core of its release
- **THEN** Python serves every command, and the status says that the core is absent and why
- **AND** the service does not use the core of an earlier release

#### Scenario: The index refuses the first upload

- **WHEN** a publication runs again for a release whose wheels were built but not accepted
- **THEN** it uploads the wheels of the first build

#### Scenario: The index holds other bytes

- **WHEN** the index holds a file of the package at the release's version, and it is not the GitHub release's copy
- **THEN** the release run fails and names the file
- **AND** the main package still goes out

### Requirement: A Cloud cell can use the engine inside its serving container

The Cloud image SHALL include the matching native binary and licence notices. A serving store cell with
`EVERMATTER_CLOUD_READ_ENGINE=on` SHALL supervise the child offline, within the cell's resource and filesystem limits.
The HTTP worker SHALL retain authentication, the writer lease, the terminal filter and the receipt.

#### Scenario: A running child fails

- **WHEN** the installed engine exits or stops answering
- **THEN** readiness says that the engine is not attached and why, the worker restarts it and Python answers reads
- **AND** a worker able to read and save stays ready during recovery
- **AND** a normal stop ends both processes and drains saves within the pod's termination grace period

#### Scenario: A setting has no effect

- **WHEN** a setting names the engine or one of its commands, and the engine does not run
- **THEN** the readiness reply names the reason and the mode that each command has
- **AND** a read that the engine did not finish leaves its reason in the call ledger, without a word of the request

#### Scenario: A cell returns to Python

- **WHEN** a cell starts with the setting absent, off or unrecognised, or the image lacks the binary
- **THEN** Python serves the same store without a child, a download or a readiness dependency on the engine
- **AND** the cell setting alone has no effect outside Cloud

### Requirement: A Cloud cell offers the engine only an owner's reads

The worker SHALL offer only unrestricted, gateway-proved owner page reads and record queries over MCP.
Each command SHALL default to off and select shadow or on independently with its read door switch.
Only on SHALL permit a native reply. The process switch alone SHALL leave all answers to Python.
Search, recall, writes and unsupported requests SHALL stay in Python.

#### Scenario: An assistant reads after a save

- **WHEN** a signed request queries a collection with a pending write from that login
- **THEN** the worker checks its own queue and releases no native reply missing the write
- **AND** it rechecks the verified login, access and writer generation before committing a native read receipt

#### Scenario: The cell refuses a login

- **WHEN** the worker refuses the presented credentials
- **THEN** the request reaches neither the engine nor a fallback command

#### Scenario: A large vault has just started

- **WHEN** the worker prepares a large vault after a start and an offered read arrives
- **THEN** the preparation gives way to the read, as it does for a command that Python serves
