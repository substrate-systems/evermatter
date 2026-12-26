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

`incoming` on an inbound read SHALL hold at most as many items as the call's `limit`. When more links follow, it SHALL hold `next_after` after `total`. A call with that value as `continuation` SHALL return the next stored links alone, with the same total. A continuation of derived mentions SHALL keep its meaning, and neither kind of continuation SHALL be read as the other.

#### Scenario: More stored links than the limit

- **WHEN** more stored links end on the target than `limit` allows, and a caller follows `next_after` until it is absent
- **THEN** the caller receives each link once, and each reply holds the same total

#### Scenario: A continuation of derived mentions

- **WHEN** a caller continues the derived mentions of a target that has stored links too
- **THEN** the reply holds the next mentions and no stored links

### Requirement: The inbound read finds the page of a linked file

The inbound read SHALL find the stored links of a file by the path of its page, by the path of the file itself and by a name that fits one page. A target that is missing, withheld or ambiguous SHALL get neither `stored_links` nor `stored_links_unchecked`.

#### Scenario: The target is given by the path of the file itself

- **WHEN** a caller lists the links to a file by its own path, and then by the path of its page
- **THEN** both replies hold the same `stored_links`

#### Scenario: The target is a name that fits two pages

- **WHEN** a caller lists the links to a bare name that two visible pages have, and a line links one of them
- **THEN** the reply carries neither `stored_links` nor `stored_links_unchecked`

#### Scenario: A target that the caller may not see

- **WHEN** a restricted caller lists the links to a withheld file that a visible page links with a stored link, and to a missing path
- **THEN** both replies are the same empty success, with neither `stored_links` nor `stored_links_unchecked`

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
