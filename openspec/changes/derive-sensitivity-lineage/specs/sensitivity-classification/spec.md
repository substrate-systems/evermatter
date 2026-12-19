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
- **THEN** `disclosure` reports the caller's own ceiling and whether a matching class scope limits that caller
- **AND** only the owner sees which class scopes match
- **AND** a missing proof gives an unknown effect

#### Scenario: A label matches a scope that grants full access

- **WHEN** an agent captures a page whose only matching class scope grants that caller full access
- **THEN** the result reports that the class does not limit that caller

## ADDED Requirements

### Requirement: Only the owner removes a class label under a class policy

Under a class policy, only the unrestricted owner SHALL remove an own class from a stored page, a Records row or a collection's class floor; an owner connector whose deny list withholds a class counts as any other caller. The write boundary SHALL compare the stored own classes with the proposed bytes and SHALL refuse any other caller's removal, naming the class and the owner. With no class scope, any writer MAY remove a label.

#### Scenario: A connector cannot declassify a page

- **WHEN** under a class policy a non-owner write drops `health` from a page's `sensitivity` field
- **THEN** the write is refused, and the error names `health` and says that the owner must remove it

#### Scenario: A fenced owner connector cannot declassify a page

- **WHEN** under a class policy an owner connector whose deny list withholds a class scope drops `health` from a page's `sensitivity` field
- **THEN** the write is refused with the same code as any other caller's removal

#### Scenario: The owner removes a label

- **WHEN** the owner drops `health` from the page
- **THEN** the write succeeds, and the page and its citers stop holding `health` once the recheck runs

#### Scenario: A reader of the class drops a citation

- **WHEN** under a class policy a caller that may read `health` drops a citation of a `health` page from a page it may write
- **THEN** the write succeeds, and the page stops holding `health` once the recheck runs

### Requirement: Only the owner or the owner's exact approval changes the claim rules under a class policy

Under a class policy, the store SHALL admit a relation registry save that alters the claim-rules digest only from the unrestricted owner, or from a delegate under the owner's exact approval of its bytes, which the save spends. The store SHALL refuse any other caller, including a delegate with a grant and an owner connector whose deny list withholds a class from it, with the label-removal code. With no class scope, the registry's own rules apply.

#### Scenario: A connector cannot change which relations carry a class

- **WHEN** under a class policy a non-owner save of the relation registry changes the claim-rules digest, such as an alias for an inheriting relation, an extension under one, or a field bound to one
- **THEN** the save is refused with the same code as a label removal, and the claim rules stay unchanged
- **AND** an owner connector whose deny list withholds a class scope is refused the same way
- **AND** the unrestricted owner's save of the same change applies

#### Scenario: A vocabulary grant does not cover a claim-rule change

- **WHEN** under a class policy a delegate that holds a grant to add relation types saves an extension under an inheriting relation
- **THEN** the save is refused, and the refusal says that a vocabulary grant does not cover the change and that the owner's exact approval of these registry bytes does
- **AND** the same grant still lets the delegate add a relation type that carries no class

#### Scenario: An exact owner approval admits one claim-rule change

- **WHEN** under a class policy the owner approves exactly the pending request of a delegate's claim-rule change, and the delegate retries the same save
- **THEN** the save applies and the approval is spent
- **AND** a later claim-rule change, or a save whose bytes differ from the approved ones, is refused
