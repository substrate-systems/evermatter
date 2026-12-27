# collection-row-references Specification

## ADDED Requirements

### Requirement: The refusal of a link without its whole key proposes one

The refusal of a declaration that leaves fields of a several-field target key without a source SHALL propose a `key` that replaces the reference sent. It SHALL keep a sent source that fits its place alone, fill another place only with a field of the same name and, except the declaring field, the same type, call that a guess, and leave the rest open. It SHALL say so when the declaring collection's natural key holds only some of the mapped fields. The server SHALL NOT store a mapping that the author did not send.

#### Scenario: A revise declares a link by title alone to a parent with two key fields

- **WHEN** Batches has the natural key `fruit` and `batch`, both strings, and a revise declares on `batch` a reference to Batches without `key`
- **THEN** it is refused with `UNSUPPORTED_REFERENCE_TARGET`, the stored definition is unchanged, and the message proposes the reference with `fruit` and `batch` mapped where the collection has string fields of those names, as a guess to check

### Requirement: A target that no link can match is refused as that

A target with a natural-key field that is not a string, date or datetime SHALL be refused naming every key field and each field of a wrong type. That refusal, and the refusal of a derived target, SHALL propose no `key`. A target that the author cannot read SHALL be refused with no key field named.

#### Scenario: The parent's key holds a number

- **WHEN** the target's natural key is `fruit` and `hour`, and `hour` is an integer
- **THEN** the refusal names `fruit` and `hour`, says that `hour` is an integer, and proposes no `key`
