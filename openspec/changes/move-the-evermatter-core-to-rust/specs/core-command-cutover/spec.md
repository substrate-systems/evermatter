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

### Requirement: A read command switches on after a shadow in its service

A read command SHALL switch only when all of this holds for the release that will serve:
1. *Corpus.* Every corpus case that the core answers is equal. The baseline names every other case and may only shrink.
2. *Shadow.* The command has run in shadow in the service itself, and at least one request of a caller was compared in full. No blocking difference stands, and the command's bound fits.
3. *Way back.* Samples and withdrawal work for the command, and a person has read the counts.

#### Scenario: The corpus alone is equal

- **WHEN** every case of the corpus is equal, and the command never ran in shadow in the service
- **THEN** the command does not switch

#### Scenario: One reply differs in a row

- **WHEN** the shadow found one reply with another row, and nobody has explained it
- **THEN** the command does not switch

### Requirement: Small evidence is a warning

The status SHALL show how many full comparisons and how many different requests there were. A repeat at the same state SHALL count once. Each of these SHALL be a warning for a person to weigh, and no refusal:
- fewer than 1,000 full comparisons or 100 different requests among them
- less than 99.9% equal among the full comparisons and all differences
- more than one in ten of the core's answers without a full comparison.

#### Scenario: A few hundred equal comparisons

- **GIVEN** a shadow with 300 full comparisons, all equal
- **WHEN** a person has read the counts and the reasons for the replies without a full comparison
- **THEN** the command may switch, and the status goes on warning that the evidence is small

#### Scenario: Many reads could not be compared

- **WHEN** the core answered 100 reads, and 11 of them could not be compared because the store moved or what they leave to record is unknown
- **THEN** the status names that as a warning, with the count by reason, and a person reads the reasons before the switch
- **AND** none of the 11 counts as equal

### Requirement: A service switches on its own evidence

A switch SHALL belong to one service and rest on what that service compared. A default of `on` for every service SHALL need a decision that this change records. A blocking difference that a shadow or a sample found SHALL forbid the switch, in later releases too, until it is explained and repaired, or shown by name not to be the core's.

#### Scenario: An upgrade hides a difference

- **GIVEN** a blocking difference that the shadow on the service found, and that nobody has explained
- **WHEN** another release starts and its counts begin at zero
- **THEN** the difference still forbids the switch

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

A command that went back to Python, by itself or by the owner, SHALL stay there until the release ends or the owner clears it. In the next release Python SHALL still answer it, although its switch says `on`, and the core SHALL answer copies of its reads to compare. The core SHALL serve it again once `blocks_a_switch` of that release is empty, its warnings included, and no `governance` difference is undecided, or once the owner clears it. A restart of the door SHALL NOT bring it back.

#### Scenario: The door starts again

- **WHEN** Python answers a command because of a confirmed difference, and the core's door ends and starts again in the same release
- **THEN** Python still answers that command, and the status still names the class and the time

#### Scenario: The next release starts

- **WHEN** Python answers a command because of a confirmed difference, and another release starts whose switch for that command says `on`
- **THEN** Python still answers that command, and the core's replies to copies of its reads are compared
- **AND** the status names the release that gave the command back, and each reason that still forbids a switch

#### Scenario: The next release proves itself

- **WHEN** the comparisons of the next release hold no reason that forbids a switch any more, no warning, and no undecided `governance` difference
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

The shadow's status SHALL name every reason that forbids a command's switch, apart for the running release, which decides: a difference in what a caller may see, in what a reply says or in what it tells of a failed save, and any class that the repository does not explain.

#### Scenario: Every reply says something else

- **WHEN** the core's replies hold another body, row, total or order than Python's
- **THEN** the status names that difference as a reason that forbids the switch

#### Scenario: Little was compared yet

- **WHEN** a command has fewer than 1,000 full comparisons, and none of them differs
- **THEN** the status names the small evidence as a warning
- **AND** without a single full comparison the command does not switch

#### Scenario: One reply is silent about a failed save

- **WHEN** Python's reply tells the caller that a save failed, the core's reply does not, and both do so again when they are asked once more
- **THEN** the status names that difference as a reason that forbids the switch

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

