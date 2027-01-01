## ADDED Requirements

### Requirement: A page read lists the stored links of its page

A stored link is an active stored relationship from a unit of one page to a page or to a unit. In store mode, `read_memory` SHALL show the stored links of a page in the field `stored_links` when the reply holds the page's `body` released in full and the caller may see at least one of them. This SHALL hold for the text, `links`, `include_raw` and `units` forms and for each window of a long extracted text. Every other field SHALL keep its value.

#### Scenario: A line that uses three files

- **WHEN** a unit of a page about a project has a stored link to the page of each of three files, and a caller reads the project's page
- **THEN** `stored_links.outgoing` names the unit, the three pages and the kind of each link
- **AND** every other field of the reply equals the field of the same read without the links

#### Scenario: The page of a file that a line uses

- **WHEN** a caller then reads the page of one of the three files
- **THEN** `stored_links.incoming` names the project's page and the unit that links the file

#### Scenario: A line that mixes a citation with another link

- **WHEN** a compact unit has a stored `derived_from` link to a file's page and a stored `supports` link to a note
- **THEN** the read of the unit's page lists both links

#### Scenario: Each form of the page read

- **WHEN** a caller reads one linked page as text, with `links`, with `include_raw` and with `units`, and reads a linked long extracted text window by window
- **THEN** each reply of one page carries the same `stored_links`

#### Scenario: A read that serves no page body

- **WHEN** a caller reads a linked page frontmatter-only, by one unit reference or as a brief
- **THEN** the reply carries no `stored_links`

#### Scenario: A page without stored links

- **WHEN** the store answers, and no stored link that the caller may see touches the page
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

#### Scenario: A vault in file mode

- **WHEN** a caller reads a page of a file-mode vault in any form
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

### Requirement: A stored link shows whichever release saved it

The page read SHALL take the stored links from the store's relationship rows, in the snapshot that gave the page, and not from the derived graph edges. A stored link SHALL show without an edit of either page and without a new derivation, whichever release saved it.

#### Scenario: A link that an earlier release saved

- **WHEN** the store holds a stored link that an earlier release saved, and neither page has changed since
- **THEN** the read of each page shows the link
- **AND** the read writes no row and queues no derivation

#### Scenario: A link whose graph edge does not exist yet

- **WHEN** a caller saves a stored link between two unchanged pages and reads each page before the graph has the edge
- **THEN** each read shows the link

### Requirement: The stored links field has fixed parts, order and place

On a page read, `stored_links` SHALL stand directly before `frontmatter`. It SHALL hold `outcome`, `outgoing` and `incoming`. Each direction SHALL hold `status`, `total` and `items`. Each item SHALL hold `id`, `kind`, `source_path`, `source_anchor`, `target_path` and `target_anchor`. A link to an earlier version SHALL then hold `linked_version`. The dates of the source unit SHALL follow, as an exact unit read gives them in `stored_relationships`. The keys SHALL stand in this order.

#### Scenario: The parts stand in their order

- **WHEN** a caller reads a page with stored links in both directions
- **THEN** the keys of `stored_links`, of each direction and of each item stand in the order of this requirement
- **AND** `stored_links` stands directly before `frontmatter`

### Requirement: Each stored link stands in one direction

`outgoing` SHALL list the stored links that start on the page. `incoming` SHALL list those that start on another page and end on the page or on a unit of it. `target_anchor` SHALL be null when the link ends on a page. `kind` SHALL be the stored relation type, and no reader SHALL choose, order or drop a link by the name of a particular type.

#### Scenario: A link between two units of one page

- **WHEN** one unit of a page has a stored link to another unit of the same page
- **THEN** `outgoing` lists the link once, and the `total` of `incoming` does not count it

#### Scenario: A link to a page and a link to one of its units

- **WHEN** a unit has a stored link to a page and another to a unit of that page, and a caller reads that page
- **THEN** `incoming` lists both, the first with a null `target_anchor` and the second with the anchor of the unit

#### Scenario: A kind that only this vault defines

- **WHEN** a stored link has a relation type that the vault's own vocabulary adds
- **THEN** the field lists it with that type as `kind`, under the same rules as every other type

