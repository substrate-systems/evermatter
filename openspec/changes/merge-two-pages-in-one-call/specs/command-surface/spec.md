## ADDED Requirements

### Requirement: An archived page claims no name

The check that refuses a name or alias SHALL count only live pages inside the scanned corpus. A page in `_archive`, and a path that no page holds any more, SHALL claim nothing. The name index SHALL keep the names of archived pages for the disclosure guard. A merged page SHALL NOT be a recall anchor while its kept page is live.

#### Scenario: The full name becomes an alias

- **WHEN** "Bryony Vale" was moved to `_archive`, and the alias "Bryony Vale" is added to the page "Bryony"
- **THEN** the write succeeds without an identity decision

#### Scenario: The disclosure guard still knows the name

- **WHEN** a restricted caller's reply would contain the title of an archived page that the caller may not see
- **THEN** the guard withholds it as before

#### Scenario: A live page holds the name

- **WHEN** a live page has the title "Bryony Vale" and another page asks for that alias
- **THEN** the write refuses with `ENTITY_EXISTS` as before

### Requirement: An archived page can move back

`files.move` SHALL accept a source in an excluded folder of the vault and judge it as a page that enters the corpus. For a page that a hand merge archived, the same commit SHALL undo that merge by the rules of `page-merge`, and the reply SHALL say that text copied by hand stays. For a page that `curation.merge` archived, the move SHALL refuse and give the ready `curation.revert` call.

#### Scenario: An archived page returns

- **WHEN** `files.move` moves a page from `_archive` back to its folder
- **THEN** the move commits, and the page answers to its path, its title and its memory id

#### Scenario: A merged page returns by hand

- **WHEN** "Bryony" was moved to `_archive` with `merged_into`, and `files.move` moves it back
- **THEN** its links, its memory id and its short id lead to "Bryony" again, and no other page was changed for that
- **AND** "Bryony Vale" holds no `merged_from` entry and no alias that the merge added

#### Scenario: One call had merged the page

- **WHEN** `files.move` gets a page that `curation.merge` archived
- **THEN** it changes nothing, and the answer holds the `curation.revert` call for that merge
