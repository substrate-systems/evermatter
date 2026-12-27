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

### Requirement: A page that only decides a reply is released by the governance

The core SHALL name a record of each page and collection that its reply shows or gives a number for, and the door SHALL decide each again before it leaves. A page that only decided the reply needs no record. For it the door SHALL take the digest of the vault's governance when the call begins and compare it at the release. If it changed, Python SHALL serve the request. Until the policy kernel is in the core, no caller from whom anything may be withheld SHALL get a reply that the core computed.

#### Scenario: A page that is only counted is withheld during the read

- **GIVEN** a page that the reply does not list: the core counts it, it took a place in a ranking, or a chain did not reach it
- **WHEN** a rule that withholds this page lands after the core read it and before the reply leaves
- **THEN** the door does not release the reply, and Python serves the request under the new rule

#### Scenario: A caller with rules

- **WHEN** a caller from whom a rule, a ceiling or an ended session may withhold a page asks for a read, a search, a recall or a lookup
- **THEN** Python serves the request, and the caller gets nothing that the core computed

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

### Requirement: A service switches on its own evidence

The switch of a read SHALL belong to one service, and the switch of a save to the machine whose config file holds it. Each SHALL rest on evidence of that place. A release SHALL ship a read `off` until a service has served it with `on` for seven days, over one upgrade, with at least 1,000 comparisons and without a difference that forbids the switch. A later release SHALL ship it `on`, and SHALL keep the position that a service has set itself.

#### Scenario: The evidence comes from another service

- **WHEN** one service has all three results for a command, and another service has none
- **THEN** only the first may switch, and the default of the next release stays `off`

#### Scenario: A command is proven for everybody

- **WHEN** a service has served a read for seven days, over one upgrade, with 1,000 comparisons, and no difference forbade the switch
- **THEN** the next release ships that read `on`, and its notes name the undo
- **AND** a service that has set the switch to `off` keeps it `off`

### Requirement: A release ships a save on only after a recorded decision

A release SHALL ship a save `off` until the maintainers record a decision that names the command, its number of saves by the core, its complete audits and its unexplained differences, which are none. A release that ships a save `on` SHALL ship the audit `on`. Every command that a release keeps `off` or in Python SHALL have a named harm and a date in `core-scope.md`.

#### Scenario: Nobody used a save in the week

- **WHEN** a save was `on` for seven days, the core made none of the command's saves, and no audit reported a difference
- **THEN** the command is not proven, and the release keeps it `off`

### Requirement: A save command switches on after real requests of its own

Before a save command switches to `on`, at least 50 real requests of that command SHALL run through both programs on a private copy of a real store without an unexplained difference. Invented requests, requests of another command and requests that the core handed back SHALL NOT count. The withdrawal drill and the audit's rule for the text SHALL cover the command, two blind reviews SHALL approve it, and a backup of the vault and its state SHALL exist.

#### Scenario: Fifty requests of another command

- **WHEN** fifty real observations were equal and no real note was replaced
- **THEN** the replacement of a note does not switch on

### Requirement: The core takes only operations that a real request proved

Each operation of a save command that the core accepts SHALL have at least one real request that was equal. The core SHALL hand every other operation back to Python by name.

#### Scenario: Only one operation of a command was seen

- **WHEN** fifty real edits all appended text, and the core also accepts the replacement of a section
- **THEN** the core hands a replacement back to Python until a real one was equal

### Requirement: The status says how many saves the core made

`evermatter status` SHALL show for each open save command its switch, how many saves each program made, why the core handed the others back, and the time that this added. A command of which the core made less than half SHALL NOT count as proven.

#### Scenario: The core hands most saves of a command back

- **WHEN** Python made more of a command's saves than the core
- **THEN** the plain status shows both numbers and the reasons with their counts
- **AND** no saved result differs by which program made it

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
- **AND** the status and the log name the command, the class and the time, and nothing of a reply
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

A command that went back to Python, for a confirmed difference or by the owner, SHALL stay there until the release ends or the owner clears it. In the next release Python SHALL still answer it, although its switch says `on`, and the core SHALL answer copies of its reads to compare. The core SHALL serve it again once that release's comparisons hold no reason that forbids a switch and no undecided `governance` difference, or once the owner clears it. A restart of the door SHALL NOT bring it back.

#### Scenario: The door starts again

- **WHEN** Python answers a command because of a confirmed difference, and the core's door ends and starts again in the same release
- **THEN** Python still answers that command, and the status still names the class and the time

