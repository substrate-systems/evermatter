## ADDED Requirements

### Requirement: A merge archives one page and records it on the other in one commit

A merge SHALL keep one page and move the other to an `_archive` folder beside it, in one commit, and SHALL delete nothing. That commit SHALL first give an id to a page without one. It SHALL set the merged page's status to archived, name the kept page in its `superseded_by` and in a notice as its first line, add its title and aliases to the kept page's aliases, and add a `merged_from` entry to the kept page.

#### Scenario: The hand merge moves a page with `merged_into`

- **WHEN** `files.move` moves the page "Bryony" to `_archive` with `merged_into` naming "Bryony Vale"
- **THEN** "Bryony Vale" holds the alias "Bryony" and one `merged_from` entry
- **AND** the archived page keeps its text and its memory id, below a notice that links "Bryony Vale"

#### Scenario: A page has no id

- **WHEN** "Bryony" has no memory id and is merged into "Bryony Vale"
- **THEN** the archived page and the `merged_from` entry hold the same new id

#### Scenario: The merge stops halfway

- **WHEN** the commit of a merge fails, or the server stops before it
- **THEN** both pages hold the bytes and the paths that they had before

### Requirement: Only a merge writes the merge record

The `merged_from` entry SHALL hold the merged page's id and title, each path that it claimed, also by a relayout record, and its archive path. It SHALL hold all that the undo needs: the merge's call and time, the prior fields, the hashes of both pages, what was added, and the changed anchors. Only a merge and its undo SHALL write it. Every other writer SHALL refuse a caller-supplied change with `LINEAGE_PROTECTED`. A vault overlay SHALL NOT declare the field.

#### Scenario: A forged entry

- **WHEN** a caller creates a note whose `merged_from` names another page
- **THEN** the create refuses with `LINEAGE_PROTECTED` and writes nothing

### Requirement: A merge shows no page to a new reader

No merge, by `files.move` too, SHALL put a page's title, alias, path or id where somebody who may not see that page can read it. Both pages SHALL get the sensitivity classes of both, and the reply SHALL name each added class. The merge SHALL be refused when different people or connections could then read the two pages, judged as the commit would write them. A caller who may not see both pages SHALL get the answer that a missing page gets, and no offer.

#### Scenario: One page is shared

- **WHEN** a folder is shared with another person, and of the two pages only "Bryony" is in it
- **THEN** the owner's merge is refused, names the difference and changes nothing

#### Scenario: One page has a class

- **WHEN** one of the two pages holds the class `health`, whichever of them is kept, and `files.move` merges them
- **THEN** both pages hold the class, and the reply says so
- **AND** a connection that may not read that class finds neither page's title, alias, path or id

#### Scenario: A caller sees one of the pages

- **WHEN** a connection that may read only "Bryony" names both pages in a merge
- **THEN** the answer equals the answer for a page that does not exist

### Requirement: A merge joins only pages of one kind

Every merge, by `files.move` too, SHALL accept only two compiled pages of the same note type and, for entities, the same entity type. It SHALL refuse Sources, Evidence, a profile page and a page whose file changed on disk. `curation.merge` SHALL also refuse a result above the page size limit. Each refusal SHALL come before any write and SHALL say what to change.

#### Scenario: A person and an organisation

- **WHEN** a merge names a person page and an organisation page
- **THEN** it refuses, and the answer says to correct the type of one page first

### Requirement: A merge rewrites no other page

A merge and its undo SHALL change only the two pages, also when `files.move` makes them. A link, a Records row or a plan item elsewhere that names the merged page SHALL keep its bytes. A move preview SHALL give it the outcome `unchanged: resolves via prior path`. The state of such a page SHALL NOT stop a merge or an undo.

#### Scenario: A linking page is edited after the merge

- **WHEN** a page that links "Bryony" is edited after the merge, and the merge is undone
- **THEN** the undo succeeds and the link leads to "Bryony"

#### Scenario: A Records row cites the merged page

- **WHEN** a Records row links the merged page
- **THEN** the row's bytes do not change
- **AND** `cited_by` of the kept page lists that row