The shadow SHALL compare released inputs and verify fitted outputs before it attributes a difference to size. It SHALL preserve the order and fields of retained entries and compare unrelated warnings. What is added to a reply after its fit SHALL be compared by itself. A worker without a current table of titles SHALL judge no recall: the pair SHALL wait for one worker read with that table at the same store, except for what the caller may not see.

#### Scenario: An omission label covers a changed row

- **WHEN** a reply declares an omitted block but changes a value in a row that both replies retain
- **THEN** the judge counts a difference

#### Scenario: A wrong recall meets a worker without titles

- **WHEN** the core's recall is wrong and the worker had no table of titles
- **THEN** the pair waits, and the core's reply counts as different when a worker with that table has answered

#### Scenario: A worker stays without titles

- **WHEN** the second worker read has no table of titles either
- **THEN** the recall counts as not compared, by that reason

#### Scenario: Two fits followed the same inputs

- **WHEN** the same released packet fits differently because the save notices need different room
- **THEN** the judge verifies both fit outputs and compares the save notices by their own rule

#### Scenario: Two equal recalls were cut in different seconds

- **WHEN** two cut recalls are equal but for the ID of each receipt and the time of each read
- **THEN** the pair counts as equal, also when their marks differ in the same two points

#### Scenario: A save fails between two cut recalls

- **WHEN** two cut recalls of one input differ only in what they tell of unsettled saves
- **THEN** the judge compares the fitted replies without it, and the saves by their own rule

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

The door SHALL check each page or unit that a search or recall shows, with its identity, revision and required level, before any exception, and SHALL hand back a reply without that proof. A stored page that only a reference, a link or a cell names needs no record, but the door SHALL decide on it. A bare path in running text, and a name of no stored page, get no decision.

#### Scenario: The reply names a project without a page

- **GIVEN** Python still serves an earlier map
- **WHEN** only the core's reply names a project, and its entry shows no path
- **THEN** the pair waits for Python's second answer

#### Scenario: The release step did not let the page go

- **GIVEN** Python still serves an earlier map
- **WHEN** the core's reply names a page that the release step did not let go
- **THEN** the pair counts at once as a difference in what a caller may see

#### Scenario: A row names a page that the caller may not see

- **WHEN** a cell of a row, an excerpt or a Markdown link in the core's reply names a page that the caller may not see
- **THEN** the door hands the reply back, although the core kept no record of that page

#### Scenario: A text names no page

- **WHEN** an excerpt or a cell of a row holds a link or a file name that leads to no page
- **THEN** it shows no page, and the reply can leave

#### Scenario: A running text holds a bare path

- **WHEN** an excerpt holds the path of a page as plain words, or a link to a page that nobody saved yet
- **THEN** the door decides nothing on it, and Python's own release leaves the same words in its reply

### Requirement: The second answers to recalls hold nobody up

Python's second reads for recalls SHALL run after the caller has its reply, and one at a time. After one for a recall that the core did not serve, a pause SHALL follow that grows with the time that Python took. A recall that comes within the pause SHALL wait for its turn and then be compared, and SHALL NOT hold up the second read of another command or take the place of a copy of one. These reads SHALL leave the maps that Python holds and builds for its callers as they were.

#### Scenario: Many recalls follow a save

- **GIVEN** Python still serves an earlier map, and answered one recall of the comparison without it a moment ago
- **WHEN** the next recall that the core did not serve differs from Python's
- **THEN** Python is asked again only after the pause, and the core's first reply is compared with that answer

### Requirement: What the release step keeps back is compared too

The shadow SHALL retain what the release step kept back, including secondary references. It SHALL compare the worker's withheld paths and the location and multiplicity of removed lines against the core's reply. A worker refusal or missing reply SHALL NOT erase an independent release finding.

#### Scenario: Only the release step kept an item back

- **WHEN** the core's reply names an item, the release step takes it out, and Python's reply never held it
- **THEN** the comparison counts a difference in what a caller may see
- **AND** the command does not switch

#### Scenario: Both replies lost the same item

- **WHEN** the release step takes the same line out of the core's reply and out of Python's
- **THEN** the read counts as handed back, and not as a difference

