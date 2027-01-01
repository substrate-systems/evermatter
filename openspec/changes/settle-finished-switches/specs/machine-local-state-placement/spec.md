## ADDED Requirements

### Requirement: The retired claim index leaves no page text behind

The service SHALL NOT build or read the claim index (`.claims.sqlite`) of earlier versions. It SHALL remove a remaining one, with its journal files, at service start, when a page is deleted, moved or withheld from recall, and when reconcile runs; a dry run SHALL keep it. The name SHALL stay reserved.

A file that cannot be removed SHALL be reported as incomplete, SHALL NOT stop the other work, and SHALL be tried again on the next of these occasions.

#### Scenario: A page is deleted

- **WHEN** an earlier version left a claim index that holds the text of a page, and that page is deleted
- **THEN** the claim index and its journal files are gone when the delete's index work ends

#### Scenario: The page went before the upgrade

- **WHEN** a claim index holds the text of a page that was deleted or withheld while nothing kept the index current, and the service starts
- **THEN** the claim index and its journal files are removed

#### Scenario: A file cannot be removed

- **WHEN** one of the files refuses removal
- **THEN** the other files are still removed, and the delete's index report names the claims component as degraded
