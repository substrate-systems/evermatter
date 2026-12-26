## ADDED Requirements

### Requirement: The store keeps each item's effective sensitivity classes

A store-mode vault SHALL keep, for every stored page, Records row and binary, its effective sensitivity classes: its own classes plus the effective classes of every item that its claims name. The store thread SHALL keep lineage for every store vault, local and Cloud, with or without a class scope. Classes, inheriting relations and link-field relations SHALL be registry data, and code SHALL branch only on closed attributes.

#### Scenario: A note that cites a labelled page holds its class

- **WHEN** a note's `sources` field names a page labelled `health`, by path, by title or by `memory:` reference
- **THEN** the note's effective classes hold `health` once its derivation commits

#### Scenario: A late label reaches every citer

- **WHEN** the owner adds `health` to a page that three generations of notes cite through an extension of an inheriting relation
- **THEN** the derivation that commits the label gives `health` to every transitive citer in the same transaction

### Requirement: A claim is a citation through an inheriting relation

A claim SHALL be a citation through a relation whose registry entry carries the closed behaviour `inherits_sensitivity`, as the item states it. A relation whose `direction` is `symmetric` SHALL claim both ways, and a reverse-bound field SHALL put the claim on the other item. A part or frame SHALL claim its scope parent, and a binary SHALL claim its companion page and each page that embeds it.

#### Scenario: Each stated form is a claim

- **WHEN** an item cites a labelled page through a frontmatter field bound to an inheriting relation, an authored relation line, a relationship that the store holds outside the page, a row's source binding, or a link field whose declaration names an inheriting relation
- **THEN** the item holds the page's classes

#### Scenario: A symmetric relation inherits from either side

- **WHEN** a page states a symmetric inheriting relation to a labelled page
- **THEN** both pages hold the label's class

#### Scenario: A structural edge is not a claim

- **WHEN** a page links a labelled page through a body wikilink with no inheriting relation
- **THEN** the page gains no class from the link

### Requirement: A claim names every stored item that answers to its lookup keys

A claim SHALL name every stored item that answers to one of its lookup keys: the path, stem and title keys, trailing paths, identities, canonical references and prior paths. It SHALL resolve against every item and retired name, withheld ones included, and take the classes of a matching retired name. An ambiguous claim, a namesake and a reused path SHALL only add classes. A claim that names nothing SHALL give no class, and the owner's status SHALL count and list it.

#### Scenario: A restricted writer cites a name that carries a withheld class

- **WHEN** a restricted writer saves a row that cites a name it can guess, and a withheld item or a retired name with that name holds a class withheld from the writer
- **THEN** the row holds that class and the write refuses, so the writer learns one bit per write about the name; the store keeps this channel, because a resolution that skipped withheld items would under-restrict the row

#### Scenario: A claim written before its target exists

- **WHEN** a note cites a title that no page holds and a page with that title and a class is saved later
- **THEN** the note gains the class in the transaction that derives the new page

#### Scenario: A claim that names nothing

- **WHEN** a note cites a title that no item holds and no retired name holds
- **THEN** the note gains no class from it, and the owner's status lists the claim

#### Scenario: A classified source shares its title with its citer

- **WHEN** a note cites a title shared by itself and a classified source
- **THEN** the note inherits the source's classes

#### Scenario: Collections give the page of their rows one file name

- **GIVEN** two collections that each show all their rows on one page, neither page is a log, and the two pages have the same file name
- **WHEN** a row of the first collection holds a class
- **THEN** the page of the first collection holds it and the page of the second does not, also after an update from a release that gave it to both
- **AND** when the page of the first carries its collection's identity, a copy of it and the page of a folder renamed outside the store hold it too

### Requirement: A copy of record text is withheld

A page with the mark of a writer of Records or Planning pages SHALL count as unknown when it lies outside the collection layers. In a layer it SHALL do so when no collection of the store keeps it and it carries the view stamp, or names a collection or a row of the store. A page with the identity of a collection that shows its rows in a summary SHALL hold the classes of the rows instead. No collection keeps the page of a refused row. A mark in a fenced code block SHALL not count.

#### Scenario: A copy of a log, of a row's page or of a summary

