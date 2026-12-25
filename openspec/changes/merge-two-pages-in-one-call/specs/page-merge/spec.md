## ADDED Requirements

### Requirement: A merge archives one page and records it on the other in one commit

A merge SHALL keep one page and move the other to an `_archive` folder beside it, in one commit. That commit SHALL set the merged page's status to archived, name the kept page in its `superseded_by`, link the kept page in its first line, add its title and aliases to the kept page's aliases, and add a `merged_from` entry to the kept page. The entry SHALL hold the merged page's id, title and paths, the operation and what was added. A merge SHALL NOT delete a page.

#### Scenario: The hand merge moves a page with `merged_into`

- **WHEN** `files.move` moves the page "Bryony" to `_archive` with `merged_into` naming "Bryony Vale"
- **THEN** "Bryony Vale" holds the alias "Bryony" and one `merged_from` entry
- **AND** the archived page keeps its text and its memory id, below a first line that links "Bryony Vale"

#### Scenario: The merge stops halfway

- **WHEN** the commit of a merge fails, or the server stops before it
- **THEN** both pages hold the bytes and the paths that they had before

### Requirement: A merge rewrites no other page

A merge and its undo SHALL change only the two pages, also when `files.move` makes them. A link, a Records row or a plan item elsewhere that names the merged page SHALL keep its bytes and SHALL resolve through the claims of the kept page. A move preview SHALL give it the outcome `unchanged: resolves via prior path`. The state of such a page SHALL NOT stop a merge or an undo.

#### Scenario: A linking page is edited after the merge

- **WHEN** a page that links "Bryony" is edited after the merge, and the merge is undone
- **THEN** the undo succeeds and the link leads to "Bryony"

#### Scenario: A Records row cites the merged page

- **WHEN** a Records row links the merged page
- **THEN** the row's bytes do not change
- **AND** `cited_by` of the kept page lists that row

### Requirement: Old addresses of a merged page lead to the kept page

Each path, file name and title that a `merged_from` entry names SHALL be a merge claim of the kept page. A merge claim SHALL follow the visibility and reservation rules of a prior path, and SHALL be read from the same derived table. A live page at the path SHALL win over the claim. The commit that writes the entry SHALL write its rows in that table.

#### Scenario: A link by the old name

- **WHEN** a page links `[[Bryony]]` and "Bryony" was merged into "Bryony Vale"
- **THEN** the link resolves to "Bryony Vale", in the Python reader and in the native read engine

### Requirement: An old name keeps its links when a second person takes it

A link by a merged name SHALL be tried against a live file name first, then against the merge claims, then against live titles. A page that gets a merged name as its title SHALL NOT take a link that was written for the merged page. When a read or a new write gives a bare name that a merge claim and a live title both hold, the answer SHALL name both pages.

#### Scenario: A second person has the old name

- **WHEN** "Bryony" was merged into "Bryony Vale", and a page for a second person with the title "Bryony" is created
- **THEN** a `[[Bryony]]` link from before still resolves to "Bryony Vale"
- **AND** `read_page` with the name "Bryony" names both pages

### Requirement: Only a merge writes the merge record

Only a merge, its undo and the move that returns the merged page SHALL write `merged_from`. Every other writer SHALL refuse a caller-supplied change to it with `LINEAGE_PROTECTED`. A vault overlay SHALL NOT declare the field.

#### Scenario: A forged entry

- **WHEN** a caller creates a note whose `merged_from` names another page
- **THEN** the create refuses with `LINEAGE_PROTECTED` and writes nothing

### Requirement: A merged page can be merged again without a chain

When a kept page is merged into a third page, the third page SHALL take over each `merged_from` entry of the kept page. Every old address SHALL then lead to the third page in one step. A merge of two addresses that already lead to one page SHALL change nothing and say that they are one page.

#### Scenario: Two merges in a row

- **WHEN** "Bryony" was merged into "Bryony Vale", and "Bryony Vale" is merged into "B. Vale"
- **THEN** the memory id of "Bryony" leads to "B. Vale"
- **AND** only "B. Vale" claims it

### Requirement: One call merges two pages

`curation.merge` SHALL take two pages, the page to keep, a fingerprint and a reason. Without a fingerprint it SHALL change nothing and return the question and the ready call. With the current fingerprint it SHALL do the whole merge. The fingerprint SHALL bind the two memory ids, the titles, the types and whether the pair is recorded as two people. It SHALL NOT bind the text of the pages.

#### Scenario: One yes

- **WHEN** the person answers yes to an offer and the assistant sends its call
- **THEN** that one call merges the pages and answers with the result and a ready undo call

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

### Requirement: Moved units keep their references

A moved unit SHALL keep its id and its anchor. When the kept page already uses that anchor, the moved unit SHALL get a new one. After `curation.merge`, a reference to a unit through the merged page SHALL lead to that unit on the kept page.