### Requirement: Each direction gives an exact total and ten links at most

`total` SHALL be the exact number of stored links in the direction that the caller may see, and `status` SHALL then be `available`. `items` SHALL hold the first ten at most, in the order of importance. Within one rank, outgoing items SHALL stand in the order of source unit id, relation type and link id, and incoming items in that of relation type and link id.

#### Scenario: A page with very many links

- **WHEN** a page has several hundred stored links in each direction, and a caller reads it
- **THEN** each direction gives its exact total and ten items, in the order of this requirement
- **AND** the store finds the links through the indexes on the page's own ends, with no scan of all relationships

### Requirement: The links that decide whether a page may be relied on come first

A page read and a read of one unit SHALL rank stored links by the behaviours that the vocabulary declares, in the one ranking that recall uses. An incoming link that replaces the page SHALL come first, then the links that correct, oppose or settle, then sources, then the others, then associative ones. An ended link SHALL come after every link that holds. Only links that the caller may see SHALL have a rank.

#### Scenario: The link that replaces a page has the last name

- **WHEN** fourteen links end on a page, and the relation of the one that replaces the page sorts last
- **THEN** that link is the first of the ten items

#### Scenario: A withheld link that replaces a page

- **WHEN** the page at the other end of such a link is withheld from the caller
- **THEN** the reply is the same, byte for byte, as without that link

### Requirement: A reply that hides links names the call that lists them

When a direction or a unit holds more links than it shows, `rest` SHALL stand before `items`. It SHALL say how many are not shown, and name the exact call that lists all of them by relation type and link id, in the names of the caller's own tools. When nothing is hidden, `rest` SHALL be absent.

#### Scenario: Every hidden link is reached

- **WHEN** a direction holds more links than one page of the named call, and the caller follows its cursor to the end
- **THEN** the caller has every link of the direction once

#### Scenario: A cursor that would skip a link

- **WHEN** the ten links of a unit are not the first ten by relation type and link id
- **THEN** the reply holds no `next_after`, and `rest` names the call that starts at the first link

### Requirement: A page read lists the stored links that start on the page

A page read with `relationship_limit` or `relationship_after` and without `unit_ref` SHALL list the stored links that start on the page, in pages, as `stored_relationships`. It SHALL decide the page as any read of it does, and SHALL give no link of a page that is not released in full.

#### Scenario: The links of a page with very many

- **WHEN** a caller reads a page with `relationship_limit` and follows `next_after`
- **THEN** the caller has every stored link that starts on the page once

### Requirement: A reply with stored links leads with them

`outcome` SHALL be one plain sentence for the person, without a field name or a code. It SHALL give the number of stored links in each direction that has any, and it SHALL leave out a direction that has none. It SHALL tell the stored links apart from the links that are written in the text of a page. On an inbound read it SHALL give the number of those written links too.

#### Scenario: A page with links in one direction

- **WHEN** a page has outgoing stored links and no incoming one, and a caller reads it
- **THEN** `outcome` gives the number of the outgoing links and says nothing about links to the page

### Requirement: No reply implies that a linked page is unused

A read or a delete of a page or a file that has a stored link the caller may see SHALL NOT lead with words that say or imply that nothing links to it or that nothing uses it. No empty list and no zero count of links SHALL stand before `stored_links` in the reply.

#### Scenario: A file that only a line uses

- **WHEN** a stored link of one unit ends on the page of a file, no page writes a link to it, its `ingested_into` is empty, and a caller reads the page
- **THEN** `stored_links` stands before the empty `ingested_into`
- **AND** its `outcome` says that a line of another page links here

### Requirement: A page read says when its stored links could not be checked

When the store cannot tell which stored links a page has, the page read SHALL still answer. It SHALL then carry `stored_links_unchecked` in the place of `stored_links`: one sentence that says that the page may have links that are not shown. When nothing is withheld from the caller, and the store can still tell that the page has no stored link to count, the sentence SHALL be left out.

#### Scenario: The store is behind for a linked page

- **WHEN** the store is still deriving its pages for a new parser, and the owner reads a page that has a stored link
- **THEN** the page is served with `stored_links_unchecked` and without `stored_links`

