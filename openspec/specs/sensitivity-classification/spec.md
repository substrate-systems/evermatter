# sensitivity-classification Specification

## Purpose

Sensitivity classes label identity, health and financial material as metadata, so agents keep such material in full and governance can later restrict its disclosure without touching the captured bytes.

## Requirements

### Requirement: Sensitivity classes are registry data

The `sensitivity-classes` vocabulary registry SHALL hold every sensitivity class: a shipped pack and a vault overlay.
- The shipped pack SHALL declare `identity`, `health` and `financial`. The shipped entries SHALL be fixed; the overlay SHALL add entries, and a revert MAY deprecate a vault-added entry. Nothing SHALL remove or deprecate a shipped class.
- Promotion SHALL be `propose-save`.
- Code SHALL NOT hold a list of class keys or branch on one.

#### Scenario: An overlay adds a class

- **WHEN** the owner saves a `sensitivity-classes` entry `legal` through `schema_memory`
- **THEN** a capture may declare `sensitivity: [legal]`, and its result reports the class

#### Scenario: An overlay names a shipped class

- **WHEN** an overlay row names `financial`
- **THEN** the registry reports a finding, and the shipped `identity`, `health` and `financial` stay in force

#### Scenario: A revert deprecates only a vault-added class

- **WHEN** the user reverts the promotion of the vault class `legal`
- **THEN** `legal` is deprecated and stays on the pages that carry it, and no revert can deprecate `health`

### Requirement: A class is a label and governance decides disclosure

A class SHALL be a label with no behaviour attribute. Who reads a page of a class SHALL be decided by governance policy, not by the registry.

#### Scenario: A classified page with no policy

- **WHEN** a page carries `sensitivity: [health]` and the vault has no governance policy
- **THEN** every client signed in as the owner reads the page, as it reads any other

### Requirement: A page's class is metadata that never rewrites captured bytes

A page SHALL carry its classes in the `sensitivity` frontmatter field, as a list of registered class keys. On a page in an append-only tree, only the classify operation SHALL change the field. It goes through the governed pointer write:
- every byte outside the field's value is identical before and after the write;
- the file keeps its path;
- one reason record allows a revert.

A page without the field SHALL read as unclassified.

#### Scenario: Classifying a captured Source

- **WHEN** the owner classifies a Source as `identity` with a reason
- **THEN** the Source's body bytes and path are unchanged, and its frontmatter differs only in `sensitivity`
- **AND** a revert restores the exact previous bytes

#### Scenario: An unknown class

- **WHEN** a capture or classify call, or a plain edit of a compiled page, names a class the registry does not hold
- **THEN** it refuses with `SENSITIVITY_CLASS_UNKNOWN`, names the registered keys, and writes nothing

#### Scenario: A plain edit cannot change the class of a Source

- **WHEN** an edit or correction tries to change a Source's `sensitivity` value
- **THEN** the write refuses with `APPEND_ONLY` and the Source is unchanged

#### Scenario: Reclassifying a Source preserves its sensitivity

- **WHEN** an owner reclassifies a Source to another kind
- **THEN** the Source keeps its `sensitivity` field

### Requirement: A plain edit takes only registered classes

On a compiled page, a non-null `sensitivity` edit SHALL accept only a list of registered keys. A null value SHALL clear the page's classes. Registry validation SHALL apply to a row's `sensitivity` array of strings. A field of another type SHALL remain an ordinary field.

#### Scenario: A plain edit names a string

- **WHEN** an edit of a note sets `sensitivity` to the string `identity`
- **THEN** it refuses with `INVALID_SENSITIVITY` and the note is unchanged

### Requirement: Capture records the agent's classification

`save_source`, `save_evidence`, `create_note` and `save_episode` SHALL accept an optional `sensitivity` list, which the calling agent decides. When a Source or Evidence capture gives none, the capture SHALL apply its Source kind's `sensitivity` attribute when the kind declares one. A kind default SHALL apply only its registered keys and SHALL NOT refuse the capture. The server SHALL NOT infer a class from content by any word list, pattern or model call.

#### Scenario: An agent captures an identity document photo

- **WHEN** an agent saves a photo of a synthetic identity card as Evidence with `sensitivity: [identity]`
- **THEN** the full image bytes are kept, the Evidence page carries `sensitivity: [identity]`
- **AND** the result reports `basis: declared` and the disclosure in force

#### Scenario: A kind default applies

- **WHEN** the vault overlay gives a Source kind `sensitivity: identity` and a capture of that kind declares no class
- **THEN** the Source carries `sensitivity: [identity]` and the result reports `basis: kind-default`

#### Scenario: A kind default names an unregistered class

- **WHEN** a Source kind's default lists `identity` and a key the registry does not hold
- **THEN** the capture keeps the material, applies `identity`, and reports `basis: kind-default`
- **AND** the result names the skipped key, so the owner can register it or fix the kind

### Requirement: Results report the class and the disclosure in force

A completed single-item page capture or classify operation, or a completed row capture with classes, SHALL report `sensitivity` with:
- `classes`
- `basis`: `declared`, `kind-default`, `collection-floor` or `none`
- `disclosure`, taken from live governance state

A row without classes SHALL omit the report. A result SHALL NOT report a restriction that nothing enforces.

#### Scenario: No governance policy

- **WHEN** a vault has no governance policy and an agent captures a page with `sensitivity: [health]`
- **THEN** `disclosure` says that governance is off and every client signed in as the owner reads the page

### Requirement: Collections carry a class floor