- **GIVEN** a log, a row's page or a summary that the store wrote
- **WHEN** a copy under another file name lies in the trash, outside the store or among the ordinary pages, and a summary's copy has lost the identity of its collection
- **THEN** the copy and each note that cites it are withheld from a caller from whom a class policy withholds anything
- **AND** the explanation for the copy says that it copies record text, and the owner's count of unreadable labels does not grow

### Requirement: A file in a collection layer needs a collection that vouches for it

A Markdown file in a collection layer that no collection of the store keeps SHALL stay unproven unless a collection that keeps its rows as files names it as its own: its manifest, the file of its rows, or a file with a row of it. The text of such a file SHALL decide its classes. A manifest with the identity of a collection of the store, or with a class, SHALL name nothing. What cites an unproven file SHALL take the classes of its text.

#### Scenario: A file that belongs to no collection

- **WHEN** a renamed log, the page of a refused row or a note lies in a collection layer, also below the manifest of a collection that keeps its rows as files
- **THEN** a caller from whom a class policy withholds anything cannot read it
- **AND** any other caller reads it when no active rule names that caller, and otherwise gets the decision for the file's own scopes and each class scope that such a rule names

#### Scenario: A change of the policy meets a file with unproven classes

- **WHEN** the owner adds the first class scope, or removes the last one, while a file has unproven classes and its other scopes can be decided
- **THEN** the change is not refused because of the file
- **AND** adding the scope counts as narrowing and removing it as widening for every reader from whom the file is withheld

#### Scenario: A folder is a copy of a collection's folder

- **WHEN** a folder in a collection layer holds a manifest with the identity of a collection of the store
- **THEN** a caller from whom a class policy withholds anything can read no Markdown file in it

#### Scenario: An update after a migration of an earlier release

- **GIVEN** a store that a release without this rule built from the files, which left the files outside the store's own pages without classes
- **WHEN** a release with this rule opens it and has derived what it owes
- **THEN** of the files that were withheld, a restricted caller can read only the pages of collections whose rows have no withheld class, the files that a collection with its rows in files names as its own, and Markdown files outside the collection layers without a mark or a withheld class

### Requirement: A claim names an item by a trailing path

Each trailing path of an item's path or prior path that starts at a folder boundary SHALL be a lookup key of the item. In a vault whose managed root is a folder, a claim that starts with that folder SHALL name only the items that answer to that whole text, and no item whose path ends only in the part below the folder. A page's embed of a file is the one exception: it can add classes to a file whose path ends in that part.

#### Scenario: A claim gives a trailing path of its target

- **WHEN** a note cites `[[A/notes]]` and a labelled page is stored at `Projects/A/notes.md`
- **THEN** the note holds the label's class, as a reader resolves the link to that page
- **AND** when a second page is stored whose path also ends in `A/notes.md`, the note holds the classes of both

#### Scenario: A trailing path names a file

- **WHEN** a labelled page embeds `![[Scans/chart.png]]`, the file is stored at `Clinic/Scans/chart.png`, and a note cites `[[Scans/chart.png]]`
- **THEN** the file and the note hold the label's class
- **AND** the note keeps the class after the file is removed

#### Scenario: A Records row links a trailing path

- **WHEN** the link field of a row holds `[[A/notes]]` under an inheriting relation, and a labelled page is stored at `Projects/A/notes.md`
- **THEN** the row holds the label's class, and a caller from whom the class is withheld does not get the row

#### Scenario: A claim gives the full path of its target

- **WHEN** a note cites `[[Knowledge Base/Notes/index]]`, an open page is stored at that path, and a labelled page is stored at `Knowledge Base/Projects/X/Notes/index.md`
- **THEN** the note gains no class from the labelled page, also after the open page moves or is removed
- **AND** when a labelled page is stored at the cited path, the note holds that page's class

### Requirement: A removed item's classes stay under its retired names

When a stored item that holds a class is removed, the store SHALL keep its classes in durable store data under each of its names, as retired names, and under each name that its reverse claims named, as retired claims. The unknown marker SHALL retire like a class. An item that answers to the name of a retired claim SHALL hold its classes. No pass SHALL rebuild or prune them. A store-mode rollback SHALL keep them and export them with the audit trail, and a new migration SHALL restore them.

#### Scenario: A removed source keeps classifying its citer