#### Scenario: The store is behind for a page without links

- **WHEN** the store is still deriving its pages for a new parser, and the owner reads a page that no active stored relationship touches
- **THEN** the reply carries neither field

#### Scenario: The look itself fails

- **WHEN** the look for stored links raises an error, on a page with stored links and on a page without any
- **THEN** each page is served with `stored_links_unchecked`, because the store told nothing about it

### Requirement: A direction that was not read to its end says so

When the store can read one direction and not the other, and the first has a link to show, `stored_links` SHALL show the first. The other direction SHALL then hold `status: unavailable` alone, and `outcome` SHALL say that this direction could not be checked. No reply SHALL give a number for a direction that was not read to its end.

#### Scenario: Time runs out in one direction

- **WHEN** the read of the incoming links runs out of its time after the outgoing links were read to their end
- **THEN** `outgoing` holds its exact total, and `incoming` holds `status: unavailable` alone
- **AND** `outcome` says that the links to the page could not be checked

#### Scenario: Time runs out and the other direction is empty

- **WHEN** a page has no outgoing stored link, and the read of its incoming links runs out of its time
- **THEN** the reply carries `stored_links_unchecked` and no `stored_links`

### Requirement: Both ends decide whether a stored link shows

The page read, the inbound read, the delete reply and the link suggestions SHALL judge both ends of a stored link, whichever end they start from. They SHALL use it only when:

- each page stands, with the identity that the link holds, if any;
- each linked unit stands: its anchor names exactly one unit of its page;
- the caller may see each page, and the page of a linked unit in full;
- recall leaves out neither page;
- no correction replaced the source page, and its registry defines the type.

#### Scenario: A linked line was removed

- **WHEN** an edit removed a line that had stored links, inside or outside Evermatter, and a caller reads its page and each linked file
- **THEN** no reply shows or counts a link of the removed line
- **AND** the links of the other lines of the page stay in the replies

#### Scenario: The linked end was removed

- **WHEN** a line has a stored link to a line of another page, and the other line was removed
- **THEN** neither the read of the first page nor the read of the other page shows the link

#### Scenario: A linked line was edited

- **WHEN** an edit changes the words of a linked line and keeps its anchor
- **THEN** the read of each page shows the link as before

#### Scenario: An edit changed the anchor of a linked line

- **WHEN** an edit outside Evermatter changes the anchor of a linked line, and a later edit restores it
- **THEN** no read shows the link after the first edit, from either end
- **AND** the read of each page shows the link again after the second

#### Scenario: A linking page is released below full

- **WHEN** the page of the source unit is released to the caller below full
- **THEN** the read of the file's page does not count the link

#### Scenario: A line links a withheld file

- **WHEN** one of the three files that a unit links is withheld from the caller, and the caller reads the unit's page
- **THEN** `outgoing` holds the other two links with a total of two

#### Scenario: A link that the source page can no longer explain

- **WHEN** the vault no longer defines a link's relation type, or two units of the source page carry the link's anchor
- **THEN** no read shows the link

#### Scenario: Another page stands at a linked path

- **WHEN** a linked page was removed and a page with another identity now stands at its path
- **THEN** the read of the new page does not show the link

### Requirement: A link to an earlier version counts for the page that answers

An earlier version is a Source that a correction replaced, so that the page read serves its successor. A stored link to it or to a unit of it SHALL count as a link to the page that answers this caller, on that page and on the page of the line. The caller SHALL be able to see both versions. `target_path` SHALL name the page that answers, and `linked_version` SHALL name the earlier version by its memory reference. `target_anchor` SHALL then be null.

#### Scenario: A linked Source was replaced

- **WHEN** a correction replaced the Source that a unit links, and a caller reads the old path and the path of the successor
- **THEN** both replies serve the successor, and `incoming` names the unit
- **AND** the item names the replaced Source in `linked_version` only, and by its reference

#### Scenario: The page of a line that links an earlier version

