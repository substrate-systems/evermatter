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

A claim SHALL name every stored item that answers to one of its lookup keys: the path, stem and title keys, identities, canonical references and prior paths. An ambiguous claim, a namesake and a reused path SHALL only add classes. A claim SHALL also take the classes of a matching retired name. A claim that names no stored item and no retired name SHALL give no class, and the owner's status SHALL count and list it.

#### Scenario: A claim written before its target exists

- **WHEN** a note cites a title that no page holds and a page with that title and a class is saved later
- **THEN** the note gains the class in the transaction that derives the new page

#### Scenario: A claim that names nothing

- **WHEN** a note cites a title that no item holds and no retired name holds
- **THEN** the note gains no class from it, and the owner's status lists the claim

#### Scenario: A classified source shares its title with its citer

- **WHEN** a note cites a title shared by itself and a classified source
- **THEN** the note inherits the source's classes

### Requirement: A removed item's classes stay under its retired names

When a stored item that holds a class is removed, the store SHALL record its names and classes as retired names in durable store data. No pass SHALL rebuild or prune retired names. A store-mode rollback SHALL keep them and export them with the audit trail, and a new migration SHALL restore them.

#### Scenario: A removed source keeps classifying its citer

- **WHEN** the owner removes a page labelled `health` that a note cites
- **THEN** the note keeps `health`, also after an owner pass, and after a store-mode rollback and a new migration

### Requirement: Lineage follows every change

A page derivation SHALL update the lineage of each page it derives, refreshes or removes in its own transaction. It SHALL give a new class to every transitive citer in that transaction. A database trigger SHALL record lineage debt in the Records item transaction. The store thread SHALL derive the pending lineage. At every committed snapshot, every citer SHALL hold every class its target holds.

#### Scenario: A build without the page step leaves debt

- **WHEN** a build that predates lineage derives a page
- **THEN** a database trigger records lineage debt for it, filtering reads under a class policy refuse with the retry outcome, and the next store-thread tick with lineage repairs it

#### Scenario: A move of a hub writes few rows

- **WHEN** the owner moves a page that many notes cite
- **THEN** the number of lineage rows the move writes does not grow with the citers, and every citer keeps the page's classes

### Requirement: Restricted row writes check derived lineage

Under a class policy, the store SHALL check a restricted row write against derived lineage before publication. In that transaction, the store MAY settle debt when the pending row count fits the bulk write limit and each row needs at most one new row version and one manifest revision. The background tick SHALL settle older debt.

#### Scenario: A fenced writer saves an unclassified Records row

- **WHEN** a restricted caller appends a row in an allowed collection and the pending row count fits the bulk write limit
- **THEN** the store derives the row's lineage in the item transaction and commits if the updated release check admits the collection

### Requirement: A lost class is proven before it releases

A class that an item loses SHALL stay until a recheck on the store thread proves that no own holder or retired name supports it. Support SHALL be proven only by reachability from an own holder or a retired name, so a cycle with neither SHALL lose the class whole.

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

#### Scenario: A page whose YAML an outside edit broke

- **WHEN** a labelled page's frontmatter stops parsing and a note cites it
- **THEN** both are withheld from filtering callers under a class policy until the page parses again

#### Scenario: An unregistered class token

- **WHEN** a page's `sensitivity` field holds a token that the registry does not hold, or a value that is not a list of strings
- **THEN** the page and its citers are withheld under a class policy, and the owner's status names the value

### Requirement: A read refuses while lineage is unsettled

Under a class policy, a filtering read SHALL refuse with the retry outcome and serve no partial result while the store cannot prove lineage for the vault: a page debt row remains, the readiness mark is absent, the claim-rules digest differs, or the pending items exceed the overlay bound. A write's reply filter SHALL withhold every item instead of refusing.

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