#### Scenario: Two units with one anchor

- **WHEN** both pages hold a unit with the anchor `job`
- **THEN** the kept page's unit keeps `job` and the moved unit gets another anchor
- **AND** a reference to `job` on the merged page opens the moved unit

### Requirement: A merge never widens or silently narrows who can read

The kept page SHALL take the sensitivity classes of both pages. A merge SHALL be refused when the access rules of the two pages differ. A caller who may not see both pages SHALL get the answer that a missing page gets, and SHALL get no offer.

#### Scenario: One page is shared

- **WHEN** another person can read "Bryony" and cannot read "Bryony Vale"
- **THEN** the owner's merge is refused, names the difference and changes nothing

#### Scenario: A caller sees one of the pages

- **WHEN** a connection that may read only "Bryony" names both pages in a merge
- **THEN** the answer equals the answer for a page that does not exist

### Requirement: A merge joins only pages of one kind

A merge SHALL accept two compiled pages of the same note type and, for entities, the same entity type. It SHALL refuse Sources, Evidence, a profile page and a result above the page size limit. It SHALL refuse a page whose file changed on disk. Each refusal SHALL come before any write and SHALL say what to change.

#### Scenario: A person and an organisation

- **WHEN** a merge names a person page and an organisation page
- **THEN** it refuses, and the answer says to correct the type of one page first

### Requirement: One call undoes a merge

`curation.revert` SHALL undo a merge in one call. The merged page SHALL always return with the bytes it had, at its old path or, when a file has taken that path, under a numbered name. The kept page SHALL lose the block, and the relations, list values and aliases that the entry lists. A fact added to the kept page since then SHALL stay, and the reply SHALL list it. Only when the archived page itself is gone SHALL the undo change nothing and say so.

#### Scenario: An undo two weeks later

- **WHEN** a fact was added to "Bryony Vale" after the merge, and the merge is undone
- **THEN** "Bryony" is back with its old bytes, and its old links and memory id lead to it
- **AND** "Bryony Vale" keeps the new fact, and the reply lists it

#### Scenario: The kept page was merged again

- **WHEN** "Bryony Vale" was later merged into "B. Vale", and the first merge is undone
- **THEN** "Bryony" is back, and "B. Vale" loses the lines and the entry that came from it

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

### Requirement: An offer to the person needs a shared name and a second sign

Two active pages of one entity type SHALL be offered as one to the person only when a name or alias of one contains a name of the other in whole words, and a second sign holds. The second sign SHALL be one of these: the page with the shorter name mentions or plainly links the longer name, or both pages hold one e-mail address, phone number or handle that no third entity page holds. A typed relation between the pages SHALL prevent the offer.

#### Scenario: A short name and a full name

- **WHEN** the page "Bryony" holds the handle `@bvale`, "Bryony Vale" holds it too, and no other entity page does
- **THEN** the two pages are offered as one

#### Scenario: Two people with one first name

- **WHEN** the pages are "Bryony Vale" and "Bryony Hale"
- **THEN** no offer is made

#### Scenario: Two longer names

- **WHEN** the page "Bryony" mentions "Bryony Vale" and "Bryony Hale", and shares no contact value with either
- **THEN** no offer is made

### Requirement: A pair with one sign goes to the assistant

When only the shared name holds and exactly one longer name exists, the item SHALL go to the assistant and not to the person. It SHALL carry a call that returns both pages, and SHALL say to ask the person only when the pages hold a second sign. When the assistant answers that it found nothing, the item SHALL stay closed until a second sign appears that needs no assistant.

#### Scenario: Only the first name is shared

- **WHEN** the pages are "Bryony" and "Bryony Vale", no other name contains "Bryony", and nothing else joins the pages
- **THEN** the item asks the assistant to read both pages and holds no sentence for the person

#### Scenario: The assistant finds nothing

- **WHEN** the assistant answers that it found nothing, and both pages later gain the same handle
- **THEN** the pair is offered to the person once

### Requirement: The search for a second page is bounded

The search SHALL read keyed name lookups, at most five candidate pages and at most eight contact values, whatever the size of the vault. It SHALL run after the commit of a write, and its failure SHALL NOT change the result of the write. A request SHALL NOT scan the vault for pairs. Pairs that existed before the feature SHALL be found by background work in slices.

#### Scenario: A write in a large vault

- **WHEN** an entity page is written in a vault of 100,000 pages
- **THEN** the search reads no more rows than its limits allow

### Requirement: A no is remembered

When the person says that the two pages are two people, the pair SHALL NOT be offered or checked again, whatever is written on either page. The undo of a merge SHALL count as that answer. The decision SHALL bind the two memory ids. An answer of not now, or no answer, SHALL silence the offer for 30 days. A merge that the person asks for by name SHALL still run.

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
