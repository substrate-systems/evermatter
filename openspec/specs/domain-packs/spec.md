# domain-packs Specification

## Purpose

A domain pack is a versioned bundle of collections, skills and vocabulary that an owner previews, installs, upgrades, disables and exports. Install copies ordinary parts into the vault under a confirmed plan, maps or holds anything that differs from the vault, and records provenance so that an upgrade never overwrites the owner's edits.

## Requirements

### Requirement: A pack is a folder or zip with a pack manifest

A pack SHALL be a folder or a zip whose root holds `pack.yaml` with `pack_format`, `id`, `version`, `title`, `description` and `parts`, and MAY hold `capabilities`. The system SHALL read `pack_format: 1` and SHALL refuse any other format and any unknown key, naming the key. `id` SHALL be a lowercase slug and `version` a semantic version.

#### Scenario: A well-formed pack reads
- **WHEN** a reading-list pack declares Books, Reading sessions and Book opinions collections, a `reading-list` skill and a `relations` vocabulary part
- **THEN** preview reads every part

#### Scenario: An unknown key is refused
- **WHEN** `pack.yaml` holds a key that format 1 does not define
- **THEN** preview refuses and names the key

### Requirement: A pack part declares its kind, file and target

Each part SHALL declare a unique `id`, a `kind` of `collection`, `skill` or `vocabulary`, and the `file` inside the pack that holds it. A collection or skill part SHALL declare a `path` relative to the managed root that stays inside it and outside Sources, Evidence, reserved paths and the pack folder `_Packs`. A vocabulary part SHALL name its `registry` and SHALL hold only `upsert` entries. A collection part SHALL be a manifest's text without rows, system-written keys or a `storage` block.

#### Scenario: A part outside the managed root is refused
- **WHEN** a skill part's `path` leaves the managed root or names a folder under Evidence
- **THEN** preview refuses, names the part and says where a path may point

#### Scenario: An unknown part kind is refused
- **WHEN** a part declares a kind other than `collection`, `skill` or `vocabulary`
- **THEN** preview refuses and lists the three kinds

#### Scenario: An unrecognisable skill is refused
- **WHEN** a pack skill's name or description fails the catalogue's skill recognition
- **THEN** preview refuses the part and says how to make it a skill

### Requirement: A pack part never targets a folder the content walk skips

A collection or skill part's `path` SHALL NOT name any folder that the content walk never enters, such as the schema overlay, trash, archive, attachments or operational-state folders. Folder names SHALL compare case-folded.

#### Scenario: A part in a folder the content walk skips is refused
- **WHEN** a collection part's `path` lies under the schema overlay or trash, in any letter case
- **THEN** preview refuses, names the part and calls the path a protected place

### Requirement: Symbols stand for what the target vault assigns

A symbol `@<part id>` SHALL name a part of a fitting kind. A manifest field that the manifest schema types as a collection identity, and `capture.method`, SHALL take only a symbol, and a literal identity or link there SHALL be refused. In skill and manifest prose, a wiki link to another part of the pack SHALL be a symbol, and a literal link to another part's `path` SHALL be refused. Install SHALL leave any other prose link as written.

#### Scenario: Symbols resolve to pack parts
- **WHEN** the Reading sessions part references `@books` and declares `capture.method: '@reading'`
- **THEN** preview resolves the first to the Books part and the second to the skill part

#### Scenario: A literal identity is refused
- **WHEN** a collection part's reference names a collection by its identity instead of a symbol
- **THEN** preview refuses and names the field and the symbol form

#### Scenario: A literal link to another part is refused
- **WHEN** the skill's body links to `[[Records/Reading/Books/_collection]]`, the Books part's own path
- **THEN** preview refuses and says to write `[[@books]]`

#### Scenario: A symbol that names no part is refused
- **WHEN** a reference names `@authors` and the pack has no part with that id
- **THEN** preview refuses and names the symbol and the referring part

### Requirement: A pack holds only its parts, within bounds

A pack SHALL hold no rows, no `SKILL.md` outside a skill part, no nested archives and no file that its parts do not name, except a `README.md`. A pack SHALL hold at most 64 parts, of which at most 12 skills, 256 KiB per part file, 1 MiB in all and 200 links, and a zip SHALL hold at most 256 entries. A zip SHALL pass the shared archive checks for member names, symbolic links and bounded extraction before any entry is read.

A `README.md` SHALL be UTF-8 text without binary control characters.

#### Scenario: A hostile archive stays inside its folder
- **WHEN** a zip holds an entry whose path leaves the pack root, a symbolic link, a nested archive, or more than the bounds allow
- **THEN** preview refuses and writes no entry anywhere

#### Scenario: A pack with rows is refused
- **WHEN** a collection part's file holds item rows
- **THEN** preview refuses and says that a pack carries manifests without rows

### Requirement: A pack's YAML is short and holds no tab

A skill part's frontmatter SHALL be at most 4 KiB. A frontmatter or manifest SHALL hold at most 3,000 YAML values, and `pack.yaml` or a vocabulary part at most 8,000. No frontmatter value of a pack SHALL hold a tab, because the page writer re-reads a page's frontmatter many times per status write and reads a tab through its slowest parser.

#### Scenario: A long skill frontmatter is refused
- **WHEN** a skill part's frontmatter is longer than 4 KiB
- **THEN** preview refuses the part and tells the author to move the instructions into the body

### Requirement: A capability is declared text

A pack capability SHALL declare `id`, `description`, `optional`, `used_by` and `without_it`, and SHALL name in `used_by` only skill parts of the pack. The system SHALL list capabilities and SHALL connect nothing. No code SHALL branch on a capability's text.