- **WHEN** the owner removes a page labelled `health` that a note cites
- **THEN** the note keeps `health`, also after an owner pass, and after a store-mode rollback and a new migration

#### Scenario: Deletion replaces a pending save or a replacement reuses the path

- **WHEN** a note cites a page and the owner removes the page before the store indexes its new class
- **THEN** the store SHALL protect the note from the deletion transaction onwards, including when a new page takes that path before indexing
- **AND** once the saves that the removed page's claims depend on are derived, the note SHALL hold the classes that those claims name, and no unknown marker

#### Scenario: A delete while a labelled save waits for a retry

- **WHEN** a note cites a page, the page's source gains `health` in a save whose indexing failed and waits for a retry, and the page is deleted
- **THEN** the note SHALL stay withheld from filtering callers until that save is derived
- **AND** the note SHALL then hold `health`

#### Scenario: A file is removed while the page that embeds it waits for a retry

- **WHEN** a note cites a file, the page that embeds the file gains `health` in a save whose indexing failed, and the file is removed
- **THEN** the store SHALL retire the file's classes in the removal transaction, and withhold the note until that save is derived
- **AND** the note SHALL then hold `health`

#### Scenario: A delete reaches the store before the first lineage batch

- **WHEN** a vault upgrades and the owner deletes a classified page before the store creates its derived lineage tables
- **THEN** the store SHALL preserve the removed page's evidence in the delete transaction
- **AND** the first lineage pass SHALL protect its remaining citers

#### Scenario: The deleted page has unchanged bytes but a pending dependency

- **WHEN** a note cites an unchanged page whose source has a new class awaiting derivation
- **AND** the owner deletes that page
- **THEN** the store SHALL retain protection for the note even after it removes the deleted page's edges
- **AND** the store SHALL read the deleted page's claims under the claim rules current at the delete, and SHALL resolve them only after the stored proof has caught up with those rules

#### Scenario: A removed page keeps classifying the page that its own claim named

- **WHEN** the owner deletes a page labelled `health` that names another page through a symmetric inheriting relation or a reverse-bound field
- **THEN** the named page keeps `health` after the recheck and an owner pass, and a later page that takes its name holds `health`

#### Scenario: A removed page whose classes are unknown

- **WHEN** the owner deletes a page whose label names no registered class, and a note cites it
- **THEN** the note keeps the unknown marker after the recheck and stays withheld from filtering callers under a class policy
- **AND** this holds when other saves still wait for indexing at the delete

### Requirement: A new naming rule adds names to every item

A change of the naming rule SHALL give each stored item, retired name and pending removal the trailing paths of each path that it has or had, and the rule's keys of each claim that it keeps. It SHALL remove no name, derive only the pages without graph rows or an item and the copies of record text, each at most once, and leave an unproven item unproven. It SHALL cut no title, except in a vault whose managed root is the vault root, where a name with a slash does not show whether it is a path.

#### Scenario: An existing store holds a removed page when the naming rule changes

- **WHEN** an earlier release removed a labelled page at `Clinic/Autumn/visit.md` and a labelled page titled `TCP/IP`, and a release that adds trailing paths opens the store
- **THEN** a note that cites `[[Autumn/visit]]` holds the label's class once lineage is settled
- **AND** a note that cites `[[ip]]` gains no class from the removed page titled `TCP/IP`
- **AND** every retired name that the store held before stays

#### Scenario: A removed page had named another page by a link that ends in the suffix

- **WHEN** an earlier release removed a labelled page whose `superseded_by` or symmetric relation gives `[[Spring/visit.MD]]` or `[[Spring/visit.md.md]]`, and a release that adds trailing paths opens the store
- **THEN** the page at `Clinic/Spring/visit.md` holds the label's class once lineage is settled

#### Scenario: A stored page left its path before the naming rule changed

- **WHEN** a labelled page at `Clinic/Autumn/visit.md` went to the trash, or was moved or renamed outside the store, and a release that adds trailing paths then opens the store
- **THEN** a note that cites `[[Autumn/visit]]` holds the label's class once lineage is settled
- **AND** the same holds when the page leaves while the release adds the names

#### Scenario: A page keeps failing to index when the naming rule changes

