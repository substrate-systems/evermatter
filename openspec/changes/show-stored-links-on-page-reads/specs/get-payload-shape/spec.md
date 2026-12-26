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

On a page read, `stored_links` SHALL stand directly before `frontmatter`. It SHALL hold `outcome`, `outgoing` and `incoming`. Each direction SHALL hold `status`, `total` and `items`. Each item SHALL hold `id`, `kind`, `source_path`, `source_anchor`, `target_path` and `target_anchor`, and then the dates of its source unit, as an exact unit read gives them in `stored_relationships`. The keys SHALL stand in the order of this text.

#### Scenario: The parts stand in their order

- **WHEN** a caller reads a page with stored links in both directions
- **THEN** the keys of `stored_links`, of each direction and of each item stand in the order of this requirement
- **AND** `stored_links` stands directly before `frontmatter`

### Requirement: Each stored link stands in one direction

`outgoing` SHALL list the stored links that start on the page. `incoming` SHALL list those that start on another page and end on the page or on a unit of it. `target_anchor` SHALL be null when the link ends on a page. `kind` SHALL be the stored relation type, and no reader SHALL choose, order or drop a link by a particular type.

#### Scenario: A link between two units of one page

- **WHEN** one unit of a page has a stored link to another unit of the same page
- **THEN** `outgoing` lists the link once, and the `total` of `incoming` does not count it

#### Scenario: A link to a page and a link to one of its units

- **WHEN** a unit has a stored link to a page and another to a unit of that page, and a caller reads that page
- **THEN** `incoming` lists both, the first with a null `target_anchor` and the second with the anchor of the unit

#### Scenario: A kind that only this vault defines

- **WHEN** a stored link has a relation type that the vault's own vocabulary adds
- **THEN** the field lists it with that type as `kind`, under the same rules as every other type

### Requirement: Each direction gives an exact total and its first ten links

`total` SHALL be the exact number of stored links in the direction that the caller may see, and `status` SHALL then be `available`. `items` SHALL hold the first ten at most. Outgoing items SHALL stand in the order of source unit id, relation type and link id. Incoming items SHALL stand in the order of relation type and link id.

#### Scenario: A page with very many links

- **WHEN** a page has several hundred stored links in each direction, and a caller reads it
- **THEN** each direction gives its exact total and ten items, in the order of this requirement
- **AND** the store finds the links through the indexes on the page's own ends, with no scan of all relationships

### Requirement: A reply with stored links leads with them

`outcome` SHALL be one plain sentence for the person, without a field name or a code. It SHALL give the number of stored links in each direction that has any, and it SHALL leave out a direction that has none. It SHALL tell the stored links apart from the links that are written in the text of a page. On an inbound read it SHALL give the number of those written links too.

#### Scenario: A page with links in one direction

- **WHEN** a page has outgoing stored links and no incoming one, and a caller reads it
- **THEN** `outcome` gives the number of the outgoing links and says nothing about links to the page

### Requirement: No reply implies that a linked page is unused

A read of a page or a file that has a stored link the caller may see SHALL NOT lead with words that say or imply that nothing links to it or that nothing uses it. No empty list and no zero count of links SHALL stand before `stored_links` in the reply.

#### Scenario: A file that only a line uses

- **WHEN** a stored link of one unit ends on the page of a file, no page writes a link to it, its `ingested_into` is empty, and a caller reads the page
- **THEN** `stored_links` stands before the empty `ingested_into`
- **AND** its `outcome` says that a line of another page links here

### Requirement: A page read says when its stored links could not be checked

When the store cannot tell which stored links a page has, the page read SHALL still answer. It SHALL then carry `stored_links_unchecked` in the place of `stored_links`: one sentence that says that the page may have links that are not shown. For a caller from whom nothing is withheld, a page that no active stored relationship touches SHALL carry no such sentence.

#### Scenario: The store is behind for a linked page

- **WHEN** the store is still deriving its pages for a new parser, and the owner reads a page that has a stored link
- **THEN** the page is served with `stored_links_unchecked` and without `stored_links`

#### Scenario: The store is behind for a page without links

- **WHEN** the store is still deriving its pages for a new parser, and the owner reads a page that no active stored relationship touches
- **THEN** the reply carries neither field