#### Scenario: An optional capability is listed
- **WHEN** the reading-list pack declares an optional reading-history capability used by its skill
- **THEN** preview lists its description and what happens without it, and install connects no service

#### Scenario: A capability that names no skill is refused
- **WHEN** a capability's `used_by` names a part that is not a skill part of the pack
- **THEN** preview refuses and names the capability and the part

### Requirement: Preview lists the whole install and writes nothing

`pack.preview` SHALL read a pack source and plan its install, or its upgrade when the vault holds the pack. It SHALL write nothing. It SHALL list every part with its target and action, the whole text of every skill part, every vocabulary entry it would add, every key that exists already, every capability with what happens without it, every collision and every precondition.

#### Scenario: Fresh vault preview
- **WHEN** an owner previews the reading-list pack in a vault without any of its parts
- **THEN** the result lists three collections and one skill to create, the skill's whole text, the vocabulary addition and the optional capability
- **AND** the vault is unchanged

### Requirement: Preview finds collisions by target, never by search

Preview SHALL use keyed lookups for target paths and live skill names. It SHALL show skill source and decoded frontmatter and check planned writes for duplicate names. It SHALL report incomplete name and title checks, which may accompany a plan ID. It SHALL list equal titles as possible matches when available. Mapping SHALL require an explicit resolution. Preview SHALL identify parts already installed by this pack.

#### Scenario: An identity needs a path
- **WHEN** preview cannot verify a collection identity by keyed lookup
- **THEN** it asks for the manifest path

#### Scenario: Two new skills use the same name
- **WHEN** a pack would write two skill pages with the same skill name
- **THEN** preview names both parts and requires the owner to skip or rename one before confirmation

#### Scenario: A skill written on disk is found by its path
- **WHEN** a `Skills/reading-list/SKILL.md` page exists that search does not return
- **THEN** preview lists the skill part as a collision at that path

#### Scenario: A live skill name clashes
- **WHEN** a live skill elsewhere in the vault has the name that the pack's skill declares
- **THEN** preview lists the name clash

#### Scenario: A title match is listed, never mapped
- **WHEN** the vault holds a collection titled "Book opinions" and the request maps nothing
- **THEN** preview lists it as a possible match for the Book opinions part and plans no mapping

#### Scenario: The pack's own landed parts are already present
- **WHEN** an install stopped after it created Books, and the owner previews the same pack again
- **THEN** preview lists Books as already present and plans the remaining parts

### Requirement: Preview refuses what install would refuse

Preview SHALL validate each collection part, with symbols resolved, by the manifest validation that `records.create` runs. It SHALL check every reference between pack parts with the same target rule that create applies to a stored target, including the mapping that a composite natural key needs and the refusal of a derived collection. One function SHALL hold that rule for both.

#### Scenario: An invalid manifest fails at preview
- **WHEN** a collection part declares a saved view over a field that its schema lacks
- **THEN** preview refuses with the code and fix that `records.create` gives, and no part is written

#### Scenario: A reference to an unsupported target fails at preview
- **WHEN** Reading sessions references `@books`, the Books part's natural key has two fields, and the reference maps only one of them
- **THEN** preview refuses with the code that create gives for that target

#### Scenario: A skill the page writer refuses fails at preview
- **WHEN** a skill part's frontmatter carries a field that the schema excludes
- **THEN** preview refuses with `PACK_SKILL_REFUSED`, names the part and the writer's reason, and install never starts

### Requirement: Preview validates against the pack's own vocabulary additions

One function SHALL build the registries that validation sees: the vault's effective registries with the entries that install will add applied in memory, which are the pack's `upsert` entries minus keys resolved by `skip`. Preview SHALL validate collection parts against that view, and install SHALL add vocabulary before it creates collections, so create sees the same entries.

#### Scenario: A link relation that only the pack adds
- **WHEN** a Book opinions `link` field names a relation that only the pack's `relations` vocabulary part adds
- **THEN** preview accepts the part, and install adds the relation before it creates the collection

#### Scenario: A link relation that nothing adds
- **WHEN** a `link` field names a relation that neither the vault nor the pack registers
- **THEN** preview refuses with `INVALID_LINK_RELATION`, as create would

### Requirement: A complete plan carries a plan id

A plan whose every collision is resolved and whose every precondition holds SHALL carry a `plan_id`: a digest of the source, the resolutions and the observed state of every target. Any other plan SHALL carry no `plan_id` and SHALL name the resolutions or steps that complete it. No plan SHALL be stored on the server before install.

#### Scenario: An unresolved collision withholds the plan id
- **WHEN** preview finds a collision that the request does not resolve
- **THEN** the result carries no `plan_id` and names the `map` and `skip` resolutions for that part

### Requirement: Preview states the collection-store precondition

When a collection part declares a reference, a sensitivity floor or a summary view mode and the vault has no collection store, preview SHALL report the refusal that the store's own admission gives: `COLLECTION_STORE_COORDINATION_REQUIRED` or `COLLECTION_STORE_ENROLLMENT_REQUIRED`. On a Cloud cell it SHALL say that the pack cannot install on this vault. Install SHALL NOT enrol a store.

#### Scenario: A self-hosted vault without an enrolled store
- **WHEN** a pack's collection part declares a reference and a self-hosted vault with a lease coordinator has no store
- **THEN** preview reports `COLLECTION_STORE_ENROLLMENT_REQUIRED` with the owner's offline enrolment step, and carries no `plan_id`

#### Scenario: A self-hosted vault without a coordinator
- **WHEN** the same pack meets a self-hosted vault with no writer-lease coordinator
- **THEN** preview reports `COLLECTION_STORE_COORDINATION_REQUIRED` with the coordinator setup step