### Requirement: Every link that resolves before a merge resolves after it

A link that led to the merged page SHALL lead to the kept page. Each path, file name and title in a `merged_from` entry SHALL be a merge claim, which matches as a live name does: by full path, by file name, by title without regard to case, and by trailing path. A claim SHALL follow the visibility and reservation rules of a prior path. A live page at the same path or file name SHALL win over it. The merge commit SHALL write the claim's derived rows.

#### Scenario: Each form of a link

- **WHEN** "People/Bryony" was merged into "Bryony Vale", and pages link `[[Bryony]]`, `[[bryony]]`, `[[People/Bryony]]` and the full path
- **THEN** each link resolves to "Bryony Vale", in the Python reader and in the native read engine

#### Scenario: A live page has the trailing path

- **WHEN** a link by trailing path fits a live page and a merge claim
- **THEN** it resolves to the live page

### Requirement: An old name keeps its links when a second person takes it

A link by a merged name SHALL be tried against live file names first, then against the merge claims, then against live titles. Of two merge claims on one name, the older SHALL win. A page that gets a merged name as its title SHALL NOT take a link that was written for the merged page. When a read or a new write gives a bare name that a merge claim and a live title both hold, the answer SHALL name both pages.

#### Scenario: A second person has the old name

- **WHEN** "Bryony" was merged into "Bryony Vale", and a page for a second person with the title "Bryony" is created
- **THEN** a `[[Bryony]]` link from before still resolves to "Bryony Vale"
- **AND** `read_page` with the name "Bryony" names both pages

#### Scenario: The second person is merged too

- **WHEN** the page of the second "Bryony" is later merged into "Bryony Hale"
- **THEN** a `[[Bryony]]` link still resolves to "Bryony Vale"

### Requirement: A reference to a fact opens that fact

After a merge, a reference to a fact through the merged page SHALL open the same fact on the kept page, in files and in the store. The `merged_from` entry SHALL map each anchor or derived reference that differs there, also for a fact that was skipped as a duplicate. When the kept page does not hold the fact, the reference SHALL open the page and say so. It SHALL NOT open another fact. After the undo it SHALL open the fact on the returned page.

#### Scenario: Two facts with one anchor

- **WHEN** both pages hold a fact with the anchor `job`, and `curation.merge` joins them
- **THEN** the kept page's fact keeps `job`, and the moved fact keeps its id and gets another anchor
- **AND** a reference to `job` on the merged page opens the moved fact

#### Scenario: A skipped duplicate

- **WHEN** the merged page holds a fact as `job`, and the kept page holds the same fact as `work`
- **THEN** a reference to `job` on the merged page opens `work` on the kept page

#### Scenario: A hand merge left a fact behind

- **WHEN** a hand merge did not copy the fact `job`, and the kept page has its own fact `job`
- **THEN** a reference to `job` on the merged page opens the kept page and says that it does not hold the fact

### Requirement: A merged page can be merged again without a chain

When a kept page is merged into a third page, the third page SHALL take over each `merged_from` entry of the kept page, with its anchors brought up to date. Every old address SHALL then lead to the third page in one step. A merge of two addresses that already lead to one page SHALL change nothing and say that they are one page.

#### Scenario: Two merges in a row

- **WHEN** "Bryony" was merged into "Bryony Vale", and "Bryony Vale" is merged into "B. Vale"
- **THEN** the memory id of "Bryony" leads to "B. Vale"
- **AND** only "B. Vale" claims it

### Requirement: Merges are undone in reverse order

An undo SHALL restore exactly what stood before the merge, apart from sensitivity classes and text written later. Only the latest merge that the kept page took part in, as kept or as merged page, SHALL be undone. The undo of an earlier one SHALL change nothing, name the later merges and give the undo call of the latest, marked as a step towards the earlier one.

#### Scenario: Two pages were merged into one

- **WHEN** "Bryony" and then "B. Vale" were merged into "Bryony Vale", and the undo of the first merge is asked
- **THEN** nothing changes, and the answer names the merge of "B. Vale" and holds its undo call

