## ADDED Requirements

### Requirement: A row link can name a file other than a page

A link value that names an existing vault file other than a page, such as a PDF, by its path SHALL resolve to that file for each reader who may see it, with or without a published page index. A file that the reader may not see SHALL give the same result as a file that does not exist, including whether the link could be checked. A write that stores such a link SHALL keep it as written and SHALL NOT warn that the file has no stable identity.

#### Scenario: A link to a PDF opens

- **WHEN** a row links a PDF by its vault path or as a wikilink with its path, and the reader may see the file
- **THEN** a read returns the link as one that reaches its target

#### Scenario: A hidden file reads like an absent one

- **WHEN** one link names a file that the reader may not see and another names a file that does not exist
- **THEN** both links give the same result, whether or not the page index is ready