- **GIVEN** a page whose last save cites a labelled page and cannot be indexed, and a note that cites that page
- **WHEN** a release that adds trailing paths opens the store and names every item
- **THEN** both are withheld from a caller from whom the class is withheld, and filtering reads no longer refuse
- **AND** the note stays withheld after the failing page is removed

#### Scenario: The store does not own a labelled Markdown file

- **WHEN** a labelled Markdown file outside the store's own pages is at `Reference/Harbour/Tides/log.md`, and a release that adds trailing paths opens the store
- **THEN** a note that cites `[[Tides/log]]` holds the label's class once lineage is settled

#### Scenario: An older release gave a full path too short a key

- **GIVEN** a note that cites `[[Knowledge Base/Notes/index]]`, an open page at that path, and a labelled page at `Knowledge Base/Projects/X/Notes/index.md`
- **WHEN** a release that adds trailing paths opens the store
- **THEN** the note and the pages that cite it can hold the label's class until the note is next derived, and not after that

### Requirement: A pending removal resolves once what its claims name is final

When a removal's claims may still bring a class that stored lineage lacks, the store SHALL keep a pending removal. It SHALL resolve it once no pending save can change what the claims name and every pending removal that it depends on resolves with it or earlier. A save that cannot change them SHALL NOT delay it, a failed one included. Only above the request overlay's bound SHALL removals wait for the whole derivation queue. A rollback SHALL keep and export pending removals.

#### Scenario: A file removal survives a rollback before it resolves

- **WHEN** a file is removed while the page that embeds it waits to index a new `health` label, and the owner rolls the store back and migrates again before the removal resolves
- **THEN** the rollback export SHALL list the pending removal
- **AND** after the new migration, the note that cites the file SHALL hold `health`

#### Scenario: Deleting the citer of a pending removal

- **WHEN** a page is deleted while the new `health` label of its source waits for a retry, the label is derived, and the page that cited the deleted one is deleted before the lineage tick runs
- **THEN** the second delete SHALL NOT trust stored lineage, and the note that cites the second page SHALL hold `health`

#### Scenario: A live page between two pending removals

- **WHEN** two pages are deleted while a source's new `health` label waits for a retry, and a live page cites the first deleted page and is cited by the second
- **THEN** once the label is derived, the live page and the note that cites the second deleted page SHALL hold `health`

#### Scenario: A page that keeps failing to index does not hold an unrelated removal

- **WHEN** one page keeps failing to index, and a page whose claims it cannot change is deleted
- **THEN** the lineage tick SHALL resolve that removal and release its citers without waiting for the failing page
- **AND** while a removal waits, `memory_settings` SHALL name the pages and items that it waits for

#### Scenario: The store thread looks for work while the removal of a file waits

- **WHEN** a file is removed while its page cannot be indexed, the registry pass runs or the naming pass runs, and that ends
- **THEN** the lineage tick SHALL resolve the removal, and the note that cites the file SHALL hold the file's classes

#### Scenario: One part of a lineage batch fails

- **WHEN** resolving a removal fails at every lineage tick
- **THEN** the store SHALL still derive the pages, files and rows that wait, and the citers of the removed item stay withheld

### Requirement: The owner assesses a retired name whose classes are unknown

`memory_settings` SHALL list, for the owner alone, each removed item that left a name holding the unknown marker, with its path, its unreadable label value and its names. The owner SHALL be able to set, and later reset, the classes of a listed name there, in a change of its own. The store SHALL record each assessment, SHALL release no citer before a recheck, and SHALL refuse any other caller.

#### Scenario: The owner assesses a removed page's name

- **WHEN** the owner deletes a page whose label names no registered class, a later note cites its title, and the owner sets the classes of that name in `memory_settings`
- **THEN** `memory_settings` listed the page's path, its label value and every name it left before the change, and after the recheck that name contributes the assessed classes
- **AND** the note keeps every class and uncertainty that another origin supplies

#### Scenario: The owner corrects an assessment

- **WHEN** the owner sets the classes of an assessed name again
- **THEN** the citers keep their protections until the recheck replaces only that name's contribution
- **AND** the store records each assessment with its caller, time, replaced classes and assessed classes

#### Scenario: Repeated removals share a name
- **WHEN** an owner assesses the `name_id` of one unreadable removal
- **THEN** the store changes only that removal's spelling, lookup type and direction
- **AND** other origins and known classes still protect every citer, even across pages of results