#### Scenario: The later merge of a chain is undone

- **WHEN** "Bryony" was merged into "Bryony Vale", that page into "B. Vale", and the later merge is undone
- **THEN** the old addresses of "Bryony" lead to "Bryony Vale", and "B. Vale" claims neither page
- **AND** the first merge can now be undone

### Requirement: An undo on the way to an earlier merge is no answer

An undo that is marked as a step towards an earlier merge SHALL record no answer about its pair. Its reply SHALL give the ready call that merges the pair again. When a later merge cannot be undone because its archived page is gone, the undo of an earlier one SHALL say so and change nothing.

#### Scenario: Only the first merge was wrong

- **WHEN** "Bryony" was merged into "Bryony Vale", that page into "B. Vale", and the person wants "Bryony" back
- **THEN** both undos run in reverse order, and only the pair "Bryony" and "Bryony Vale" is recorded as two people
- **AND** the first reply gives the call that merges "Bryony Vale" and "B. Vale" again

### Requirement: An undo brings the merged page back

The merged page SHALL return with the bytes that it had before the merge, apart from its sensitivity classes and an id that the merge gave. When the archived page was edited since, the edited text SHALL return without the notice and with its prior fields, and the reply SHALL say so.

#### Scenario: The archived page was edited

- **WHEN** a line was added to the archived page "Bryony" after the merge, and the merge is undone
- **THEN** "Bryony" is back with that line and without the notice, and the reply says that it was edited

### Requirement: An undo takes no sensitivity class away

After an undo, each of the two pages SHALL hold the sensitivity classes that either of them held just before it. The reply SHALL name each class that a page did not have before the merge, and how to remove it.

#### Scenario: The merge added a class

- **WHEN** "Bryony" holds the class `health`, was merged into "Bryony Vale" by either command, and the merge is undone
- **THEN** both pages hold the class, and the reply names it for "Bryony Vale" with the way to remove it

#### Scenario: A class came after the merge

- **WHEN** the kept page got the class `health` after the merge, somebody edited the archived page, and the merge is undone
- **THEN** the returned page holds the class too, and the reply says so

### Requirement: One call merges two pages

`curation.merge` SHALL take two pages, the page to keep, a fingerprint and a reason. Without a fingerprint it SHALL change nothing and return the ready call and the question, to be skipped when the person already said that the pages are one. With the current fingerprint it SHALL do the whole merge. The fingerprint SHALL bind the two memory ids, or the path of a page without one, the titles, the types and whether the pair is recorded as two people. It SHALL NOT bind the text of the pages.

#### Scenario: One yes

- **WHEN** the person answers yes to an offer and the assistant sends its call
- **THEN** that one call merges the pages and answers with the result and a ready undo call

#### Scenario: The person says it unprompted

- **WHEN** the person says that "Bryony" and "Bryony Vale" are the same, and no offer was made
- **THEN** the assistant sends the ready call of the first answer without a question

#### Scenario: A page is edited between the offer and the yes

- **WHEN** a fact is added to one of the two pages after the offer, and the assistant then sends the offered call
- **THEN** the merge runs and the kept page holds the new fact

### Requirement: The better-connected page is kept unless the person chooses

`curation.merge` SHALL keep the page with more inbound links by default. When they are equal it SHALL keep the page with more dated facts, and then the older page. The question SHALL name the kept page. `keep` SHALL let the person choose the other. The kept page's title SHALL NOT change.

#### Scenario: The person chooses the other page

- **WHEN** the offer keeps "Bryony Vale" and the person asks to keep "Bryony"
- **THEN** the same call with `keep` naming "Bryony" keeps that page, and "Bryony Vale" becomes its alias

### Requirement: Merged text stands in one block

`curation.merge` SHALL put all text that only the merged page holds into one block at the end of the kept page. The heading of the block SHALL name the merged page and the day of the merge. Each fact SHALL be whole, with its date and its category. A fact that the kept page already holds SHALL NOT be repeated. The merge SHALL NOT change a line that the kept page held before.

