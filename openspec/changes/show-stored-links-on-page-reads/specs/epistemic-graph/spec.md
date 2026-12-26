## ADDED Requirements

### Requirement: The inbound read lists stored links apart from wikilinks

In store mode, `list_inbound_links` SHALL lead its reply with `stored_links` when stored links from other pages end on the target page or on a unit of it and the caller may see them. The field SHALL hold `outcome` and `incoming`, with the parts and the order that a page read gives them. `inbound` and `count` SHALL keep measuring wikilinks. When the store cannot tell which stored links the target has, the read SHALL lead with `stored_links_unchecked`, as a page read carries it.

#### Scenario: A file that only a line uses

- **WHEN** a stored link of one unit ends on the page of a file, no page writes a link to it, and a caller lists the links to the file
- **THEN** the reply leads with `stored_links`, whose `incoming` names the linking page and the unit
- **AND** `inbound` is empty and `count` is 0, both after `stored_links`

#### Scenario: Written and stored links to one page

- **WHEN** one page writes a link to a file's page and a unit of another page has a stored link to it
- **THEN** `inbound` holds the first with a `count` of 1, and `stored_links.incoming` holds the second with a total of 1
- **AND** `outcome` gives the number of each

#### Scenario: The store is behind for the inbound read

- **WHEN** the store cannot tell which stored links the target has, and a caller who may see the target lists its links
- **THEN** the reply leads with `stored_links_unchecked`, before the empty `inbound`

### Requirement: The inbound read continues its stored links

`incoming` on an inbound read SHALL hold at most as many items as the call's `limit`. When more links follow, it SHALL hold `next_after` after `total`. A call with that value as `continuation` SHALL return the next stored links alone, with the same total. A continuation of derived mentions SHALL keep its meaning. A continuation of stored links that cannot be read SHALL be refused as `INVALID_CONTINUATION`, whatever the target is.

#### Scenario: More stored links than the limit

- **WHEN** more stored links end on the target than `limit` allows, and a caller follows `next_after` until it is absent
- **THEN** the caller receives each link once, and each reply holds the same total

#### Scenario: A continuation of derived mentions

- **WHEN** a caller continues the derived mentions of a target that has stored links too
- **THEN** the reply holds the next mentions and no stored links

#### Scenario: A damaged continuation of stored links

- **WHEN** a restricted caller sends a continuation that has the mark of stored links and no readable place, for a visible, a withheld and a missing target
- **THEN** the three calls get the same `INVALID_CONTINUATION` refusal

### Requirement: The inbound read finds the page of a linked file

The inbound read SHALL find the stored links of a file by the path of its page, by the path of the file itself and by a name that fits one page. This SHALL hold for every kind of kept file, a Markdown file included. For an earlier version it SHALL list the stored links of the page that answers. A target that is missing, withheld or ambiguous SHALL get neither `stored_links` nor `stored_links_unchecked`.

#### Scenario: The target is given by the path of the file itself

- **WHEN** a unit links the page of a kept file, and a caller lists the links to the file by its own path and then by the path of its page
- **THEN** both replies hold the same `stored_links`

#### Scenario: The target is a kept Markdown file

- **WHEN** a unit links `guide-notes.md`, the page of the kept Markdown file `guide.md`, and a caller lists the links to `guide.md`
- **THEN** the reply leads with `stored_links`, whose `incoming` names the unit

#### Scenario: The target is an earlier version

- **WHEN** a unit links a Source that a correction then replaced, and a caller lists the links to the old path and to the path of the successor
- **THEN** both replies hold the same `stored_links`, which name the unit

#### Scenario: The target is a name that fits two pages

- **WHEN** a caller lists the links to a bare name that two visible pages have, and a line links one of them
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

#### Scenario: A target that the caller may not see

- **WHEN** a restricted caller lists the links to a withheld file that a visible page links with a stored link, and to a missing path
- **THEN** both replies are the same empty success, with neither `stored_links` nor `stored_links_unchecked`

### Requirement: The inbound read chooses a named page among those that the caller may see

When a name fits several pages, the inbound read SHALL choose once, among the pages that the caller may see. `count`, `inbound` and `stored_links` SHALL all come from that choice.

#### Scenario: A withheld page has the same name

- **WHEN** a restricted caller lists the links to a bare name that one visible page and one withheld page have
- **THEN** the reply equals the one from a vault without the withheld page

### Requirement: A delete names the lines that link what it removes

In store mode, the reply to a delete SHALL lead with `stored_links` when the caller may see stored links from other pages to what the delete removes, or to the page of a removed file. It SHALL hold `outcome` and `incoming`, as a page read gives them. For a folder, `incoming` SHALL hold the links that start outside it. `inbound_link_count` SHALL keep counting written links, and a stored link SHALL stop no delete. When the store cannot tell, the reply SHALL lead with `stored_links_unchecked`.

#### Scenario: A person deletes a page that only a line links

