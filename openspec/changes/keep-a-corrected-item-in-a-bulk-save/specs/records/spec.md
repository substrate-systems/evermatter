## ADDED Requirements

### Requirement: A bulk save keeps an item whose key was corrected

A bulk row whose derived identity belongs to an item with another complete natural key SHALL be `rejected` with `RECORD_NATURAL_KEY_CONFLICT`, not `updated`. The refusal SHALL carry the identity of that item and name the next step for the same item and for a new one. When another item holds the row's natural key, the refusal SHALL name that item. The row of an import SHALL still replace the item.

#### Scenario: A row under the former key

- **WHEN** an item's key was corrected from `loaf` to `rye loaf`, and a bulk save brings a row with the key `loaf`
- **THEN** the row is `rejected`, and the corrected item does not change

#### Scenario: The new item exists

- **WHEN** a new item `loaf` was then appended with an identity of its own, and the bulk row comes again
- **THEN** the refusal names the new item as the holder of the key

#### Scenario: The same row again

- **WHEN** nobody corrected the item, and a bulk save brings its row again
- **THEN** the row is `unchanged`, or `updated` when another field differs