- **WHEN** a caller reads the page of a unit that links a replaced Source, and then reads that unit alone
- **THEN** both replies name the successor in `target_path` and the replaced Source in `linked_version`
- **AND** the links in neither reply hold a word, the title or the path of the replaced Source

#### Scenario: A line links a unit of an earlier version

- **WHEN** a stored link ends on a unit of a replaced Source, and a caller reads the successor, the page of the line and the line alone
- **THEN** each reply names the replaced Source in `linked_version` and has a null `target_anchor`
- **AND** no link in these replies holds the anchor of the linked unit

#### Scenario: The earlier version is withheld

- **WHEN** a restricted caller may see the successor of a linked Source but not the replaced Source
- **THEN** each reply equals the one from a vault without the link

#### Scenario: A read of the exact old version

- **WHEN** a caller reads a replaced Source with `follow_corrections=false`
- **THEN** `incoming` lists the links to that version, with the anchor of each linked unit and without `linked_version`

### Requirement: A link whose answering page cannot be found is not checked

A link to a replaced Source belongs to the page that answers for that Source. Its direction SHALL count as not checked when the search for that page could not finish, or ended at several pages with the same id or at a page whose card does not match its original. A restricted caller SHALL then get no notice, because the page may be withheld from it. A search that finds the page SHALL show the link, whatever other Source cannot be classified.

#### Scenario: The page that answers for a linked Source cannot be found

- **WHEN** a line links a Source that a correction replaced, the successor was renamed later, and the memory cannot say which page has the successor's id now
- **THEN** a read of the line's page carries `stored_links_unchecked`, and so does the inbound read of the replaced Source
- **AND** the read of the line alone says that its stored links could not be checked
- **AND** a restricted caller who may not see the successor gets neither `stored_links` nor `stored_links_unchecked`

#### Scenario: Another Source cannot be classified

- **WHEN** a line links a Source that a correction replaced, the successor was renamed later, and another Source cannot be classified
- **THEN** a read of the line's page and a read of the successor each show the link

### Requirement: A shared id hides which Source was replaced

When several pages that the caller may see have the id of a replaced Source, each could be that Source. The links that end on the page that answers for it SHALL then count as not checked, and those that start there SHALL be read as usual. A caller with full access SHALL get no notice when neither that page, nor any of the others, nor an earlier version of one has a stored link.

#### Scenario: Two pages have the id of a replaced Source

- **WHEN** a line links a Source that a correction replaced, and a second page that the caller may see has the id of the replaced Source
- **THEN** a read of the successor and the inbound read of it each carry `stored_links_unchecked`
- **AND** a link that starts at a line of the successor still shows, beside an `incoming` whose `status` is `unavailable`

#### Scenario: Two pages have the id of a replaced Source that nothing links

- **WHEN** a second page has the id of a replaced Source, and no stored link touches those two pages, the successor or an earlier version
- **THEN** the read of the successor carries neither `stored_links` nor `stored_links_unchecked`

#### Scenario: A withheld page has the id of a replaced Source

- **WHEN** that second page is withheld from a restricted caller who may see the line's page and both versions
- **THEN** the read of the successor shows the link, and it equals the read from a vault without the second page

### Requirement: A kept Markdown file and its page share their stored links

A Markdown file that is kept as an original has a page beside it, and a stored link can end on either. Such a link SHALL count for both. The read of each SHALL list it, and `target_path` SHALL name the one that the link ends on.

#### Scenario: A line links a Markdown file

- **WHEN** a unit has a stored link to the Markdown file `guide.md`, whose page is `guide-notes.md`, and a caller reads each of the two
- **THEN** `incoming` of both replies names the unit and has `guide.md` in `target_path`

#### Scenario: A line links the page of a Markdown file

- **WHEN** the unit has its link to `guide-notes.md` instead, and a caller reads each of the two
- **THEN** `incoming` of both replies names the unit and has `guide-notes.md` in `target_path`

### Requirement: A withheld stored link leaves no trace

A stored link that the caller may not see SHALL count in no item, total, outcome, cursor or suggestion. The reply to a restricted caller SHALL be byte-identical to the reply from a vault without the withheld page and its links. "Exceptions to the rule on withheld links" names every exception.