- **WHEN** a stored link of one unit ends on a page, no page writes a link to it, and a person deletes the page
- **THEN** the delete succeeds, and its reply leads with `stored_links`, whose `incoming` names the unit
- **AND** `inbound_link_count` is 0 and stands after `stored_links`

#### Scenario: A person deletes a file that has a page

- **WHEN** a unit links the page of a kept file, and a person deletes the file by its own path
- **THEN** the reply leads with `stored_links`, whose `incoming` names the unit
- **AND** this holds when the page goes to the trash with the file, and when the page stays

#### Scenario: A person deletes a folder

- **WHEN** a unit outside a folder links one page in it, a unit inside links another, and a person deletes the folder
- **THEN** `incoming` names the unit outside the folder only

#### Scenario: The linking page is withheld from the caller who deletes

- **WHEN** a restricted caller deletes a page that only a unit of a withheld page links
- **THEN** the reply equals the one from a vault without the withheld page

#### Scenario: The store is behind for a delete

- **WHEN** the store cannot tell which stored links a page has, and a person deletes the page
- **THEN** the delete succeeds, and its reply leads with `stored_links_unchecked`

### Requirement: Graph context serves a stored link as it serves an authored one

In store mode, `graph_context` SHALL return the edge of a stored link under the conditions under which it returns the edge of a relation that a unit's text holds. It SHALL return the edge from either end. It SHALL judge by the source page whether the edge of a stored link is current, with the checks that it applies to an authored edge of that page. The release checks of an authored edge SHALL apply to it too.

#### Scenario: The graph around a line with stored links

- **WHEN** a unit of a page about a project has stored links to the pages of three files, and a caller asks for the graph around the project's page
- **THEN** the reply holds one edge from the unit to each of the three pages

#### Scenario: The graph around a linked file

- **WHEN** a caller asks for the graph around the page of one of the files
- **THEN** the reply holds the edge from the project's unit

#### Scenario: The source page is not current

- **WHEN** the graph rows of the source page are not those of its stored version
- **THEN** the edge of a stored link and an authored edge of the same page get the same outcome

#### Scenario: One linked file is withheld

- **WHEN** a restricted caller asks for the graph around the project's page, and one of the three files is withheld from the caller
- **THEN** the reply equals the one from a vault without that file and its link

### Requirement: The graph shows a link of a line only between whole and current pages

`graph_context` SHALL return the edge of a stored link only when each page whose unit is an end of the link is released to the caller in full, as a page read requires. When the link ends on a unit, the edge SHALL show only while the graph rows of the target page are those of its stored version.

#### Scenario: The page of a line is released as an excerpt

- **WHEN** a stored link starts or ends on a unit of a page of which a restricted caller gets an excerpt only
- **THEN** the reply holds no edge of that link, and the page read lists none

#### Scenario: An edit removed the linked line

- **WHEN** an edit of the target page alone removes the unit at which a stored link ends, and the store has not yet derived that page
- **THEN** the reply holds no edge of that link

### Requirement: A view that derives a page again keeps its stored links

A reader's view derives the written links of a page again when a page that the view leaves out could change where they lead. The stored links of the page SHALL then stay in the view. Each SHALL pass the checks at both ends that it passes in every other view. A stored link to a page that the view leaves out SHALL count in no limit. This SHALL hold for every reader that takes its links from the graph.

#### Scenario: A written link to a withheld page beside a stored link

- **WHEN** a page writes a link to a withheld page, a unit of it has a stored link to a visible page, and a restricted caller asks for the graph around the page
- **THEN** the reply holds the edge of the stored link
- **AND** it equals the reply from a vault without the withheld page

#### Scenario: A stored link to the withheld page too

- **WHEN** a second stored link of the unit ends on the withheld page
- **THEN** the reply does not change, and it says of no limit that it was reached

#### Scenario: The other readers of the graph

- **WHEN** the restricted caller asks for a brief of the page, searches by a relation, asks recall for connections and opens the map
- **THEN** each reply equals the one from a vault without the withheld page, and it holds the stored link where that one does

### Requirement: Link suggestions count a stored link as a link

In store mode, `suggest_links` for a saved note SHALL NOT propose a page to which a unit of the note already has a stored link that the caller may see. Every such link SHALL count, past the number that a page read shows. When the store cannot tell which stored links the note has, the suggestions SHALL still be given in their usual form, and they MAY then hold a page that is linked already.

#### Scenario: A page that a line already links

- **WHEN** a unit of a note has a stored link to a page that would otherwise be proposed
- **THEN** the suggestions do not hold that page

#### Scenario: More linked pages than a page read shows

- **WHEN** the units of a note have stored links to more than ten pages that would otherwise be proposed
- **THEN** the suggestions hold none of them

#### Scenario: The store is behind for suggestions

- **WHEN** the store cannot tell which stored links the note has, and a caller asks for link suggestions
- **THEN** the reply is the list of suggestions and no error