#### Scenario: The next release starts

- **WHEN** Python answers a command because of a confirmed difference, and another release starts whose switch for that command says `on`
- **THEN** Python still answers that command, and the core's replies to copies of its reads are compared
- **AND** the status names the release that gave the command back, and each reason that still forbids a switch

#### Scenario: The next release proves itself

- **WHEN** the comparisons of the next release hold no reason that forbids a switch any more, and no undecided `governance` difference
- **THEN** the core serves the command again, also after the core's door starts again, and its replies are compared as before

#### Scenario: The owner brings the command back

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
- **AND** the status says that the owner asked for it, and since when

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

#### Scenario: Many reads could not be compared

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

The store of the comparisons SHALL keep of a turn, of a conversation and of the people or speakers that a search names only the length, never the text or a digest. That SHALL hold for every argument with such a name, and for every filter and condition on a field with such a name. The words of a query, SQL among them, stay as the caller sent them. It SHALL NOT keep the key of an authorization session. What else it keeps of a request SHALL first pass the shared egress scrubber.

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

Each read command SHALL have its own bound on the wait for the core. The shadow's status SHALL give, for several bounds, how long callers would have waited with the command `on`, with Python's own answer after a late core included, next to how long they did wait. These times SHALL show that the bound of a command that is `on` fits. A request of a form that the core is known to refuse SHALL go to Python before anything waits for the core.

#### Scenario: The core is slower than the bound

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

### Requirement: A release names the saves that can switch

A release SHALL name each save command that a service can switch on. Every other save command that the core has SHALL stay in Python, whatever the environment, the configuration file or a grouped tool that also carries a named command says. The status SHALL say which commands those are.

#### Scenario: A setting asks for a command that the release does not name

- **WHEN** a setting says `on` for a save command that the release does not name
- **THEN** Python makes the saves of that command
- **AND** the status shows the command as `off` with the reason `not_open`

#### Scenario: A setting asks for one of several commands that the release names

- **WHEN** a setting says `on` for one save command
- **THEN** only the saves of that command go to the core, also where a grouped tool carries it together with others
- **AND** the owner's withdrawal without a command keeps the saves of every command in Python from the next save on

### Requirement: A command that is switched off costs nothing

The switch of a command SHALL be `off` by default until the command is proven for everybody. While every switch is `off`, the service SHALL NOT start a process of the core, SHALL NOT copy a request, and SHALL NOT write a file that only the core or its shadow uses.

#### Scenario: A new release runs with the defaults

- **WHEN** a release that ships every command `off` starts with no setting for the core
- **THEN** the service runs the same processes and writes the same files as without the core

### Requirement: The core proves a row's history before it commits

Before the core commits a save of a collection's row, it SHALL derive the new event, its receipt and their links again from the stored rows, by the rules of Python's verifier and without the code that wrote them. It SHALL move the collection's verified mark only then. When the two differ, the save SHALL leave nothing and Python SHALL serve it.

The core proves the new event and its links to the last one. It does not read the older events again.

#### Scenario: A fault in the writer gives a history that Python would refuse

- **WHEN** the core's transaction holds a row that its event does not cover, or a link that does not follow the last event
- **THEN** the transaction rolls back and Python serves the call
- **AND** Python's verifier still accepts a history that it accepted before the call

#### Scenario: An older event of the collection is damaged

- **WHEN** an event before the collection's last one no longer covers its row, and the core saves another row of the collection
- **THEN** the core can still save, where a Python that has just started refuses the collection
- **AND** the next daily audit reports the collection's history as a difference

### Requirement: What the core's proof shares with its writer is compared with Python

The core's proof of a new event MAY share with the code that wrote the event the decoder of a stored row with its memo, the JSON text, the hash function and the Unicode tables. A fault in one of these is in both results, so the comparison with Python SHALL cover each of them.

#### Scenario: The worker's Python does not know a character

- **WHEN** a row to save holds a character that the Unicode version of the worker's Python does not have
- **THEN** the core gives the call back before it writes anything

### Requirement: The core saves only where Python's writer would

The core SHALL refuse a save, with nothing written, in each state of the store where Python's writer refuses every save: another store, instance or schema than the granted one, a store that is not in use for the pages, a diverged replica, a view that another copy of the store wrote, collections that the owner rolled back, and a create, migration or export that still owns the store. A test SHALL set each such row, ask both writers, and fail when Python asks for a row that the core does not know.

