## ADDED Requirements

### Requirement: A row link can name a file other than a page

A link value that names an existing vault file with an extension other than `.md`, such as a PDF, by its path SHALL resolve to that file for each reader who may see it, with or without a published page index. A file that the reader may not see SHALL give the same result as an absent file, including whether the link could be checked. A write SHALL keep such a link as written and SHALL NOT warn that the file has no stable identity.

#### Scenario: A link to a PDF opens

- **WHEN** a row links a PDF by its vault path or as a wikilink with its path, and the reader may see the file
- **THEN** a read returns the link as one that reaches its target

#### Scenario: A hidden file reads like an absent one

- **WHEN** one link names a file that the reader may not see and another names a file that does not exist
- **THEN** both links give the same result, whether or not the page index is ready

### Requirement: A row link to a captured file names the page beside it

A captured file has a page beside it, such as `scan.pdf.md` for `scan.pdf`. While the reader may see that page, a link that names the file by its path SHALL resolve to the page, and a write SHALL store the page's stable reference.

#### Scenario: A link to a captured file survives a rename

- **WHEN** a row links a PDF that has a page beside it, by its vault path or as a wikilink with its path
- **THEN** the write stores the stable reference of that page
- **AND** the link still opens after the file and its page are renamed together

#### Scenario: The page beside a file is hidden

- **WHEN** the reader may see the file but not the page beside it
- **THEN** the link gives the same result as for a file without a page