#### Scenario: A Cloud cell
- **WHEN** the same pack meets a Cloud cell
- **THEN** preview reports `COLLECTION_STORE_COORDINATION_REQUIRED`, says that this vault cannot hold the pack, and names no owner step

#### Scenario: A pack without references installs in a file vault
- **WHEN** no collection part declares a reference, a sensitivity floor or a summary view mode, and the vault has no collection store
- **THEN** preview plans file collections and carries a `plan_id`

### Requirement: Install applies only a confirmed plan

`pack.install` SHALL take the source, the resolutions and the `plan_id` that preview returned. Except in a resume of the recorded plan, it SHALL recompute the plan and SHALL refuse, writing nothing, when the `plan_id` is missing or differs. The refusal SHALL name `pack.preview`.

#### Scenario: Install without confirmation
- **WHEN** an agent calls `pack.install` without a `plan_id`
- **THEN** nothing is written and the refusal says to call `pack.preview` and pass its `plan_id`

#### Scenario: The vault changed after preview
- **WHEN** a collection appears at a planned target path between preview and install
- **THEN** install refuses, writes nothing, and says to preview again

### Requirement: Install resolves symbols and storage for the target vault

Install SHALL resolve every symbol to the identity or path that the target vault assigns. It SHALL write the storage block that the target vault creates. Every `capture.method` symbol SHALL resolve to the path of a skill that the plan writes or maps, so no installed collection names a method that does not exist.

#### Scenario: Fresh install works end to end
- **WHEN** an owner installs the reading-list pack into a fresh vault with an enrolled store
- **THEN** each collection can be queried, and the Reading sessions reference resolves to the installed Books collection
- **AND** the skill is in the catalogue, and a capture routed to a pack collection names the installed skill as its method

### Requirement: Install writes parts in an order that is never half-live

Install SHALL keep the source before publishing the confirmed plan. It SHALL add vocabulary, write skills with the shipped `retired` class status, then create collections in reference order. If references form a cycle, it SHALL add the closing references by guarded revise. It SHALL settle the parts before switching on their skills. The record SHALL show an interrupted switch, and retrying the original plan SHALL finish it.

#### Scenario: A partial install serves no workflow
- **WHEN** install stops before its parts settle
- **THEN** the pack's skill is switched off, so no catalogue, task context or capture route serves it

#### Scenario: A reference cycle installs
- **WHEN** Book opinions references `@opinions` and Reading sessions and Books reference each other
- **THEN** install creates the three collections, revises them to add the cycle's references, and every reference resolves

### Requirement: Install resumes its recorded plan

Install SHALL reserve each page identity and initial status before creation. A retry with the same source SHALL verify `plan_id` and resume without preview. It SHALL skip matching writes, recover pages only by reserved identity and content, preserve hand-set status, and stop at named conflicts. History SHALL name the pack, version and operation. Retries of install or upgrade SHALL add only confirmed vocabulary keys.

#### Scenario: An owner creates the same skill while install is paused
- **WHEN** install resumes and finds the planned content with another identity
- **THEN** it stops without claiming the page or changing its status

#### Scenario: A stop between parts resumes
- **WHEN** install stops after it created the Books collection and before Reading sessions, and the owner runs install again with the same source
- **THEN** the second run creates Reading sessions and Book opinions, creates no second Books collection, and marks the pack installed

#### Scenario: The confirmed archive is missing on resume
- **WHEN** the recorded plan has a missing archive and the owner resumes with the confirmed source
- **THEN** install restores the archive before completing the plan

### Requirement: A busy store leaves the recorded plan resumable

When the store refuses an install or upgrade step as busy, the operation SHALL return a resumable pause and preserve the recorded plan.

#### Scenario: The store is still publishing the previous part
- **WHEN** the store refuses the next part as busy after the plan was recorded
- **THEN** the operation reports that it paused and how to resume the same plan

### Requirement: Install of an installed version only resolves held parts

Install of a pack at the version the vault holds SHALL change nothing, except that a request resolving a held part SHALL apply that resolution.

#### Scenario: A repeated install is a no-op
- **WHEN** the owner installs a pack that the vault holds at the same version and resolves nothing
- **THEN** no part changes and the result says that the pack is already installed

#### Scenario: A repeated install resolves a held part
- **WHEN** the same request resolves a held mapped part as `keep_mine`
- **THEN** only that resolution is applied and recorded

### Requirement: The record of installed packs keeps provenance

The system SHALL address one record per pack under `<managed root>/_Packs/installed/` by SHA-256 of its id. A held item SHALL read only that record. Hash-guarded writes SHALL keep id, version, state, confirmed plan, `plan_id` and capabilities. Each part SHALL keep id, kind, target, disposition (created, mapped or skipped), base hash, base version and hold. Skills SHALL keep declared and last written status.

#### Scenario: Concurrent pack writes do not overwrite each other
- **WHEN** two pack operations write the record at the same time
- **THEN** one commits and the other refuses with a retry, and the record loses no entry

#### Scenario: A guidance selection write keeps the record
- **WHEN** setup rewrites the guidance-pack selection file in a vault with an installed domain pack
- **THEN** the record of installed packs is unchanged

### Requirement: Install keeps the source it applied

Install and upgrade SHALL keep each source they apply as a zip under `<managed root>/_Packs/sources/`. The record SHALL name the current source path. A source path SHALL use a fixed-length name derived from the exact pack id and version. The system SHALL keep a source while any part's base names its version. A part's base text SHALL be read from the kept source of its base version.

#### Scenario: An upgrade keeps case-distinct versions
- **WHEN** an upgrade applies a higher version whose name differs from the installed version only in case
- **THEN** the vault keeps a separate zip for each version, including on a case-insensitive filesystem