#### Scenario: A page with sections and a summary

- **WHEN** "Bryony" with a summary and three sections is merged into "Bryony Vale"
- **THEN** the kept page ends with one section named `From "Bryony"` and the day, which holds them in their order
- **AND** every line above it is as before

### Requirement: Relations and list values are carried outside the block

A typed relation of the merged page SHALL go to the relations section of the kept page, and its tags and list values SHALL join the kept page's fields. The `merged_from` entry SHALL list each of them. A relation or link that the store already holds SHALL NOT be questioned again. A relation between the two pages SHALL be left out and named in the reply.

#### Scenario: A relation to a third person

- **WHEN** "Bryony" holds the relation "knows" to a third person
- **THEN** "Bryony Vale" holds it after the merge, and the entry lists it

#### Scenario: Plain links are carried

- **WHEN** the merged page holds a plain link that the kept page lacks
- **THEN** the block holds it and no `PLAIN_LINK_REFUSED` answer comes

### Requirement: Two values are both kept and named

When the pages hold different values for one field, the kept page's value SHALL stay. The other value SHALL become a dated fact in the block. Two facts with the same category and label SHALL both stay with their dates. The reply SHALL give the two values themselves, in words that the person knows, and SHALL NOT give a field name in place of them.

#### Scenario: Two e-mail addresses

- **WHEN** one page holds the address `bryony@example.org` and the other `b.vale@example.org`
- **THEN** the kept page holds both with their dates
- **AND** the reply says that two e-mail addresses are kept and gives both

### Requirement: One call undoes a merge

`curation.revert` SHALL undo a merge in one call. The merged page SHALL return to its old path or, when a file has taken that path, to a numbered name. The kept page SHALL lose the block. A fact added to the kept page since the merge SHALL stay, and the reply SHALL list it. When the archived page itself is gone, the undo SHALL change nothing and say so.

#### Scenario: An undo two weeks later

- **WHEN** a fact was added to "Bryony Vale" after the merge, and the merge is undone
- **THEN** "Bryony" is back with its old bytes, and its old links, memory id and fact references lead to it
- **AND** "Bryony Vale" keeps the new fact, and the reply lists it

### Requirement: The merged page's old name finds its undo

`curation.revert` SHALL also accept the merged page by its old memory id, short id, name or path. It SHALL then change nothing and return the ready undo call of each merge that fits and that the caller may see.

#### Scenario: A later chat

- **WHEN** a later chat, which never saw the merge, sends `curation.revert` with the name "Bryony"
- **THEN** nothing changes, and the answer holds the call that brings "Bryony" back

### Requirement: Copied lines in use stay after an undo

An undo SHALL leave a copied line on the kept page when the line was edited since the merge, or when a later fact replaces it or refers to it. The reply SHALL list each such line in plain words. Such a line SHALL NOT stop the undo.

#### Scenario: A copied line was edited

- **WHEN** a line in the block was edited, and the merge is undone
- **THEN** "Bryony" is back with its old bytes
- **AND** the edited line stays on "Bryony Vale", and the reply says so

#### Scenario: A later fact replaces a copied one

- **WHEN** a new address on "Bryony Vale" replaced an address that the merge copied, and the merge is undone
- **THEN** both addresses stay on "Bryony Vale", and the reply names the copied one

### Requirement: A merge reply leads with a plain sentence

The reply of a merge and of its undo SHALL start with a sentence that the assistant can repeat as it is. The sentence SHALL name both pages and say that nothing was deleted. Run ids and fingerprints SHALL stand in the diagnostics part.

#### Scenario: The merge is done

- **WHEN** a merge completes
- **THEN** the first field of the reply says that "Bryony" is now part of "Bryony Vale", gives any two values that are both kept, and says that the old page can be brought back

### Requirement: Only a shared contact value brings an offer to the person

Two active pages of one entity type SHALL be offered as one to the person only when a name or alias of one contains a name of the other in whole words, and both hold one e-mail address, phone number or handle that no third entity page holds. A mention or a link SHALL NOT bring an offer. A name that fits two longer names SHALL bring neither an offer nor a check. A typed relation between the pages SHALL prevent both.

