## ADDED Requirements

### Requirement: A merged page's memory id leads to the kept page

When no live page holds a memory id and exactly one live page that the caller may see claims it in `merged_from`, a read-only command SHALL resolve the id to the claiming page. The reply SHALL say which page answered for which merged title. The claim SHALL be read by key, for every id that no page holds, so the work does not show whether a claim exists. A reference inside the merged page SHALL lead to the same unit on the kept page.

#### Scenario: An old reference is read

- **WHEN** `read_page` gets the memory id of "Bryony", which was merged into "Bryony Vale"
- **THEN** it returns "Bryony Vale" and says that "Bryony" is now part of it

#### Scenario: The kept page is hidden from the caller

- **WHEN** a caller who may not see "Bryony Vale" reads the memory id of "Bryony"
- **THEN** the answer equals the answer for an id that no page holds

#### Scenario: The merged page is live again

- **WHEN** the merge was undone
- **THEN** the memory id of "Bryony" opens "Bryony"

### Requirement: A write with a merged id names the kept page

A command that can write SHALL NOT follow a merge claim, in a preview as well. It SHALL refuse the merged page's memory id before any write and name the kept page to a caller who may see it.

#### Scenario: An edit by the old id

- **WHEN** `edit_note` gets the memory id of a merged page
- **THEN** it refuses, writes nothing and names the kept page and its reference

### Requirement: Both read engines follow a merged id

The Python reader and the native read engine SHALL give the same answer for a merged page's memory id. A native lookup that cannot decide SHALL hand the request to Python and SHALL NOT answer that the id is unknown. A native lookup over a set of ids SHALL include the pages that claim them.

#### Scenario: The native engine reads an old id

- **WHEN** the native read engine gets an id that only a `merged_from` entry names
- **THEN** its answer is the kept page or a hand-over to Python, never "not found"

#### Scenario: A Records row cites the merged page

- **WHEN** a recall reaches a Records row that links the merged page's id
- **THEN** the native engine and Python both name the kept page for that row