#### Scenario: A held part shows its base
- **WHEN** upgrade holds a skill part that the user edited
- **THEN** the review item shows the base text read from the kept source of the installed version

#### Scenario: An unavailable source has a restore path
- **WHEN** the owner opens a held part and its source cannot be verified
- **THEN** the review item says that the diff is unavailable and names the source path to restore

### Requirement: Installed parts stay ordinary content

Each installed part SHALL be ordinary vault content that the user and agents read and edit with the existing tools. A part's canonical hash SHALL cover what the pack controls, with symbols in resolved form: a collection's authored manifest keys without system-written keys or `storage`, plus its body; a skill's frontmatter without system-written keys or `status`, plus its body; a vocabulary entry's canonical form.

#### Scenario: A user edits an installed skill
- **WHEN** the user adds a line to the installed reading-list skill with the ordinary edit tool
- **THEN** the edit commits as for any page, and the record still holds the hash of the skill as installed

#### Scenario: A status change is no edit
- **WHEN** the user switches the installed skill off and on by its status
- **THEN** its canonical hash still equals the base, so upgrade treats it as untouched

### Requirement: A collision resolves only by an explicit mapping or a skip

A request SHALL resolve each collision with `map`, naming an existing collection identity or skill path of the same kind, or with `skip`. The record SHALL store each mapping as data. The system SHALL NOT map by title or any other match. A symbol that names a mapped part SHALL resolve to the mapped target. A skipped part that another part's symbol needs SHALL leave the plan incomplete, naming the dependent part.

#### Scenario: An existing skill is kept
- **WHEN** the vault holds a skill at the pack's skill path and the request maps the skill part onto it
- **THEN** install writes no skill, each pack collection's capture method names the existing skill, and no two live skills share the name

#### Scenario: A needed part cannot be skipped
- **WHEN** the request skips the Books part and Reading sessions references `@books`
- **THEN** preview carries no `plan_id` and names Reading sessions as the part that needs Books

### Requirement: A mapped collection is never revised without review

Install and upgrade SHALL NOT revise a mapped collection without a review decision. Preview SHALL list every difference between the pack's manifest and a mapped collection. A missing pack field, a different type or a tighter destination constraint SHALL block activation. This includes nested fields and array elements. Preview SHALL report wider constraints without blocking.

#### Scenario: An optional field becomes required in the destination
- **WHEN** the pack allows an omitted author and the mapped collection requires one
- **THEN** preview lists the difference and install holds the collection and keeps the pack-managed skills off

#### Scenario: A drifted collection is mapped explicitly
- **WHEN** the vault holds a Book opinions collection with a renamed field and an extra required field, and the request maps the pack's Book opinions part onto it
- **THEN** install creates no second Book opinions collection, every `@opinions` symbol resolves to the existing collection, and the collection's manifest is unchanged

### Requirement: A blocking mapped difference holds the part

When a mapped collection has a blocking difference, install SHALL complete and hold the mapped part for review. The item SHALL propose missing optional fields without references and list the remaining differences. Preview SHALL show the candidate field definitions without reading rows. The part SHALL stay held until the check passes against the collection's current manifest or the user accepts the remaining differences. Each application of the skill switch rule SHALL run the check again first.

#### Scenario: The skills wait for the user's decision
- **WHEN** install maps Book opinions onto a collection that lacks a field the pack declares
- **THEN** the pack's skill is switched off and the review queue holds the mapped part

#### Scenario: A row is written once the user resolves the difference
- **WHEN** the user adds the missing field, resolves the held part as `keep_mine`, and asks the agent to record a book opinion
- **THEN** the skill switches on and the row it writes commits to the mapped collection

### Requirement: The user can accept a mapped part's blocking differences

`accept_differences` SHALL be valid only for a mapped collection held for blocking differences, and SHALL accept exactly those preview listed, which the confirmed plan carries, each bound to the field, kind and both field definitions. It SHALL record those differences in the record and release the part. Its result SHALL say plainly that the pack's skill may fail to write until the user adapts the skill or the collection. A blocking difference outside the accepted list SHALL hold the part again.

#### Scenario: Accepting the differences switches the skill on
- **WHEN** the mapped Book opinions collection keeps a renamed field, and the owner previews and installs with `accept_differences` for that part
- **THEN** the record lists the accepted difference, the part is released, the skill switches on, and the result says that the skill may fail to write until the skill or the collection is adapted

#### Scenario: The owner accepted a difference for a previous field type
- **WHEN** the field stays missing but the pack changes its type
- **THEN** the previous acceptance no longer releases the part

#### Scenario: A new difference holds the part again
- **WHEN** the user later makes the collection require a field that the pack does not declare, and the owner next runs a pack operation on the pack
- **THEN** the switch rule holds the part again and switches the skill off

### Requirement: One rule decides when a pack's skills are on

Install, upgrade, enable, disable and resolution SHALL restore each managed skill's declared status or absence of status only for an enabled pack without blocking collections. Otherwise they SHALL use the shipped status for the `retired` class. A held revision of a created collection or an unaccepted mapping difference SHALL block activation. The rule SHALL change a status only when it matches the last pack write.

#### Scenario: Enable with a held blocking part keeps the skills off
- **WHEN** the owner enables a pack whose mapped Book opinions part is still held for a blocking difference
- **THEN** the pack is no longer disabled, and its skill stays off until the part resolves

#### Scenario: Enable never restores the install placeholder
- **WHEN** install left the skill off for a blocking difference, the owner disabled the pack, the difference was fixed, and the owner enables the pack
- **THEN** the skill carries the status its pack file declares, not the `retired` placeholder