#### Scenario: The owner restores uncertainty
- **WHEN** the owner replaces a prior assessment with `{"unknown": true}`
- **THEN** the store withholds the affected citers and records the change against the same removed name
- **AND** the owner sees the restoration with its caller and time, distinct from a name with no assessment
- **AND** a null assessment cannot release a citer

#### Scenario: The owner reads past the first group of removed items
- **WHEN** the owner supplies the returned `sensitivity_lineage.more` value as `more` in a settings read
- **THEN** the view continues after the last removal in the previous group while the decisions stay unchanged

#### Scenario: An assessment sent with another setting

- **WHEN** the owner sends an assessment and another setting in one `memory_settings` change
- **THEN** the change refuses by name and writes neither

#### Scenario: A restricted caller assesses a retired name

- **WHEN** a caller from whom a class policy withholds anything sets the classes of a listed retired name
- **THEN** the change refuses by name, and the name's citers keep the unknown marker

#### Scenario: Failed pages exceed the overlay budget
- **WHEN** pending and failed page derivations together exceed the overlay limit
- **THEN** a filtering read under a class policy returns the retry outcome before parsing their bodies

### Requirement: Lineage follows every change

A page derivation SHALL update the lineage of each page it derives or removes, and give a new class to every transitive citer, in one transaction. A page without graph rows SHALL take its claims, and the files that it embeds, from its text. A moved page SHALL keep its item. A trigger SHALL record debt when a Records write changes a value that a row's lineage reads. The store thread SHALL derive pending lineage. At every committed snapshot, each citer SHALL hold every class its target holds.

#### Scenario: A build without the page step leaves debt

- **WHEN** a build that predates lineage derives a page
- **THEN** a database trigger records lineage debt for it, filtering reads under a class policy refuse with the retry outcome, and the next store-thread tick with lineage repairs it

#### Scenario: A move of a hub writes few rows

- **WHEN** the owner moves a page that many notes cite
- **THEN** the number of lineage rows the move writes does not grow with the citers, and every citer keeps the page's classes

#### Scenario: A page without graph rows cites a labelled page

- **GIVEN** a page that cites a labelled page only in its text
- **WHEN** the page goes to the trash, or it is a Markdown file that the store does not own
- **THEN** it holds the label's class, and a note that cites it is withheld from a caller from whom the class is withheld

#### Scenario: A page without graph rows embeds a file

- **WHEN** a labelled page that embeds a file goes to the trash, or is a Markdown file that the store does not own
- **THEN** the file holds the label's class until the page is deleted or no longer names it, also when no commit recorded the file

#### Scenario: The owner takes the label off a moved page

- **WHEN** a labelled page moved, also to the trash and back, and the owner then takes its label off
- **THEN** the store holds no item at its old paths, and a note that cites an old path no longer holds the class

#### Scenario: A page is in the trash before a migration

- **GIVEN** a labelled page that the owner deleted, alone or with its folder, or whose text names an earlier path
- **WHEN** a migration builds the store from the files
- **THEN** a note that cites the path from before the deletion, or the earlier path, holds the class

#### Scenario: A revision that changes no row input

- **WHEN** the owner revises a collection's manifest without changing its floor, its projects, its inheriting link fields or its shared view page
- **THEN** no row of the collection owes a lineage proof, and a later restricted update of a row proves it in its own transaction, however many revisions passed since its last proof

### Requirement: A page that cannot be derived stops no other page

A page whose file is there and cannot be read SHALL count as unknown until the store can read it, and the store SHALL go on trying. The owner SHALL see how many such files there are and the paths of a few. A page whose derivation raises an error of its own SHALL count as unknown until it changes. Each SHALL answer to every name that the store or its text tells, and SHALL owe nothing. Every other page SHALL be derived. A storage error SHALL leave the debt of the page in place.

#### Scenario: A file cannot be read

- **GIVEN** a labelled Markdown file that the store does not own, and a note that cites it
- **WHEN** the system refuses to read the file while the store derives it
- **THEN** the file and the note are withheld from each caller from whom a class policy withholds anything, and no other read waits
- **AND** the owner's settings count such files and name a few, a restricted caller gets neither, and no log names a file
- **AND** once the file can be read again, a later try derives it, and the note holds the classes that its text gives