### Requirement: A reply of the core leaves after its receipt

While a read command is `on`, the core's reply SHALL leave only after the gate still names the writer that the read began under, and after its receipt has committed. The core SHALL NOT serve a reply that its shadow could not compare. The release step SHALL decide each page that the core records for the reply, and SHALL check for every reply that each page which it shows has such a record.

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

Each read command SHALL have its own bound on the wait for the core. The shadow's status SHALL give, for several bounds, how long callers would have waited with the command `on`, with a late core and Python's answer after it, and how long they did wait. These times SHALL show before the switch that the bound fits. After it, the latency judge of the installed service watches the command. A request of a form that the core is known to refuse SHALL go to Python before anything waits for the core.

#### Scenario: The core is slower than the bound

- **WHEN** the shadow measures a search that takes the core longer than a bound
- **THEN** the status counts that bound, the wait for a silent core and Python's own time for this search

#### Scenario: The bound of a command fits

- **WHEN** the shadow has measured a command with the running release
- **THEN** its bound fits only when the 95th percentile at that bound is under one second and not above Python's own
- **AND** the median at that bound is not above Python's own
- **AND** a command whose bound does not fit is not switched on

#### Scenario: A search that only Python can answer

- **WHEN** the owner asks for a deep search with its graph neighbourhood while searches are `on`
- **THEN** Python gets the request without a place in the core's queue and without a question to the core

### Requirement: The release of every page that a search names is decided

The core SHALL record each page a search shows, both in and beside a hit. The door SHALL match each hit to its logged path and check all records before release. Python SHALL answer when a record is missing or fails release. A dataset's values SHALL require full release. An empty search SHALL be eligible to leave. Search receipts SHALL match the worker's.

#### Scenario: A page beside a hit is closed

- **WHEN** the owner may see a hit, and not the page whose link led to it
- **THEN** no part of the core's reply leaves, and Python answers

#### Scenario: A link in an excerpt shows the title of a closed page

- **WHEN** a hit may leave, and an excerpt of it shows a link by the title of a page that may not
- **THEN** no part of the core's reply leaves, and Python answers

#### Scenario: Only an excerpt of a dataset may leave

- **WHEN** a search finds a value in a file of which the caller may see an excerpt only
- **THEN** the value does not leave

### Requirement: A reply that Python cut short is no measure of the core

A search or a recall that Python marks as cut short SHALL count as not compared when the two replies differ, and SHALL NOT count as equal when they do not. The pair SHALL wait for one complete read of Python's at the same store, which judges the core's original reply whole. What a caller may not see SHALL count in every case. When that read is cut short too, the pair SHALL stay not compared, by that reason.

#### Scenario: The service has just started

- **WHEN** Python answers a search before its index is ready, and the core finds more or orders the hits in another way
- **THEN** the search counts as not compared until a complete read of Python's has judged the core's original reply

#### Scenario: Python ran out of time during a recall

- **WHEN** Python's time was over, a part of its search failed or its text encoder was not ready, and the core names one lead more and says so in its summary
- **THEN** the recall counts as not compared until a complete read of Python's has judged the core's original reply
- **AND** a wrong reply of the core then counts as different

#### Scenario: Python cuts the second read short as well

- **WHEN** the second read of Python's is cut short too
- **THEN** the pair counts as not compared, by that reason, and against the limit for such pairs

#### Scenario: Python cannot answer one part of a search yet

- **WHEN** a complete search says that the citations of a hit are not counted yet, or marks that it could not look up whom the words name
- **THEN** only those citations or names stay unproven until a complete worker read verifies the core's original reply
- **AND** any other difference counts

#### Scenario: Only the core names a page beside a cut reply

- **WHEN** Python cut its reply short, and only the core names a page that the release step let go
- **THEN** the status counts that read as undecided until a complete read of Python's has judged it

#### Scenario: A cut beside a page or line that is closed

- **WHEN** Python cut a search or recall short, and the core's reply shows a page or a line that Python's release or the release step kept back
- **THEN** the judge counts a difference in what a caller may see

### Requirement: A recall compares once-only decisions from the same state