#### Scenario: One of two linking pages is withheld

- **WHEN** a unit on each of two pages links one file, a restricted caller may see one of the two pages, and the caller reads the file's page
- **THEN** `incoming` holds the one link with a total of one
- **AND** the reply equals the one from a vault without the withheld page

#### Scenario: Links from a page that the caller reads in part

- **WHEN** a restricted caller may read only an excerpt of a page whose lines link another page more often than a topic brief reads rows
- **THEN** the brief of the linked page names nothing as left out because of those links

#### Scenario: Every linking page is withheld

- **WHEN** the caller may see none of the pages whose units link the file
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

#### Scenario: A withheld linking page is behind

- **WHEN** a unit of a withheld page links the file, the store has not yet derived the last save of that page, and a restricted caller reads the file's page
- **THEN** the reply equals the one from a vault without the withheld page, and it carries no `stored_links_unchecked`

### Requirement: Exceptions to the rule on withheld links

The rule on withheld links SHALL have only these exceptions. Outside an exact look, a link to or from a replaced Source does not show when a withheld page is its successor or keeps the search from finding one. A direction says `unchecked`:

- during a parser pass or while the store is busy
- at the limit for the work on withheld links
- when a line has the name of one now on a withheld page

The limit of the look for waiting saves can leave out a visible one. The time of a reply can show the work.

#### Scenario: The successor of a linked Source is withheld

- **WHEN** a unit links a Source that a correction replaced, and a restricted caller may see that Source but not its successor
- **THEN** the read of the unit's page neither shows nor counts the link
- **AND** the read of the replaced Source is refused, with the same words as when no link exists

#### Scenario: A withheld Source hides which page answers

- **WHEN** a unit links a replaced Source whose successor was renamed, a withheld page has the id of that successor too, and a restricted caller may see the page of the unit and both versions
- **THEN** the read of the unit's page neither shows nor counts the link, and it carries no `stored_links_unchecked`
- **AND** the read of the replaced Source is refused, as it is when no link exists

### Requirement: The work on withheld pages does not show in a reply

The work that withheld links cause SHALL make no reply say `stored_links_unchecked` or `unchecked`, unless it reaches the one limit that keeps a lookup from holding a worker without end. That limit SHALL lie far above the work for a page that a person writes. The time that a reply takes is outside this requirement: a page with many withheld links MAY take longer to answer.

#### Scenario: More withheld links than the read can check in its time

- **WHEN** a page has so many withheld links in both directions that deciding about them takes longer than the read may spend on stored links
- **THEN** the page read, the unit read and the inbound read each equal the one from a vault without the withheld pages

### Requirement: A restricted caller hears of the waiting saves that it may see

A restricted caller SHALL be told that recent saves wait when, and only when, the look at the waiting saves finds a stored page that it may see. "The look for waiting saves has a limit" says how far that look goes. The caller SHALL get no figure, because the figures cover withheld pages too.

#### Scenario: A withheld page has a save that waits

- **WHEN** the only save that the store has not yet derived is one of a withheld page
- **THEN** no reply to a restricted caller says that recent saves wait

#### Scenario: A page that the caller may see waits beside withheld ones

- **WHEN** the store has not yet derived a page that a restricted caller may see, nor withheld pages that were saved after it, and fewer than 256 saves wait
- **THEN** search, recall, the map, the graph and the inbound read tell the caller that recent saves wait
- **AND** they say it in the same words, and with the same absence of a figure, as in a vault without the withheld pages

#### Scenario: A waiting page is withheld now or gone

- **WHEN** the only waiting pages are one that the caller could see before its last save withheld it, and one that was deleted
- **THEN** no reply to a restricted caller says that recent saves wait

### Requirement: The look for waiting saves has a limit

For a restricted caller, one look SHALL take at most the 256 newest waiting saves, deletions included, and SHALL end when the time of the request is up. When it ends without a page that the caller may see, the reply SHALL say nothing about waiting saves and nothing about the limit, because either would tell of withheld pages. A visible save that is older than those 256 can therefore go unnamed while many saves wait. For a caller with full access the notice SHALL have no such limit.

