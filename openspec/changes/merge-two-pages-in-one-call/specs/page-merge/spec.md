## ADDED Requirements

### Requirement: A merge archives one page and records it on the other in one commit

A merge SHALL keep one page and move the other to an `_archive` folder beside it, in one commit. That commit SHALL set the merged page's status to archived, name the kept page in its `superseded_by`, add its title and aliases to the kept page's aliases, and add a `merged_from` entry to the kept page. The entry SHALL hold the merged page's memory id, title, current path, earlier paths and the operation. A merge SHALL NOT delete a page.

#### Scenario: The hand merge moves a page with `merged_into`

- **WHEN** `files.move` moves the page "Bryony" to `_archive` with `merged_into` naming "Bryony Vale"
- **THEN** "Bryony Vale" holds the alias "Bryony" and one `merged_from` entry
- **AND** the archived page keeps its text and its memory id

#### Scenario: The commit fails

- **WHEN** the commit of a merge fails
- **THEN** both pages hold the bytes and the paths that they had before

### Requirement: Old addresses of a merged page lead to the kept page

Each path, file name and title that a `merged_from` entry names SHALL be a merge claim of the kept page. A merge claim SHALL follow the resolution, visibility and reservation rules of a prior path, and SHALL be read from the same derived table. A live page that holds the path, file name or title SHALL win over a claim. The commit that writes the entry SHALL write its rows in that table.

#### Scenario: A link by the old name

- **WHEN** a page links `[[Bryony]]` and "Bryony" was merged into "Bryony Vale"
- **THEN** the link resolves to "Bryony Vale", in the Python reader and in the native read engine

#### Scenario: A new page takes the old name

- **WHEN** a new live page has the title "Bryony" after the merge
- **THEN** `[[Bryony]]` resolves to the new page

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

A merge SHALL keep the page with more inbound links by default. When they are equal it SHALL keep the page with more dated facts, and then the older page. The question SHALL name the kept page. `keep` SHALL let the person choose the other. The kept page's title SHALL NOT change.

#### Scenario: The person chooses the other page

- **WHEN** the offer keeps "Bryony Vale" and the person asks to keep "Bryony"
- **THEN** the same call with `keep` naming "Bryony" keeps that page, and "Bryony Vale" becomes its alias

### Requirement: A merge carries everything that only the merged page holds

A merge SHALL copy each section, unit, relation, plain link, tag and list value that the kept page lacks. A section SHALL go to the section with the same heading, or else to the end. A line that the kept page already holds SHALL NOT be repeated. A relation or link that the store already holds SHALL NOT be questioned again. A relation between the two pages SHALL be left out and named in the reply.

#### Scenario: Plain links are carried

- **WHEN** the merged page holds a plain link that the kept page lacks
- **THEN** the merge copies it and no `PLAIN_LINK_REFUSED` answer comes

#### Scenario: Records rows keep their bytes

- **WHEN** a Records row links the merged page
- **THEN** the row's bytes do not change
- **AND** `cited_by` of the kept page lists that row

### Requirement: Two values are both kept and named

When the pages hold different values for one field, the kept page's value SHALL stay. The other value SHALL become a dated observation on the kept page that links the merged page. Two units with the same category and label SHALL both stay with their dates. The reply SHALL name each field and label that has two values.

#### Scenario: Two e-mail addresses

- **WHEN** each page holds a contact unit labelled `email` with a different address
- **THEN** the kept page holds both units with their dates
- **AND** the reply names `email` as having two values

### Requirement: Moved units keep their references

A moved unit SHALL keep its id and its anchor. When the kept page already uses that anchor, the moved unit SHALL get a new one. A reference to the unit through the merged page SHALL lead to the unit on the kept page.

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

### Requirement: A stopped merge leaves no broken address

After the first commit of a merge, every old address SHALL lead to the kept page. Links in other pages SHALL then be rewritten in batches within the request's time budget. The same call made again SHALL finish the rewriting. Append-only pages and Records rows SHALL keep their bytes.

#### Scenario: The server stops halfway

- **WHEN** the server stops after the first commit and before all links are rewritten
- **THEN** every link and memory id of the merged page leads to the kept page
- **AND** the same call finishes the rewriting without a second copy of any line

### Requirement: One call undoes a merge