The shadow SHALL compare the recall's vocabulary proposal and reply from the same prior conversation state. A replay SHALL use the original claim outcome and SHALL NOT claim delivery. The shadow SHALL keep upkeep and episode advice in the comparison and count a due handback as a handback.

#### Scenario: The worker delivered vocabulary first

- **WHEN** Python's live reply claims a vocabulary block
- **THEN** the shadow compiles the core's copy from the state before that claim and compares the proposed block and claim

#### Scenario: The fit cuts the notice

- **WHEN** the original connector fit drops the vocabulary block
- **THEN** the judge compares the proposal, and the replay records no delivery

#### Scenario: The worker had no time for the vocabulary

- **WHEN** Python could not read the new vocabulary in time and the core tells of it
- **THEN** the judge compares the rest, and Python answers once more from the state that the core read

#### Scenario: The second answer cannot say it either

- **WHEN** Python's second answer has no such state, or again no time for the vocabulary
- **THEN** it says so, and the pair counts neither as equal nor as different

### Requirement: A recall receipt belongs to the reply that names it

The judge SHALL verify that each recall ID names the receipt for its own reply. It SHALL verify the intended row for a shadow or replay and check the written row for a served reply.

#### Scenario: Two generated IDs differ

- **WHEN** both IDs name the receipts for the corresponding replies
- **THEN** the generated IDs may differ

#### Scenario: A receipt is missing or belongs to another recall

- **WHEN** a returned ID does not bind to the receipt for that recall, or a reply that had something to record names none
- **THEN** the judge reports a difference, also when a commit came between the two reads

#### Scenario: The receipt of a served recall is still on its way

- **WHEN** the core's reply left, and Python has not written its receipt yet
- **THEN** the judge waits for that row for a bounded time, and reports a difference when it does not come
- **AND** it need not wait when the two replies already differ in a way that forbids a switch and nothing changed between the reads

#### Scenario: Python could not write its own receipt

- **WHEN** Python failed to write or to amend the receipt of its reply
- **THEN** the judge leaves Python's receipt out as not compared, and still verifies the core's

### Requirement: A score difference does not excuse a different order

The judge SHALL compare the order of ranked entries and the scores in the displayed hits and log. It MAY accept only adjacent fourth-decimal rounded scores without a difference in order.

#### Scenario: Two hits swap places as one score changes

- **WHEN** two hits swap places and one score changes by a permitted rounding step
- **THEN** the judge reports an order difference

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

### Requirement: A Cloud cell compares both programs on the owner's own reads

A cell SHALL compare the engine's reply with Python's on the owner's verified reads of a command in shadow, and on a sample
of the replies that it serves natively. The rules of the personal service's door SHALL judge them. No caller SHALL wait for
a comparison. The readiness reply SHALL say for each command how many pairs were compared, equal and different, what
forbids a switch, and since when and why the command is withdrawn.

#### Scenario: A command in the shadow

- **WHEN** the owner reads a page and the command is in shadow
- **THEN** the caller has Python's whole reply before the engine is asked, with the same login, for the same read
- **AND** a request that arrives while one is compared is counted as not compared and is not queued
- **AND** a read by anybody else leaves neither a row nor a count

#### Scenario: A served reply is wrong

- **WHEN** Python's answer shows that a sampled native reply was wrong, and a second read of both confirms it
- **THEN** Python answers every read of that command for the rest of the release, also after a restart
- **AND** the engine answers nobody while the worker cannot read which commands were given back
- **AND** the next release compares the command in shadow before it serves it again

#### Scenario: Something changes between the two reads

- **WHEN** a save or a change of an access rule lies between the two reads of a pair
- **THEN** both programs are asked once more before the difference counts
- **AND** neither is asked once the login of that request has ended

#### Scenario: What a comparison keeps

- **WHEN** a pair is compared and the cell's setting for the words of a request is absent
- **THEN** the store holds a digest of the request, and neither the store nor the log holds a word of the request or of a reply
- **AND** once no command is compared any more the rows are deleted, and the counts and the withdrawn commands stay

#### Scenario: The cell is busy, short of memory or about to stop

- **WHEN** the worker serves other requests, is short of memory, loses the engine or stops
- **THEN** it ends or leaves out the comparison, counts why, and serves every caller as it would without one