#### Scenario: A replica diverged before the commit

- **WHEN** the store is marked as diverged between the core's plan and its commit
- **THEN** the core's save leaves nothing
- **AND** Python refuses the call with its own reason

#### Scenario: Python gets a new reason to refuse every save

- **WHEN** a release adds a row to the store by which Python's writer refuses every save, and the core does not look for it
- **THEN** the test of the two writers fails

### Requirement: The core hands back a collection with an option that it does not know

The core SHALL hand back every save of a collection whose stored header has an option that the core does not know, also when the save names nothing that the option is about.

#### Scenario: A reference has an option that the core does not know

- **WHEN** a field's `references` has an option beside `collection` and `key`, and a save gives that field no value
- **THEN** the core hands the save back with nothing written, and Python answers

### Requirement: The core commits only a plan that holds at its commit

When another commit changed the store after the core planned a save, the core SHALL plan the save once more inside the write boundary and commit that plan, or hand the save back to Python before it writes anything. This SHALL hold for every input of the plan: the page itself, a page that a link leads to or could lead to, the index pages, the log, the registries and the access rules. The core SHALL hand the save back when a registry or the access rules changed, because Python reads those for it.

#### Scenario: A linked page appears before the commit

- **WHEN** another writer commits a page between the core's plan and its commit, and a link in the save now leads to that page
- **THEN** the stored text and the reply are the ones that Python would give after that commit

#### Scenario: A registry changes before the commit

- **WHEN** another writer commits a registry of the vault between the core's plan and its commit
- **THEN** the core writes nothing, and Python serves the save under the new registry
- **AND** the core serves the next save under the new registry

#### Scenario: No time is left for a second plan

- **WHEN** the store changed and the second plan does not finish within the time that the write boundary allows
- **THEN** the core writes nothing, and Python serves the save

### Requirement: Counts in the index pages come from the stored pages

A save that the core serves SHALL leave in the index pages the counts that Python would write there, worked out from the stored pages. The core MUST NOT advance a count that does not match the stored pages at the commit. When a count that the core does not work out itself does not match them, Python SHALL serve the save.

#### Scenario: An index page was behind

- **WHEN** a source was stored without its row in the index, and the core then saves another source
- **THEN** the index shows both

#### Scenario: Another writer added a note that no index page counts yet

- **WHEN** the core has planned a new note, and another writer commits a note before the core's commit
- **THEN** the core writes nothing, and Python's save counts both

### Requirement: A core's save rests on the lease and the policy of its commit

When a coordinator gives the service its write lease, or when a save rests on a governance policy, the core SHALL ask the service inside the transaction, right before the commit, whether it still holds the lease and which policy stands. Without an answer that confirms both within the transaction's time limit, the save SHALL leave nothing. A lease SHALL run out on a clock that counts the time during which the machine sleeps.

#### Scenario: Another machine took the lease over

- **WHEN** the coordinator gives the lease to another machine while the core holds a transaction open
- **THEN** the core's save leaves nothing

#### Scenario: The policy changed after the call was planned

- **WHEN** the policy that released the collection to the caller changes before the commit
- **THEN** the core's save leaves nothing and Python decides the call under the new policy

#### Scenario: The policy changed after a save of a page was planned

- **WHEN** the owner changes the governance policy between the core's plan of a page and its commit
- **THEN** the core's save leaves nothing and Python makes it once
- **AND** the core serves the next saves under the new policy

### Requirement: Python places the files of a core's save

The core SHALL NOT write, move or remove a file in the vault. It SHALL stage the files it prepares outside the vault's content and name those moves in the question before commit. The service SHALL confirm the lease and policy first and place the files without replacing any file. Within the question's time limit, the service SHALL report whether all, some or none of the moves stand. The core SHALL then check its lease, gate and time again.

#### Scenario: Another file has the name

- **WHEN** a file is under the new name already, in the same or in other letters
- **THEN** it stays as it is and the core's save leaves nothing

#### Scenario: A delete creates a bin side file

- **WHEN** Python prepares a bin side file for a delete that the core commits
- **THEN** the core records the move without a placing question
- **AND** Python gives the side file its final name after commit

#### Scenario: Another writer takes the planned bin slot

- **WHEN** another writer takes the bin slot that Python prepared the side file for
- **THEN** the core leaves the store as it found it and Python chooses a fresh slot for the delete

### Requirement: Python takes back the files of a save that did not commit