A store collection MAY declare a `sensitivity` floor. Each stored row SHALL carry the floor classes in its governance metadata. A row without its own classes SHALL report that basis as `collection-floor`. A file collection SHALL refuse a manifest that declares a non-empty floor.

#### Scenario: A health collection backed by the store

- **WHEN** a store collection declares `sensitivity: [health]` and an agent adds a row without a class
- **THEN** the row's governance metadata carries `health`

#### Scenario: A file collection declares a floor

- **WHEN** a file collection definition declares `sensitivity: [health]`
- **THEN** creation refuses with `INVALID_COLLECTION_MANIFEST`

### Requirement: A row keeps its declared classes

`add_record` SHALL accept an optional list of classes. A store row SHALL store the union of its own classes and the collection's floor in its governance metadata. A file collection SHALL keep its declared classes on the row.

#### Scenario: A file row names a class

- **WHEN** a row in a file collection declares the registered class `financial`
- **THEN** the row stores `financial` and reports `declared` as the basis

### Requirement: Agents keep sensitive material and never protect it by omission

The shipped instructions and workflow skills SHALL tell agents to:
- keep identity documents, government ID numbers, health records and financial statements in full;
- classify them;
- never skip, cover or reduce one to a pointer to protect it;
- ask the owner only when a disclosure decision is genuinely unclear.

#### Scenario: An owner hands an agent their ID-card photos

- **WHEN** an owner asks an agent to keep photos of their identity card
- **THEN** the agent saves the full images in that turn, classifies them `identity`, and says so in one line, without asking for a covered copy

### Requirement: Authenticators stay excluded by default

The shipped instructions SHALL keep the exclusion of authenticators by default: a payment card number, a security code, a password or a live credential. They SHALL name an authenticator as such, so that the exclusion never reads as a rule about identity numbers.

#### Scenario: An owner hands an agent a payment-card photo

- **WHEN** an owner asks an agent to keep a photo of a payment card that shows its number
- **THEN** the agent keeps no card number and asks for a copy with it covered

### Requirement: A labelled row declares the label field

A row that starts a collection with `new_collection` SHALL declare the `sensitivity` array of strings from its own list, and `new_fields` SHALL add that field to a collection that lacks it. The field SHALL NOT count toward the field bound of an automatic collection. A class that the registry does not hold SHALL be refused before a collection or field is declared, and that refusal SHALL also say to give the column another name if the value is no privacy label.

#### Scenario: The first row of a new collection names a class

- **WHEN** `add_record` carries `new_collection` and the registered class `health`
- **THEN** the created collection declares the `sensitivity` field and the row stores `health`

#### Scenario: A later row names a class in a collection without the field

- **WHEN** a row names `health` inside its `item` in a collection that declares no `sensitivity` field
- **THEN** the refusal carries a retry with `new_fields`, and that retry stores the row with `health`

#### Scenario: The first row names an unknown class

- **WHEN** `add_record` carries `new_collection` and a class that the registry does not hold
- **THEN** the write is refused with the registered classes and the advice on the column's name, and no collection exists afterwards

### Requirement: A class written as one string is a list of one

`add_record` and `edit_record` SHALL read a `sensitivity` value that is one string as a list of one class, in the call that declares the field and in a field that is an array of strings. A collection that declares its own `sensitivity` field as a string SHALL keep the text, which is no class.

#### Scenario: The first row writes its class as one string

- **WHEN** `add_record` carries `new_collection` and an `item` with `sensitivity: health`
- **THEN** the created collection declares an array of strings and the row stores the class `health`

#### Scenario: A column of the same name holds text

- **WHEN** a collection declares `sensitivity` as a string and a row writes `ISO 400` in it
- **THEN** the row stores the text and carries no class

### Requirement: The label argument of a row adds its own field

The `sensitivity` argument of `add_record` SHALL ask for the label field by itself: on a collection that lacks the field, the call adds it under the bounds of `new_fields` and saves the row with its label. Where the server may not add the field, the row SHALL be refused and held with the proposed `revise`. A `sensitivity` field of another type SHALL keep its declaration, and SHALL judge the label. A row SHALL NOT be saved without a label that its call carries.

#### Scenario: A later row carries the argument in a collection without the field

- **WHEN** capture is silent and `add_record` carries `sensitivity: [health]` for a collection that declares no `sensitivity` field
- **THEN** the same call adds the field and stores the row with `health`

#### Scenario: A labelled row waits in the queue

- **WHEN** that call is queued behind another save and is applied later
- **THEN** its replay adds the field and stores the row with `health`

#### Scenario: Capture is not silent

- **WHEN** `proactive_capture` is `advisory` and `add_record` carries `sensitivity: [health]` for a collection that declares no `sensitivity` field
- **THEN** nothing is saved, the row is held, and the refusal carries the `revise` that adds the field

#### Scenario: The collection has a sensitivity field of its own

- **WHEN** `add_record` carries `sensitivity: [health]` for a collection whose `sensitivity` field is a number
- **THEN** the row is refused and the field keeps its declaration

### Requirement: A first source kind brings its sensitivity default

When a reclassification gives a source with an open kind its first chosen kind, and the page declares no sensitivity, the page SHALL take the sensitivity default of that kind, as a capture of that kind would. The result SHALL name the classes. A page that declares a class SHALL keep it unchanged.

#### Scenario: The default follows the kind

- **WHEN** a vault kind has the default `health`, and an unlabelled source with an open kind is reclassified to it
- **THEN** the page declares `health` and the result says so