#### Scenario: What tells the earlier path of a deleted page cannot be read

- **WHEN** a page in the trash derives while its placement cannot be read
- **THEN** the page lacks that one name and nothing else, no other read waits, and the owner's settings count the page and name it
- **AND** once the placement can be read again, a later try gives the page the name

#### Scenario: Many files cannot be read, or each try is slow

- **WHEN** the store thread tries files that cannot be read
- **THEN** each try counts toward the limit and the time of its transaction, and the next one takes the pages that none has tried, then those whose last try is the longest ago
- **AND** a file whose last try is less than a minute old waits, so files that stay broken do not keep the store thread busy

#### Scenario: The derivation of one page raises

- **WHEN** a store-thread tick or a migration derives pages that owe their lineage, and one of them raises an error of its own
- **THEN** that page is withheld as unknown, and so is each citer that names it by its path, its title, its identity or an earlier path
- **AND** every other page is derived, and filtering reads no longer refuse
- **AND** the next change of the page derives it again

### Requirement: Restricted row writes check derived lineage

Under a class policy, the store SHALL check a restricted row write against derived lineage before publication. It SHALL prove the write's rows in its transaction when its collection's owed rows fit the bulk write limit. When only waiting rows stop the write, it SHALL refuse with the retry outcome. A write whose own changes owe more proofs than the limit, or that rows with unknown classes stop, SHALL refuse with a non-retryable error that names the owner's repair.

#### Scenario: A fenced writer saves an unclassified Records row

- **WHEN** a restricted caller appends a row in an allowed collection and that collection's pending row count fits the bulk write limit
- **THEN** the store derives the row's lineage in the item transaction and commits if the updated release check admits the collection

#### Scenario: Another collection's backlog

- **WHEN** a restricted caller appends a row while another collection's owed rows exceed the bulk write limit, the vault's lineage stays within the overlay's bound, and no row of the caller's collection cites those rows
- **THEN** the store derives the new row's lineage in the item transaction, and the write commits

#### Scenario: A backlog beyond the overlay's bound

- **WHEN** a restricted caller appends a row while the vault's owed rows exceed the overlay's bound
- **THEN** the write refuses with the retryable outcome until the row tick drains the backlog below the bound

#### Scenario: A proven class withholds a row while lineage is unsettled

- **WHEN** a restricted caller writes to a collection whose row holds a proven class that the caller may not read, while the vault's lineage is unsettled
- **THEN** the write refuses with the content-free refusal, as it does while lineage is settled

#### Scenario: The collection's earlier rows wait for lineage

- **WHEN** a restricted caller writes to a collection whose rows owed a lineage proof before the write
- **THEN** the write refuses with the retryable outcome, and the same write sent after the row tick commits

#### Scenario: A restricted write owes more proofs than one write makes

- **WHEN** a restricted caller's revision owes a lineage proof for more rows of its collection than the bulk write limit
- **THEN** the write refuses at once with a non-retryable error that names the owner as the repair, the same write after the row tick refuses the same way, and the owner's same revision commits

#### Scenario: A row with unknown classes

- **WHEN** a restricted caller writes to a collection that holds a row whose classes are unknown, and whose known classes would not withhold it
- **THEN** the write refuses at once with a non-retryable error that says rows of the collection come from sources the store cannot assess and names the owner's repair, and every restricted write to that collection refuses the same way until the owner repairs or retracts the row

#### Scenario: A running import meets a row with unknown classes

- **WHEN** the collection of a restricted caller's running import gains a row whose classes are unknown
- **THEN** the job pauses with that error's code and repair, its continuation refuses the same way, and the same continuation resumes the job once the owner repairs or retracts the row

#### Scenario: A store that has yet to create its lineage tables

- **WHEN** a restricted caller writes under a class policy before the owner pass creates the lineage tables
- **THEN** the write refuses with the retryable outcome, as a filtering read does

### Requirement: A lost class is proven before it releases

A class that an item loses SHALL stay until a recheck on the store thread proves that no own holder, retired name or retired claim supports it. Support SHALL be proven only by reachability from an own holder, a retired name or a retired claim, so a cycle with none of them SHALL lose the class whole.