#### Scenario: A short name and a full name

- **WHEN** the page "Bryony" holds the handle `@bvale`, "Bryony Vale" holds it too, and no other entity page does
- **THEN** the two pages are offered as one

#### Scenario: Two people with one first name

- **WHEN** the pages are "Bryony Vale" and "Bryony Hale"
- **THEN** no offer is made

#### Scenario: Two longer names

- **WHEN** the pages are "Bryony", "Bryony Vale" and "Bryony Hale"
- **THEN** "Bryony" is in no offer and in no check, whatever it shares with either

### Requirement: A pair that only a name joins goes to the assistant

When a name joins a pair and no shared contact value does, the item SHALL go to the assistant and not to the person. It SHALL carry a call that returns both pages and, as a hint, a line that mentions or links the other page. It SHALL say to ask the person only when both pages describe one person. When the assistant answers that it found nothing, the item SHALL stay closed until the pages share a contact value.

#### Scenario: Only the first name is shared

- **WHEN** the pages are "Bryony" and "Bryony Vale", no other name contains "Bryony", and nothing else joins the pages
- **THEN** the item asks the assistant to read both pages and holds no sentence for the person

#### Scenario: One page names the other as a relative

- **WHEN** the page "Bryony" says "cousin of Bryony Vale"
- **THEN** the item goes to the assistant with that line as a hint, and holds no sentence for the person

#### Scenario: The assistant finds nothing

- **WHEN** the assistant answers that it found nothing, and both pages later gain the same handle
- **THEN** the pair is offered to the person once

### Requirement: The search for a second page is bounded

The search SHALL read keyed name lookups, at most five candidate pages and at most eight contact values, whatever the size of the vault. It SHALL run after the commit of a write, and its failure SHALL NOT change the result of the write. A request SHALL NOT scan the vault for pairs. Pairs that existed before the feature SHALL be found by background work in slices.

#### Scenario: A write in a large vault

- **WHEN** an entity page is written in a vault of 100,000 pages
- **THEN** the search reads no more rows than its limits allow

### Requirement: A no is remembered

When the person says that the two pages are two people, the pair SHALL NOT be offered or checked again, whatever is written on either page. The undo of a merge SHALL count as that answer, unless it is only a step towards an earlier merge. The decision SHALL bind the two pages as the review item does. An answer of not now, or no answer, SHALL silence the offer for 30 days. A merge that the person asks for by name SHALL still run.

#### Scenario: Two people

- **WHEN** the person says that "Bryony" and "Bryony Vale" are two people, and both pages later gain the same handle
- **THEN** no offer is made

#### Scenario: A merge was undone

- **WHEN** a merge is undone
- **THEN** the pair is not offered again

### Requirement: The offer is one plain question, asked once

An offer SHALL carry one sentence that names both pages, says which one is kept, and says that nothing is deleted and that the old page can be brought back. It SHALL also carry the ready call. A reply SHALL carry at most one offer and, beside it, no other question about who a page is. The offer SHALL say to ask once per conversation, and never in a crisis or an agent-only session.

#### Scenario: A write touches one of the pages

- **WHEN** the assistant adds a fact to "Bryony" while the pair is open
- **THEN** the reply carries the offer once and no `entity_candidate`

#### Scenario: Suggestions are off

- **WHEN** `structural_suggestions` is `off`
- **THEN** no reply carries the offer

### Requirement: A recall carries the whole offer

When a recall reaches one page of an open pair and no dated item is due there, `relevant_due_refs` SHALL carry the item with its sentence or check and its ready call, in the compact reply as well. Python and the native read engine SHALL give the same item. The item SHALL be served only when the caller may see both pages, and both SHALL be recorded as released.

#### Scenario: A recall reaches one of the pages

- **WHEN** a recall reaches "Bryony Vale" while the pair is open
- **THEN** the item holds the question and a call that can be sent as it is
- **AND** the release record names "Bryony" and "Bryony Vale"
