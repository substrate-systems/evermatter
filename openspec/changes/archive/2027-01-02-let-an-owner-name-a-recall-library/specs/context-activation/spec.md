## ADDED Requirements

### Requirement: A named library can order the task context

When `EVERMATTER_RECALL_LIBRARY` names a shared library, a recall by a caller with full access to the vault SHALL give it the request, the pages it found and the vault's other collections, and SHALL serve the pages that it returns, in its order, up to the recall's limit. A leading item SHALL go before the pages that the request names. A collection that the recall routed keeps its precedence. Without the setting the recall SHALL load nothing and answer as before.

#### Scenario: The library returns an order

- **WHEN** the library returns a collection marked as leading, then one of the pages that the recall found
- **THEN** the task context has that collection, then that page

#### Scenario: The recall still reads each page

- **WHEN** the library returns a page that changed during the recall
- **THEN** the recall checks and projects that page as it does one that it found itself

#### Scenario: The fast reader is present

- **WHEN** the setting names a library and the read engine could answer recalls
- **THEN** Python answers them

### Requirement: A recall library never widens access and a faulty answer changes nothing

A caller without full access SHALL never reach the library. The recall SHALL wait for it at most the time that the request names. It SHALL keep its own pages when the library is not loaded or late, when its answer has no items, is malformed or too large, and when an item names a page that was not given or names one twice. The service SHALL count each outcome by a closed code without a word of a request or a page.

#### Scenario: A faulty answer changes nothing

- **WHEN** the library returns a reference that the recall did not give it
- **THEN** the task context is the one that the recall builds without a library

#### Scenario: A late answer

- **WHEN** the library has not answered within the time that the request names
- **THEN** the recall goes on with its own pages

#### Scenario: A connected app with narrower access

- **WHEN** a caller without full access to the vault recalls context
- **THEN** the library is not called

### Requirement: The service loads only a library that its owner controls

Only the service's environment SHALL name the library. The service SHALL load it only on a system where it can check the owner, when its path is absolute, the file and its folder belong to the service's user or to root, no other user may write them, and it declares the interface version that the service speaks.

#### Scenario: A file that others may write

- **WHEN** the service user's group may write the named file
- **THEN** the service does not load it, and recalls answer as without a library