The core SHALL journal each staged file's path, hash and file number. A save that does not commit after a file may have its name SHALL count as unsettled, not as refused. Python SHALL take its files back in the transaction that cancels the save's token, each only while it is the staged file and no row names it. While a file cannot be looked at, the token SHALL stay open.

#### Scenario: The core dies after its file was placed

- **WHEN** the core ends between the placing of a file and its commit, and the client sends the save again
- **THEN** Python takes the file back and saves the call once, with the file under the same name

#### Scenario: The answer comes too late

- **WHEN** the service places a file and the transaction's time limit passes before the commit
- **THEN** the store has no row of the save, and the file goes when the token is settled

#### Scenario: A person changed the file before it was taken back

- **WHEN** a person edits or replaces a placed file before Python cancels the token of its save
- **THEN** the person's file stays

#### Scenario: The file cannot be opened while the token is settled

- **WHEN** the system refuses to open a placed file or its folder for a passing reason
- **THEN** the token is not cancelled, and a later settling takes the file back

### Requirement: Python audits what the core wrote

While the core serves a write command on an owner's machine, the service SHALL be able to audit the core's saves once a day, outside every request. The audit SHALL compare each saved page's stored bytes with the ones that its save committed, derive the rows of a sample of those pages again with Python, and verify the receipt chain since the last audit. It SHALL work on a private copy of the store and change nothing.

#### Scenario: The core planned a text that Python would not

- **WHEN** a save committed a link to another page than Python would choose, or a wrong count, its rows follow from that text, and no other line changed
- **THEN** the audit reports no difference, because it does not plan a save again, and the conformance run is what finds it

#### Scenario: The core stored a wrong derived row

- **WHEN** a page that the core saved has a derived row that differs from the one Python derives from the same bytes
- **THEN** the status reports a difference for the command that saved the page, with the class of the row
- **AND** the store and the vault stay as they were

### Requirement: The audit judges the text of a core's save

The audit SHALL judge what a save did against its request, for each kind of save that has an exact rule (design D12), and SHALL count every other save as unchecked, by reason. No rule SHALL report a save that Python would have made the same way. The rules SHALL be run over the conformance cases before a release opens a command.

#### Scenario: A save lost a line

- **WHEN** an observation by the core dropped another line of the note, and was reported as saved
- **THEN** the next audit reports a difference in the text for that command

#### Scenario: A save lost a value

- **WHEN** a row that the core saved lacks a value of its request
- **THEN** the next audit reports a difference for that command

#### Scenario: A right save renews the header

- **WHEN** a save by the core changed the header and the log as Python does, and its body follows from the request
- **THEN** the audit reports no difference

### Requirement: The audit verifies the history of the collections that the core saved to

For each collection that the core saved a row of since the last audit, the audit SHALL verify the whole history with Python's own verifier, and compare the reply to each of those saves with the stored version. A save whose history or reply does not hold counts as a difference.

#### Scenario: An event does not cover its row

- **WHEN** Python's verifier refuses the history of a collection that the core saved a row of
- **THEN** the status reports a difference for the command that saved the row

### Requirement: The audit stays within its share

The audit SHALL be off by default until a release ships a save `on`, and SHALL NOT run on a hosted cell. It SHALL have a bound on its time, its memory and its pages, and it SHALL end when the service runs short of memory.

#### Scenario: Memory runs short during an audit

- **WHEN** the machine runs short of memory while an audit runs
- **THEN** the audit ends within seconds and its copy of the store is removed
- **AND** the status says why it ended and does not call the saves equal

### Requirement: The audit says what it could not check

The service's status SHALL report the pages checked, the differences by class and the pages that could not be checked, by reason. A page that could not be checked MUST NOT count as equal. A difference SHALL name the command that made the save, and the status MUST NOT name a page or show its text. The audit SHALL compare every column of a page's stored rows that Python can make again from the page's bytes and the store's trail, and the status SHALL name each other column as not compared.

#### Scenario: A page changed after the core saved it

- **WHEN** Python saved the page again before the audit
- **THEN** the audit counts the page as unchecked, with the reason

#### Scenario: Python makes a save that the core could not finish

- **WHEN** the core wrote its journal, its commit failed, and Python then made the save
- **THEN** the audit counts the save as Python's, and not as one whose result is missing

#### Scenario: The core stored other header fields than the page has

- **WHEN** the core saved the right bytes of a page, and beside them header fields that these bytes do not give
- **THEN** the status reports a difference for the command that saved the page

