## MODIFIED Requirements

### Requirement: A class is a label and governance decides disclosure

A class SHALL be a label with no behaviour attribute. Who reads a page of a class SHALL be decided by governance policy, not by the registry. A policy scope MAY select items by class (`governance-kernel`), and then the class restricts the items that hold it and the items written from them (`sensitivity-lineage`).

#### Scenario: A classified page with no policy

- **WHEN** a page carries `sensitivity: [health]` and the vault has no governance policy
- **THEN** every client signed in as the owner reads the page, as it reads any other

### Requirement: Results report the class and the disclosure in force

A completed single-item page capture or classify operation, or a completed row capture with classes, SHALL report `sensitivity` with:
- `classes`
- `basis`: `declared`, `kind-default`, `collection-floor` or `none`
- `disclosure`, taken from live governance state

A row without classes SHALL omit the report. A result SHALL NOT report a restriction that nothing enforces.

#### Scenario: No governance policy

- **WHEN** a vault has no governance policy and an agent captures a page with `sensitivity: [health]`
- **THEN** `disclosure` says that governance is off and every client signed in as the owner reads the page

#### Scenario: A class scope is in force

- **WHEN** the policy holds a scope that selects `health` and an agent captures a page with `sensitivity: [health]`
- **THEN** `disclosure` names the class scope that restricts the page and the caller's own ceiling for it

## ADDED Requirements

### Requirement: Only the owner removes a class label under a class policy

Under a policy that holds a class scope, only the owner principal SHALL remove an own class from a stored page, a Records row or a collection's class floor. The write boundary SHALL compare the stored own classes with the proposed bytes and SHALL refuse a removal by any other caller, naming the class and the owner. With no class scope in the policy, any writer MAY remove a label.

#### Scenario: A connector cannot declassify a page

- **WHEN** under a class policy a non-owner write drops `health` from a page's `sensitivity` field
- **THEN** the write is refused, and the error names `health` and says that the owner must remove it

#### Scenario: The owner removes a label

- **WHEN** the owner drops `health` from the page
- **THEN** the write succeeds, and the page and its citers stop holding `health` once the recheck runs

#### Scenario: A reader of the class drops a citation

- **WHEN** under a class policy a caller that may read `health` drops a citation of a `health` page from a page it may write
- **THEN** the write succeeds, and the page stops holding `health` once the recheck runs
