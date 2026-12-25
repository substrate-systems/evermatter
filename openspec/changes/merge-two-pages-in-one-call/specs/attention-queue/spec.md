## ADDED Requirements

### Requirement: Two pages that are probably one are a review family

The audit registry SHALL add the category `page_merge`. An open pair SHALL be one item, found from either page, and SHALL be served only to a caller who may see both. Its fingerprint SHALL hold the two memory ids, or the path of a page without one, and whether it is an offer or a check. A no to the offer SHALL close the check too. The item SHALL carry its question or check and its ready call. It SHALL sort after every dated item and before `ownership_review`, and SHALL join the default listing.

#### Scenario: The queue lists a pair once

- **WHEN** "Bryony" and "Bryony Vale" are an open pair and a client lists review items
- **THEN** the listing holds one item that names both pages and its ready call

#### Scenario: A merge settles the item

- **WHEN** the pair is merged, one page is deleted, or a typed relation joins the two pages
- **THEN** the item is no longer open

#### Scenario: A dismissal outlives edits

- **WHEN** the item is dismissed and both pages are edited
- **THEN** the item stays dismissed with the same fingerprint