#### Scenario: The caller has just saved a page beside many withheld ones

- **WHEN** more than 256 saves of withheld pages wait, and a page that the restricted caller may see is saved after them
- **THEN** the caller is told that recent saves wait

#### Scenario: A visible save is older than one look goes

- **WHEN** a page that the restricted caller may see waits, and more than 256 saves of withheld pages wait that are newer
- **THEN** the store decides about no more than 256 pages, and no reply to that caller says that recent saves wait
- **AND** a caller with full access is told, with the count of all waiting saves

#### Scenario: The time of the request ends during the look

- **WHEN** the time of the request is up before the look finds a page that the restricted caller may see
- **THEN** the store begins no further decision, and the reply says neither that saves wait nor that a look was cut

### Requirement: An unchecked reply does not tell which pages have links

When the store cannot answer at all, a restricted caller SHALL get `stored_links_unchecked` on every page read that could carry `stored_links`, whether or not a stored relationship touches the page. A pass that reads the whole memory again for a new parser is such a state for every caller until its last page is done. The reply SHALL NOT tell which pages are left.

#### Scenario: The store is behind for a restricted caller

- **WHEN** the store is still deriving its pages for a new parser, and a restricted caller reads one page that a stored relationship touches and one page that none touches
- **THEN** both replies carry the same `stored_links_unchecked`

#### Scenario: Only withheld pages are left in a parser pass

- **WHEN** a parser pass has only withheld pages left, and a restricted caller and an unrestricted caller read the same linked page
- **THEN** both replies carry the same `stored_links_unchecked`, as they do while visible pages are left

### Requirement: Every route of a page read decides about stored links

Each route that answers a page read SHALL give the same `stored_links`, or the same sentence, for the same page and caller. This SHALL hold for the text, `include_raw` and `units` forms and for each window of a long extracted text. A read engine SHALL take the links from the snapshot from which it serves the page, and SHALL keep the time limit of the lookup.

#### Scenario: The engine meets a linked page

- **WHEN** the read engine receives a page read in the text, `include_raw` or `units` form, or for a window, and a stored relationship touches the page at a line or as a whole
- **THEN** the engine's reply equals the other route's reply, with `stored_links` at the same place

#### Scenario: The engine meets a page that counts the links of another page

- **WHEN** the read engine receives the read of the successor of a replaced Source, of a kept Markdown file or of the page beside such a file, and a stored link ends on the other page
- **THEN** the engine's reply counts that link as the other route does

#### Scenario: The engine's lookup runs out of time

- **WHEN** the time limit of the lookup ends while the engine reads one direction of a linked page
- **THEN** the engine's reply gives no total for that direction and the outcome says that it could not be checked, as the other route does

#### Scenario: The engine meets a page without stored links

- **WHEN** no active stored relationship touches the page, or each one that did is retired, and the page counts no links of another page
- **THEN** the engine's reply equals the other route's reply byte for byte, and neither holds the field

#### Scenario: The engine meets a frontmatter-only read

- **WHEN** the read engine receives a frontmatter-only read of a linked page
- **THEN** the engine answers without a look for links, because that reply carries no `stored_links` on either route

#### Scenario: A link is saved between two reads

- **WHEN** the engine answered a read of a page, a caller then saves a stored link that touches the page, and the page is read again
- **THEN** the second reply carries `stored_links`

### Requirement: The read engine leaves what it cannot decide about stored links

When the engine cannot decide a link as the other route does, it SHALL leave the read to that route and name the reason. It SHALL NOT leave the link out, and it SHALL NOT give a total without it. It SHALL leave every read of a caller from whom anything could be withheld, before it looks at the page.

#### Scenario: The engine meets a link that it cannot decide

- **WHEN** an end of a stored link is a page that the engine does not read as the other route does
- **THEN** the engine leaves the read with a reason that names this case, and the caller gets the other route's reply

#### Scenario: A limited caller asks the engine

- **WHEN** a caller from whom a page is withheld reads a page that the withheld page links, and the same caller reads it in a vault without the withheld page
- **THEN** the engine leaves both reads with the same reason, and the replies of the other route are equal byte for byte