#### Scenario: Two pages joined by a symmetric relation lose their only label

- **WHEN** the owner removes the only label of one of two pages joined by a symmetric inheriting relation
- **THEN** both pages are released after the recheck

#### Scenario: A recheck under continuous saves completes

- **WHEN** the owner removes a label while other pages keep saving
- **THEN** the recheck completes within a bounded number of store-thread ticks

#### Scenario: A citation still supports a removed own label

- **WHEN** an owner removes an own label and the item still cites a source that holds its class
- **THEN** the class remains on the item and its citers during and after recheck

### Requirement: An item whose classes the store cannot prove is withheld

Under a class policy, an item whose effective classes the store cannot prove at the request's snapshot SHALL be withheld from a filtering caller and never read as unclassified. With no class scope in the policy, no read SHALL read lineage.

#### Scenario: The unproven causes

- **WHEN** an item or an item that would give it a class has a pending derivation, a Records row has a debt row, a derivation failed, own classes cannot be read, or a row's source facts are incomplete
- **THEN** the item is withheld from filtering callers under a class policy

#### Scenario: A page that waits for its derivation cites a classified page

- **WHEN** a saved page gains an inheriting citation of a classified page, in any form that its derivation reads
- **THEN** the page and its citers are withheld before that derivation, and the citers also after a delete before it

#### Scenario: A restricted write that cites a file with no identity

- **WHEN** a caller from whom a class policy withholds anything imports from, or cites, a file with no memory identity
- **THEN** the write, or in a bulk upsert each row that cites the file, refuses at once with a non-retryable error that names the fix, and the owner's write of the same file still commits with its rows withheld from filtering callers

#### Scenario: A page whose YAML an outside edit broke

- **WHEN** a labelled page's frontmatter stops parsing and a note cites it
- **THEN** both are withheld from filtering callers under a class policy until the page parses again

#### Scenario: An unregistered class token

- **WHEN** a page's `sensitivity` field holds a token that the registry does not hold, or a value that is not a list of strings
- **THEN** the page and its citers are withheld under a class policy, and the owner's status names the value

### Requirement: A read refuses while lineage is unsettled

Under a class policy, a filtering read SHALL refuse with the retry outcome and serve no partial result while the store cannot prove lineage for the vault: the store has no lineage tables, a page debt row remains, the readiness mark is absent, the naming proof is absent, the claim-rules digest differs, or the pending items exceed the overlay bound. A write's reply filter SHALL withhold every item instead of refusing.

#### Scenario: A body edit to a hub adds no refusal

- **WHEN** a hub that many notes cite gets a body edit that changes no class, claim or name
- **THEN** no filtering read refuses and no citer is withheld for it

#### Scenario: A registry edit that leaves the claim rules equal

- **WHEN** a registry edit leaves the claim-rules digest equal
- **THEN** no filtering read refuses

#### Scenario: Pending edits can pass a class through a retired name or another pending page

- **WHEN** a pending edit can inherit a class from a retired name or another pending edit
- **THEN** the overlay withholds the affected citers until derivation proves their classes

#### Scenario: An existing claim names a row that was just created

- **WHEN** a caller reads a citer of a newly created row whose lineage debt has not settled
- **THEN** the overlay withholds the citer until derivation proves its classes

#### Scenario: Many pages wait for derivation

- **WHEN** a burst of saves leaves many pages waiting for derivation
- **THEN** the number of statements that a filtering read runs for its overlay does not grow with the number of pending pages

### Requirement: Unsettled lineage refuses one call and leaves a save retryable

A call that unsettled lineage stops SHALL get a retryable refusal, and the service SHALL keep serving other callers. A save that it stops before the commit SHALL say that nothing was saved and SHALL release its idempotency key. When the commit is not certain, the answer SHALL NOT say that nothing was saved.

#### Scenario: A restricted save meets a page in debt

- **WHEN** a restricted client saves with an idempotency key while a page debt row remains
- **THEN** the save is refused as retryable, nothing is stored, and the owner's next call is served
- **WHEN** the debt is paid and the client sends the same request with the same key twice
- **THEN** the page is stored once, and the second request returns that save

### Requirement: A store proves that its lineage follows the release's naming rule