#### Scenario: A user's own status choice is kept
- **WHEN** the user set a pack skill's status by hand
- **THEN** no pack operation changes it, and the operation reports the skill as left alone

### Requirement: Pack vocabulary parts only add keys

Install SHALL use the registry's guarded `upsert` with its validation and caps to add missing keys. It SHALL skip identical entries and require `skip` for conflicts. A pack SHALL NOT alias, deprecate or remove a key. The record SHALL distinguish declarations from additions. Upgrade of a retained part SHALL preserve local deletions and conflicting entries while proposing independent new keys.

#### Scenario: A new key and a local deletion
- **WHEN** the owner removed a previously declared key and the next version also adds another key
- **THEN** preview lists the deletion and the addition separately and upgrade writes only the addition

#### Scenario: A new key is added
- **WHEN** the vault's `relations` registry lacks the relation that the pack's vocabulary part adds for a `link` field
- **THEN** install adds it through the registry save before it creates the collection, and the registry history records the pack as the reason

#### Scenario: An alias in a pack is refused
- **WHEN** a pack's vocabulary part holds an `alias`, `deprecate` or `remove` verb
- **THEN** preview refuses and says that a pack vocabulary part only adds keys

### Requirement: Upgrade takes a higher version of an installed pack

`pack.upgrade` SHALL take a source whose pack id the vault holds, the resolutions and a `plan_id` from preview. It SHALL refuse a pack that the vault does not hold, naming `pack.install`, and a version that is not higher, naming the installed version. It SHALL record its target version and `plan_id` and keep the new source before it writes a part, and SHALL resume as install does.

#### Scenario: A lower version is refused
- **WHEN** the vault holds the reading-list pack at 1.1.0 and the source is 1.0.0
- **THEN** upgrade refuses, writes nothing, and names 1.1.0 as the installed version

### Requirement: Upgrade applies only unchanged collections and skills

For each collection and skill, upgrade SHALL compare the canonical hash as installed (B), the user's current part (C) and the new version's part resolved with the record's bindings (N). When N equals B, it SHALL keep C. When C equals B and N differs, it SHALL apply N: a skill by an edit in place that keeps its identity and created time, a collection by the guarded revise. When C differs from B and equals N, it SHALL record N as the base.

#### Scenario: An untouched part updates
- **WHEN** v2 of the reading-list pack adds a saved view to Reading sessions, which the user never edited
- **THEN** upgrade applies the view through the guarded revise and records the new base

#### Scenario: An updated skill keeps its identity
- **WHEN** v2 changes a skill step that the user never edited
- **THEN** the skill page keeps its identity and created time and holds the new step

### Requirement: Updating a skill applies its text in one write

Upgrade and `take_pack` SHALL apply a skill's body and pack-owned frontmatter in one guarded page edit. The record SHALL identify which keys the confirmed base owns. The edit SHALL preserve user fields that the new pack does not declare. Those fields SHALL remain differences from the confirmed base. Archive text SHALL affect a comparison or diff only after its digest matches the record.

#### Scenario: A skill changes its body and removes a field
- **WHEN** the new pack version changes an untouched skill's body and removes a pack-owned field
- **THEN** the skill's new body and frontmatter land together

### Requirement: Upgrade holds conflicts in collections and skills

Upgrade SHALL hold a collection or skill and keep C when C, B and N all differ, when the user deleted a part that N changes, and when a mapped part's N differs from B. It SHALL never apply a mapped part. It SHALL install a part that only N holds as install does, and SHALL leave a part that N lacks in the vault as user-owned content, marked in the record as no longer in the pack.

#### Scenario: A user edit survives and the change is held
- **WHEN** the user edited the installed skill and v2 changes one of its steps
- **THEN** the skill keeps the user's text, and the review queue holds the skill part with the base, the user's and the new text

#### Scenario: A part the new version drops stays
- **WHEN** v2 no longer holds a collection that v1 installed
- **THEN** the collection and its rows stay, and the record marks the part as no longer in the pack

### Requirement: Upgrade keeps the active part kind and checks returning parts

Preview SHALL refuse an active part id whose kind changes. A dropped part that returns in a later version SHALL follow the collision rules for a new part.

#### Scenario: A dropped part returns to a path the user kept
- **WHEN** a pack part returns and its previous page remains in the vault
- **THEN** preview requires the owner to resolve the collision

### Requirement: Upgrade preview verifies the current part

Upgrade preview SHALL verify a file collection or installed skill at the recorded path or use a bounded lookup for its current path. It SHALL bind a skill's verified path in the confirmed plan. When it cannot verify the current part or establish its absence, it SHALL leave the plan incomplete and name the next action.

#### Scenario: An installed collection may have moved
- **WHEN** the recorded collection path is missing and the identity lookup cannot verify its current path
- **THEN** preview names the part and leaves the plan incomplete

#### Scenario: An installed skill moved to a verified path
- **WHEN** the current identity lookup verifies a moved skill
- **THEN** preview names the new path and upgrade applies the confirmed plan there

### Requirement: Revise's dry run decides whether a collection change applies

Upgrade SHALL apply an untouched collection's new version only when `records.validate` accepts it as a revision against the current rows. Any refusal SHALL hold the part. When the refusal is a change of natural key or storage, the review item SHALL say that the pack version needs a new collection.

Upgrade SHALL bind the revision to the assessed manifest and validated row set. A changed manifest SHALL leave the owner's edit in place and hold the part.

#### Scenario: A change the rows refuse is held
- **WHEN** v2 makes an existing optional field of Book opinions required, some rows lack it, and the user never edited the collection
- **THEN** upgrade does not revise the collection and holds the part for review