`curation.revert` SHALL undo a merge in one call. The merged page SHALL return to its path with the bytes it had. The kept page SHALL lose the lines, aliases and field values that the merge added. A fact added to the kept page since then SHALL stay, and the reply SHALL list it. Links that the merge rewrote SHALL lead to the returned page again.

#### Scenario: An undo two weeks later

- **WHEN** a fact was added to "Bryony Vale" after the merge, and the merge is undone
- **THEN** "Bryony" is back with its old bytes, links and memory id
- **AND** "Bryony Vale" keeps the new fact, and the reply lists it

### Requirement: An undo that cannot be exact changes nothing

An undo SHALL refuse when a line that the merge wrote was edited since, when a live page took the old path, or when a later merge took over the kept page. The refusal SHALL name each such line, page or merge.

#### Scenario: A merged line was edited

- **WHEN** a line that the merge copied to the kept page was edited, and the merge is undone
- **THEN** the undo refuses, names that line and changes no page

### Requirement: A merge reply leads with a plain sentence

The reply of a merge and of its undo SHALL start with a sentence that the assistant can repeat as it is. The sentence SHALL name both pages and say that nothing was deleted. Run ids, fingerprints and counts of rewritten links SHALL stand in the diagnostics part.

#### Scenario: The merge is done

- **WHEN** a merge completes
- **THEN** the first field of the reply says that "Bryony" is now part of "Bryony Vale", what has two values, and that it can be undone

### Requirement: An offer needs a shared name and a second signal

Two active pages of one entity type SHALL be offered as one only when a name or alias of one contains a name of the other in whole words, and a second signal holds. The second signal SHALL be one of these: the page with the shorter name mentions or plainly links the longer name, or both pages hold one e-mail address, phone number or handle that no third entity page holds. A typed relation between the pages SHALL prevent the offer.

#### Scenario: A short name and a full name

- **WHEN** the page "Bryony" holds the handle `@bvale`, "Bryony Vale" holds it too, and no other entity page does
- **THEN** the two pages are offered as one

#### Scenario: Two people with one first name

- **WHEN** the pages are "Bryony Vale" and "Bryony Hale"
- **THEN** no offer is made

#### Scenario: Only the first name is shared

- **WHEN** the pages are "Bryony" and "Bryony Vale", and nothing else joins them
- **THEN** no offer is made

#### Scenario: Two longer names

- **WHEN** the page "Bryony" mentions "Bryony Vale" and "Bryony Hale", and shares no contact value with either
- **THEN** no offer is made

### Requirement: The search for a second page is bounded

The search SHALL read keyed name lookups, at most five candidate pages and at most eight contact values, whatever the size of the vault. It SHALL run after the commit of a write, and its failure SHALL NOT change the result of the write. A request SHALL NOT scan the vault for pairs. Pairs that existed before the feature SHALL be found by background work in slices.

#### Scenario: A write in a large vault

- **WHEN** an entity page is written in a vault of 100,000 pages
- **THEN** the search reads no more rows than its limits allow

### Requirement: A no is remembered

When the person says that the two pages are two people, the pair SHALL NOT be offered again, whatever is written on either page. The undo of a merge SHALL count as that answer. The decision SHALL bind the two memory ids. An answer of not now, or no answer, SHALL silence the offer for 30 days. A merge that the person asks for by name SHALL still run.

#### Scenario: Two people

- **WHEN** the person says that "Bryony" and "Bryony Vale" are two people, and both pages later gain the same handle
- **THEN** no offer is made

#### Scenario: A merge was undone

- **WHEN** a merge is undone
- **THEN** the pair is not offered again

### Requirement: The offer is one plain question, asked once

An offer SHALL carry one sentence that names both pages, says which one is kept, and says that nothing is deleted and that it can be undone. It SHALL also carry the ready call. A reply SHALL carry at most one offer and, beside it, no other question about who a page is. The offer SHALL say to ask once per conversation, and never in a crisis or an agent-only session.

#### Scenario: A write touches one of the pages

- **WHEN** the assistant adds a fact to "Bryony" while the pair is open
- **THEN** the reply carries the offer once and no `entity_candidate`

#### Scenario: A recall reaches one of the pages

- **WHEN** a recall reaches "Bryony Vale" while the pair is open and no dated item is due on the pages it reached
- **THEN** `relevant_due_refs` carries the offer with its sentence, from Python and from the native read engine alike

#### Scenario: Suggestions are off

- **WHEN** `structural_suggestions` is `off`
- **THEN** no reply carries the offer