A store without the naming proof SHALL name every item again. A transaction SHALL end when its time is over or a request waits, between two items or two groups of one item's citers, and the next SHALL go on there. The pass SHALL NOT wait for an overlay file. When a release with another naming rule derives or removes an item, or retires a name, that transaction SHALL delete the proof, even if it does not know it. A change of the claim rules SHALL make the store derive every page again.

#### Scenario: A release changes only the naming rule

- **WHEN** a release that changes only the naming rule opens an existing store
- **THEN** each filtering read under a class policy refuses with the retry outcome until every item has its names, and the owner reads as before
- **AND** the store starts no registry pass for the change, and names its items once

#### Scenario: The store holds pages without graph rows

- **GIVEN** an earlier release derived a page in the trash and a file that the store does not own without the relations of their text, and left an item at the old path of a moved page
- **WHEN** a release with a newer naming rule opens the store
- **THEN** each filtering read under a class policy refuses with the retry outcome until these pages are derived again
- **AND** after that a note that cites one of them holds the classes that its text gives, and the old path has no item

#### Scenario: A migration finds an indexed file that the store does not own

- **WHEN** a vault with a labelled Markdown file outside the store's own pages, also in a collection's folder, whose index rows are current, migrates to the store
- **THEN** a note that cites the file holds the label's class

#### Scenario: Many pages cite one item by a trailing path

- **WHEN** the pass reaches a labelled page that more pages cite by a trailing path than one time slice allows
- **THEN** the next transactions go on with the pages that are left, and each of them holds the class when the pass ends, also when the labelled page is removed in between

#### Scenario: An earlier release writes in the middle of the pass

- **GIVEN** a release that adds trailing paths stopped in the middle of its naming pass
- **WHEN** an earlier release saves a labelled page by its own names, and the newer release opens the store again
- **THEN** the pass starts again, and each filtering read under a class policy refuses with the retry outcome until it ends
- **AND** after that a page that cites a labelled page, an embedded file or a removed labelled page by a trailing path holds the class

#### Scenario: An earlier release writes lineage after a finished pass

- **GIVEN** a release that adds trailing paths ended its naming pass
- **AND** an earlier release then saved a labelled page that embeds `![[Scans/chart.png]]`, and removed another labelled page and a file that a labelled page embeds by its full path
- **WHEN** the newer release opens the store again
- **THEN** each filtering read under a class policy refuses with the retry outcome until every item has its names again
- **AND** after that a page that cites any of these pages or files by a trailing path holds the class

#### Scenario: An earlier release removes a page before it derives the page

- **WHEN** an earlier release saves a labelled page and removes it before the page is derived, and the newer release opens the store again
- **THEN** a page that cites the removed page by a trailing path holds the class once lineage is settled

#### Scenario: The current release writes lineage

- **WHEN** the release that proved the naming rule saves, moves or removes an item, or the owner assesses a retired name
- **THEN** the store keeps the proof and starts no naming pass for the write

### Requirement: A read that shows an earlier version of a row decides on its history classes

A Records row SHALL keep a history companion that holds earlier own classes, citations, and collection floors. The store SHALL rebuild former floors from the manifest versions that applied during the row's lifetime. A read that shows an earlier version SHALL decide on the row's current and historical classes. A caller denied a history class SHALL receive the existing withheld shape for those revisions.

#### Scenario: A row drops its classified source

- **WHEN** a row that bound a source labelled `health` is edited to drop that binding
- **THEN** its current version is released to a caller denied `health`, and both collection history events and record history withhold its earlier versions

#### Scenario: A rebuild preserves a row's old collection floor

- **WHEN** the owner removes a collection floor after a row has held it and the store rebuilds lineage
- **THEN** the former floor still protects the row's history

### Requirement: The owner sees why lineage withholds

`memory_settings`, `store-mode status` and `doctor` SHALL report the lineage state and the counts of unproven items by cause, led by one sentence an agent can repeat. `doctor` SHALL compare stored lineage with a fresh derivation.

#### Scenario: The owner asks why pages are withheld

- **WHEN** the owner reads `memory_settings` while some pages are withheld because their classes cannot be decided
- **THEN** the result leads with one sentence that says how many and why, and its diagnostics hold the counts by cause, unregistered class values, claims that name nothing, pending rechecks and retired names