#### Scenario: The look itself fails

- **WHEN** the look for stored links raises an error
- **THEN** the page is served with `stored_links_unchecked`

### Requirement: A direction that was not read to its end says so

When the store can read one direction and not the other, and the first has a link to show, `stored_links` SHALL show the first. The other direction SHALL then hold `status: unavailable` alone, and `outcome` SHALL say that this direction could not be checked. No reply SHALL give a number for a direction that was not read to its end.

#### Scenario: Time runs out in one direction

- **WHEN** the read of the incoming links runs out of its time after the outgoing links were read to their end
- **THEN** `outgoing` holds its exact total, and `incoming` holds `status: unavailable` alone
- **AND** `outcome` says that the links to the page could not be checked

#### Scenario: Time runs out and the other direction is empty

- **WHEN** a page has no outgoing stored link, and the read of its incoming links runs out of its time
- **THEN** the reply carries `stored_links_unchecked` and no `stored_links`

### Requirement: A stored link shows only to a caller that may see both ends

The page read, the inbound read and the link suggestions SHALL use a stored link only when:

- the page of each linked unit is released to the caller in full;
- the caller may see a page that the link ends on;
- each linked anchor names exactly one unit of its page;
- the registry of the source page defines the relation type;
- recall leaves out neither page, as it leaves out a replaced Source;
- each page still has the stable identity that the link was saved with, if it holds one.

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

- **WHEN** a linked page was removed and a page with another stable identity now stands at its path
- **THEN** the read of the new page does not show the link

#### Scenario: A linked Source was replaced

- **WHEN** a correction replaced the Source that a unit links, and a caller reads the unit's page
- **THEN** `stored_links` does not name the replaced Source

### Requirement: A withheld stored link leaves no trace

A stored link that the caller may not see SHALL count in no item, total, outcome, cursor or suggestion. The reply to a restricted caller SHALL be byte-identical to the reply from a vault without the withheld page and its links. One thing MAY differ: withheld links can use up the time of the read, and the caller can then get the answer that the links could not be checked.

#### Scenario: One of two linking pages is withheld

- **WHEN** a unit on each of two pages links one file, a restricted caller may see one of the two pages, and the caller reads the file's page
- **THEN** `incoming` holds the one link with a total of one
- **AND** the reply equals the one from a vault without the withheld page

#### Scenario: Every linking page is withheld

- **WHEN** the caller may see none of the pages whose units link the file
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

### Requirement: An unchecked reply does not tell which pages have links

When the store cannot answer at all, a restricted caller SHALL get `stored_links_unchecked` on every page read that could carry `stored_links`, whether or not a stored relationship touches the page.

#### Scenario: The store is behind for a restricted caller

- **WHEN** the store is still deriving its pages for a new parser, and a restricted caller reads one page that a stored relationship touches and one page that none touches
- **THEN** both replies carry the same `stored_links_unchecked`

### Requirement: Every route of a page read decides about stored links

A read engine that does not build `stored_links` SHALL leave a page read to the route that builds it when an active stored relationship starts on a unit of the page, ends on a unit of it or ends on the page. The engine SHALL look for such a relationship in the snapshot from which it would serve the page. This SHALL hold for the text, `include_raw` and `units` forms and for each window of a long extracted text.

#### Scenario: The engine meets a linked page

- **WHEN** the read engine receives a page read in the text, `include_raw` or `units` form, or for a window, and a stored relationship touches the page at any of the three places
- **THEN** the engine leaves the read, and the caller gets the reply that carries `stored_links`

#### Scenario: The engine meets a page without stored links

- **WHEN** no active stored relationship touches the page, or each one that did is retired
- **THEN** the engine may answer the read, and its reply equals the other route's reply byte for byte

#### Scenario: The engine meets a frontmatter-only read

- **WHEN** the read engine receives a frontmatter-only read of a linked page
- **THEN** the engine may answer the read, because that reply carries no `stored_links` on either route

#### Scenario: A link is saved between two reads

- **WHEN** the engine answered a read of a page, a caller then saves a stored link that touches the page, and the page is read again
- **THEN** the second reply carries `stored_links`