#### Scenario: A value that nothing in the store gives again

- **WHEN** a save stored its reason, or a time, and no text and no other row says what it should be
- **THEN** the status names that column as not compared, and a page that is equal in all others counts as equal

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

### Requirement: A save opening records where both writers stand

Before the core can first save, the service SHALL durably record the latest store audit number and the latest collection transaction from one snapshot. The store SHALL keep one such record for all commands that the core saves, until the opening ends.

#### Scenario: Another save is offered to the core

- **GIVEN** an opening that already has a record
- **WHEN** the service offers another save, for the same command or for another one
- **THEN** it retains the original audit and collection watermarks

### Requirement: Python rebuilds the interval of a withdrawn save command

When the owner or a release withdraws a command, or a setting keeps the service's engine off, Python SHALL serve the next save and rebuild all derived rows for pages and collection rows saved during that opening by either writer. An engine that is only down SHALL NOT end the opening. A difference that a check finds SHALL be reported and SHALL NOT withdraw a command by itself. The service SHALL resume the rebuild after restart and show its completion in status.

#### Scenario: A worker stops half way through a withdrawal

- **WHEN** the service starts with a partly rebuilt interval
- **THEN** Python serves new saves and resumes the rebuild
- **AND** all affected derived rows reflect the latest committed saves when status shows completion

#### Scenario: The histories do not name what the core wrote

- **WHEN** the store was replaced during the opening
- **THEN** the rebuild derives every page and row of the store
- **AND** a command can open again after it

### Requirement: The rebuild reaches the pages that name a saved page

The rebuild SHALL also derive again each page that links to a page of the interval or names it, whether or not that page's title changed.

#### Scenario: A page links to a note that the core made

- **WHEN** the core made a note during the opening, and another page links to it
- **THEN** the rebuild derives the rows of both pages

### Requirement: The owner can get back the text that a save replaced

A save by the core SHALL keep the earlier text of the note in the note's own history, as a save by Python does, and the owner SHALL be able to write it again with an ordinary edit, before and after a withdrawal.

#### Scenario: A core save spoiled a note

- **WHEN** the owner withdraws the saves and reverts the note to its revision from before that save
- **THEN** the note reads as it did before that save

### Requirement: The core's private copies of earlier text end

An outcome and a journal of a save SHALL stay for at least seven days, and the service SHALL remove each one that is older than 30 days, whether or not the core still saves.

#### Scenario: The owner withdrew the saves

- **WHEN** no save by the core followed for 30 days
- **THEN** no journal of its saves is left

### Requirement: A switch that is turned off stays off

A command that changes the shared config file SHALL read, change and write it under one lock, so that no other writer brings an earlier switch back. `evermatter save-core off` SHALL read the file again and report the position that it holds.

#### Scenario: Two programs write the config file at once

- **WHEN** the service saves another setting while the owner turns a save command off
- **THEN** the file holds both changes

### Requirement: A rebuild ends and names what it leaves out

A rebuild SHALL end, or its status SHALL name the error that stops it. What cannot be derived SHALL be left out by name and SHALL NOT hold back other pages, rows or new saves. No command SHALL go to the core while a rebuild runs. During that time a recall and a read of records or plans SHALL tell the reader that some results may be out of date.

#### Scenario: One collection no longer parses

- **WHEN** the rebuild reaches a collection whose manifest does not parse
- **THEN** the status names the collection and the reason
- **AND** the rebuild repairs everything else and ends

### Requirement: The withdrawal drill proves that the way back works

Before opening a save command, the release SHALL pass a drill with commit interruptions, a lost reply, a late failure, concurrent repeats, restart and withdrawal during a save. Python SHALL save within five seconds of withdrawal. Saves and reminders SHALL survive. The rebuilt derived state SHALL equal the Python-only twin.

#### Scenario: Each writer loses its reply after committing

- **WHEN** the client repeats the same save after withdrawal
- **THEN** it finds exactly one committed save and its reminder remains available
- **AND** the rebuilt state agrees with the Python-only twin

### Requirement: The withdrawal drill covers each command and each table

The drill SHALL take back at least one save of each command that the release opens. For every derived table, and for a page that links to a saved one, the drill or a unit test SHALL plant a fault and show that the rebuild repairs it.

#### Scenario: The core left a wrong row for a page that links to the saved one

- **WHEN** the core creates a note and stores a wrong link row for another page that names it, and the owner then withdraws the command
- **THEN** the row of the other page is right when the status shows completion