#### Scenario: A natural-key change is held
- **WHEN** v2 changes the natural key of Reading sessions
- **THEN** upgrade holds the part, and the item says that the new version needs a new collection

### Requirement: Only the switch rule changes a skill's status during upgrade

Before changing collections, upgrade SHALL switch off retained pack-managed skills. A skill edit SHALL preserve its status. The result SHALL identify mapped skills and hand-set statuses that stay under the owner's control. A new skill part SHALL arrive with the shipped status for the `retired` class. The closing step SHALL return the pack to `installed`, or to `disabled` when it was disabled, and SHALL apply the skill switch rule.

#### Scenario: Existing rows prevent the new collection revision
- **WHEN** a new version requires a field missing from existing rows
- **THEN** the collection stays held and managed skills stay off through interruption, resume and enable until resolution

#### Scenario: Upgrading a disabled pack keeps it disabled
- **WHEN** the owner upgrades a disabled pack whose v2 adds a second skill
- **THEN** both skills are switched off afterwards and the pack's state is `disabled`

### Requirement: A held part is a review item

A held part SHALL appear in the owner's review queue as an item of the registered `pack_part_held` family. The item SHALL name the pack, the part, both versions and the calls that resolve it. Opening one item SHALL show the base, the user's and the pack's versions as a bounded diff for that part.

#### Scenario: The item shows what changed
- **WHEN** upgrade holds the skill part
- **THEN** the owner's review queue lists one item with the calls that resolve it, and its context shows the diff

#### Scenario: A restricted reader can open the installed page
- **WHEN** a reader can open the page and lacks access to manage packs
- **THEN** the reader receives neither the held item nor its diff

### Requirement: Listing and opening held parts bounds work

Held lists SHALL read at most one page of pack records without opening archives. Lists SHALL filter by review state before limiting summaries. The held queue SHALL return a continuation when work remains, including after an empty page. Partial and unreadable results SHALL leave exact totals unknown. Opening or deciding one item SHALL use its own record. Detail SHALL show base text only when its hash matches the record.

#### Scenario: Only a later pack has a hold
- **WHEN** the owner lists open holds and the first page of pack records has none
- **THEN** the empty result gives a continuation that reaches the next page without reading the first page again

#### Scenario: The owner opens one of many held parts
- **WHEN** the owner lists held parts with a limit and opens one result
- **THEN** the list builds only enough summaries for that limit, and opening the result builds no unrelated summaries

#### Scenario: An open item follows dismissed items
- **WHEN** the owner requests one open item and the record lists two dismissed items before it
- **THEN** the list shows the open item

### Requirement: A held part resolves through a confirmed install or upgrade

The owner SHALL resolve a held part through a confirmed install or upgrade. Options SHALL include `take_pack`, `keep_mine` and, for mapped differences, `accept_differences`. Taking the pack SHALL apply its version to a created part. For a mapped collection, the plan SHALL bind the source, collection identity, current manifest and optional field names. Only clearing the hold in the pack record SHALL clear the review item.

#### Scenario: Records refuses the confirmed set
- **WHEN** Records checks the optional fields against current rows and refuses the revision
- **THEN** the part remains held and the operation adds no fields or retries with a subset

#### Scenario: Keeping the user's version
- **WHEN** the owner resolves a held skill part as `keep_mine`
- **THEN** the skill is unchanged, the record's base is the new version's hash, and the review item clears

#### Scenario: Keeping an unfixed mapped collection keeps the skills off
- **WHEN** the owner resolves a held mapped part as `keep_mine` while the collection still lacks a field that the pack declares
- **THEN** the record's base is the new version's hash, the part stays held, and the pack's skill stays off

#### Scenario: Taking the pack's version of a mapped collection
- **WHEN** the owner resolves a held mapped part as `take_pack`
- **THEN** only the proposed optional fields are added to the collection, and every other field and setting stays as the user had it

#### Scenario: One optional field prevents the revision
- **WHEN** Records refuses the confirmed set of optional fields
- **THEN** the whole set remains unapplied and the result explains how to resolve the hold

#### Scenario: Dismissing does not resolve
- **WHEN** the owner dismisses a `pack_part_held` item
- **THEN** the record still holds the part, and the next upgrade preview lists it as held

### Requirement: Disable never deletes data and enable restores

Disable and enable SHALL record a pending switch before changing skill statuses, and publish the final state after the writes settle. Retrying the same action SHALL finish a pending switch. Each action SHALL leave collections, rows, views, vocabulary entries and mapped skills unchanged.

#### Scenario: Disable keeps every row
- **WHEN** the owner disables the reading-list pack
- **THEN** the catalogue no longer lists the skill, a capture routed to a pack collection names no method, and every row of every pack collection reads in full

#### Scenario: Enable restores the workflow
- **WHEN** the owner enables the disabled pack and no mapped part is held
- **THEN** the skill carries the status its pack file declares, the catalogue lists it, and capture routing names it again

#### Scenario: A created skill moved
- **WHEN** a skill's recorded path no longer holds its identity and the published index verifies its new path
- **THEN** the switch applies to the moved page

#### Scenario: The move cannot yet be verified
- **WHEN** the current path cannot be verified
- **THEN** the switch stays pending and says how to resume

### Requirement: Export says which vault paths it finds

A folder path inside a vault with no managed prefix SHALL NOT be found by export. The result's `not_covered` SHALL say so, and the export SHALL still list a part's own sensitivity mark.

#### Scenario: A vault without a managed prefix
- **WHEN** a selected skill's body names a folder of the vault and the vault has no managed prefix
- **THEN** export does not refuse the path and the result's `not_covered` names the gap

### Requirement: Pack and vault text is read once, without shared values

Every pack part and vault page that a pack operation reads SHALL be refused when one YAML list or mapping is reached twice in its loaded value. The pack title SHALL be one line of at most 80 characters.

#### Scenario: An alias that a second parser would not accept
- **WHEN** a part's frontmatter holds a tab after a key and a chain of YAML aliases
- **THEN** preview refuses the part with `PACK_PART_INVALID` and writes nothing

### Requirement: An upgrade writes only the parts that its plan marks apply

The upgrade run SHALL write a part only when the confirmed plan marks that part apply. A part that decides apply later, or whose skill edit the page writer refuses, SHALL be held and the upgrade SHALL finish.

#### Scenario: A skill edit the page writer refuses
- **WHEN** a new version adds a field to an installed skill that the page writer refuses on edit
- **THEN** the upgrade holds that skill and finishes with the pack installed

### Requirement: Export reads a name however it is joined

Export SHALL read each string and each YAML key with every character that is not a letter, a digit or whitespace as a space, and SHALL match a name of two words or more that nothing separates, so a name inside a folder path, an id slug, a dotted file name, a possessive or an address is found as a name written in prose is. A one-word name of the owner SHALL be matched in the case it is registered in, and the result's `not_covered` SHALL say so.

#### Scenario: A run-together owner name
- **WHEN** a selected skill's body holds the owner's two-word name with nothing between the words
- **THEN** export refuses with an `owner_name` finding

### Requirement: Disable settles an unfinished install or upgrade

`pack.disable` SHALL accept a pack whose install or upgrade is unfinished. It SHALL drop the unfinished plan, switch the created skills off from the record alone, record which operation it dropped and keep every landed part.

#### Scenario: A stopped install that cannot finish is dropped
- **WHEN** an install stopped after some parts landed, and the same plan is refused again at the same step
- **THEN** `pack.disable` marks the pack disabled with no unfinished state, the skills that landed are off and the landed parts stay

#### Scenario: A dropped pack is not served half-installed
- **WHEN** `pack.enable` or a preview of the same version names a pack whose operation was dropped
- **THEN** it refuses, says the pack is not complete and names the raised-version `pack.upgrade`

### Requirement: Every stop of an unfinished operation names the way out

Every refusal that reports an unfinished install or upgrade SHALL name `pack.disable` as the way out when a rerun cannot finish it.

#### Scenario: A refusal at an unfinished install names the way out
- **WHEN** `pack.upgrade` or a preview is refused because an install is unfinished
- **THEN** the refusal says that `pack.disable` drops the unfinished operation

### Requirement: Disable does not depend on the kept source

Disable SHALL NOT depend on the kept source, so a missing or unverifiable kept source never leaves a skill on. When a created skill keeps a status that the owner set by hand, the result SHALL state whether that status leaves it on or off.

#### Scenario: Disable with the kept source gone
- **WHEN** the kept source of an installed pack is missing and the owner disables the pack
- **THEN** every created skill takes the off status and the result names the pack by its id

### Requirement: Export builds a pack from selected parts

`pack.export` SHALL package selected collections, skills and vocabulary with the pack metadata. It SHALL read no rows and remove system fields, identities, `storage` and skill `status`. Link substitution SHALL require an exact path or full reference with a uniquely verified destination in the selection.

#### Scenario: Export carries no identities or rows
- **WHEN** the owner exports the three reading-list collections and the skill
- **THEN** the zip holds manifests with symbols in place of identities, no rows, and no system-written keys

### Requirement: Export refuses what cannot travel or names the owner

Export SHALL write nothing when it finds a reference or `capture.method` naming a part outside the selection, a prose wiki link to a page outside the selection, a vault-only vocabulary key that a selected part uses and the selection lacks, the owner page's title or an alias in prose or a YAML string value, or a path that starts with the managed root's name, this vault's own host root or a drive letter. Each refusal SHALL name the part, the field or line, and the fix.

#### Scenario: The owner's name in a manifest body is refused
- **WHEN** a selected manifest's body names the owner page's title
- **THEN** export writes nothing and names the manifest, the line and the fix

#### Scenario: The owner's name in a skill description is refused
- **WHEN** a selected skill's frontmatter `description` names the owner page's title
- **THEN** export writes nothing and names the skill, the `description` field and the fix

#### Scenario: A link leaving the pack is refused
- **WHEN** a selected skill's body links to a vault page outside the selection
- **THEN** export writes nothing and says to add the page's part or remove the link

#### Scenario: A reference outside the selection is refused
- **WHEN** a selected collection references a collection that the selection leaves out
- **THEN** export writes nothing and says to add the referenced collection or remove the reference

### Requirement: Export lists what the user must accept

Export SHALL list, each with an id: a URL in prose or a YAML string value; a literal value in a saved-view filter; a title or alias, in prose or a YAML string value, of a page whose entity type carries the `self_identity` registry attribute; and an owner page that is `unidentified`, `ambiguous` or `unknown`, as an owner check that did not run. Export SHALL write only when the caller accepts every listed id.

#### Scenario: A saved-view literal needs acceptance
- **WHEN** a selected manifest's saved view filters on a literal author name
- **THEN** export lists the literal with an id and writes the zip only on a call that accepts that id

#### Scenario: An unknown owner is reported
- **WHEN** the owner identity cannot be read because the catalogue is not built yet
- **THEN** export lists that the owner check did not run, with an id

### Requirement: Export's name check reads prose and YAML values

Export SHALL run the existing name-mention matcher over prose and over every string value in frontmatter and manifest YAML, a skill's `description` included. It SHALL select the pages whose names it matches by the `self_identity` entity-type attribute, never by entry keys.

#### Scenario: The owner's name in a folder path refuses the export
- **WHEN** a selected skill sits in a folder named for the owner, or its id is a slug of the owner's name
- **THEN** export refuses with an `owner_name` finding at the manifest field that carries it

#### Scenario: A person's name in a manifest field description is listed
- **WHEN** a selected manifest's field `description` names a person page of the vault
- **THEN** export lists the name with an id

### Requirement: Export states its limit and writes one zip

Export SHALL state name-check limits, list incomplete checks, and read the owner's title and aliases directly. On success it SHALL name the zip at `<managed root>/_Packs/exports/<id>-<version>.zip`. Export SHALL stage the full zip before replacement. A readable replacement after a publication error SHALL report unknown durability. Cloud SHALL refuse before writing and name the self-hosted route.

#### Scenario: A clean export names its zip and its limit
- **WHEN** an export on a self-hosted vault finds nothing to refuse and the caller accepts every listed id
- **THEN** the result names the zip's path and each case that the check did not cover

#### Scenario: A Cloud cell refuses an export
- **WHEN** the owner asks a Cloud cell to export a pack
- **THEN** the cell writes no zip and says to export from a self-hosted vault that holds the selected parts

### Requirement: Packs come from a vault zip or the CLI

Remote surfaces SHALL accept a pack source only as a zip path inside the vault. They SHALL NOT read a host path and SHALL NOT take a held upload as a source. The CLI SHALL also accept a local folder or zip path, and SHALL refuse a pack folder inside managed knowledge. A pack kept inside a vault SHALL be a zip.

#### Scenario: A remote caller names a host path
- **WHEN** a call through MCP names a source path outside the vault
- **THEN** the operation refuses and says to store the zip in the vault with the existing upload flow and pass its path

#### Scenario: A pack zip in the vault exposes no skill
- **WHEN** a pack zip lies under `<managed root>/_Packs/`
- **THEN** the catalogue lists no skill from it, and preview reads it as a source

#### Scenario: A pack folder inside managed knowledge
- **WHEN** the CLI previews a pack folder that lies inside the vault's managed knowledge
- **THEN** preview refuses and says to keep the pack as a zip or move the folder out of the vault

### Requirement: Guidance packs and domain packs are one concept

The six shipped knowledge packs SHALL be guidance packs: packs whose only content is guidance, shipped with the product and refreshed by its release. Selecting a guidance pack SHALL copy nothing and SHALL write only the selection file, whose schema this change leaves as it is. The pack list SHALL read the selection file and the record of installed packs.

#### Scenario: An older release still reads the selection
- **WHEN** a release without domain packs opens a vault that holds an installed domain pack
- **THEN** it reads the same selected guidance packs as before

### Requirement: Pack operations sit on the two doors and are owner-only

The system SHALL expose `pack.list` and `pack.preview` on `inspect_memory`, and `pack.install`, `pack.upgrade`, `pack.disable`, `pack.enable` and `pack.export` on `manage_memory`. The CLI and REST SHALL reach the same leaf. Each operation SHALL require owner authority and whole-vault access under the connector ceiling.

The owner SHALL be able to page through installed packs with `pack.list`. Each page SHALL show state, identify incomplete results and provide a cursor when more entries remain.

#### Scenario: More packs than bootstrap can show
- **WHEN** bootstrap reports a partial list and the owner follows the connector's continuation
- **THEN** the owner can discover every installed pack without opening setup or downloading a source

#### Scenario: A guest cannot install
- **WHEN** a principal that is not the owner calls `pack.install`
- **THEN** the call is refused and writes nothing

#### Scenario: A scoped owner cannot access whole-vault packs
- **WHEN** the owner connects through a client whose ceiling covers only part of the vault
- **THEN** the client cannot manage packs, list installed packs, or read their held parts

### Requirement: Pack state is owner-only at the egress boundary

The record, the kept sources and the export ZIPs under `<managed root>/_Packs` SHALL be released only to a caller with whole-corpus access: raw authority and the connector ceiling. A ZIP and a kept source hold text copied from pages that governance may withhold, and the record names such pages. The guidance-pack selection file beside them SHALL stay readable.

#### Scenario: A restricted audience cannot download an export
- **WHEN** governance withholds the skills from an audience and the owner exports one
- **THEN** that audience's download of the ZIP, the kept sources and the record is refused, and the owner's is allowed

### Requirement: Pack results lead with their outcome

Each pack result SHALL lead with a short outcome that an agent can repeat to the user, and SHALL keep codes, digests, hashes and per-part detail in a marked diagnostics part. Each refusal SHALL name exactly what to change. A preview result SHALL tell the agent to show the full skill text and additions, then wait for the owner to approve that plan.

#### Scenario: A plain request disables a pack
- **WHEN** an agent with no hint is asked to turn off the reading list but keep the data
- **THEN** it can reach `pack.disable` by name, and the result's first sentence says what was switched off and that the data stays

### Requirement: Pack operations stay bounded on a large vault

Pack operations SHALL run on request. Preview SHALL read the pack, provenance and enrolled store ownership proof by keyed lookup without page walks or row reads. Export SHALL read selected parts, the identified owner page and bounded candidates from published name indexes. Only guarded revisions SHALL check rows. Install, upgrade and status switches SHALL check the request budget between durable writes.

#### Scenario: A switch pauses near the request deadline
- **WHEN** a status change lands and the request has no time for another write
- **THEN** the result names the pending operation and tells the caller how to retry the same call to complete the remaining changes

#### Scenario: Preview on a large vault
- **WHEN** an owner previews a pack in a vault whose collections hold 100,000 rows
- **THEN** preview reads no row and its lookups do not grow with the row count or the page count
