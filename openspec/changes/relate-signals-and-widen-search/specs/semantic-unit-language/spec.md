## ADDED Requirements

### Requirement: One Store Limit Bounds A Statement's Categories
The parser and the save SHALL use one limit of categories per statement: the store's value in `_Schema/unit-limits.yaml`, or 32 without that file. A compact line over it SHALL stay ordinary Markdown, and a rich block over it SHALL fall back to its title category with a `too_many_categories` diagnostic. A save that writes a statement over it SHALL be refused with `too_many_categories`, naming the statement's count and the limit.

#### Scenario: A long list saves under the default
- **WHEN** a store has no `_Schema/unit-limits.yaml` and an agent adds a statement with 10 categories
- **THEN** the save commits and the unit carries all 10 categories

#### Scenario: A list over the limit is refused
- **WHEN** the store's limit is 4 and an agent adds a statement with 5 categories
- **THEN** the save is refused with `too_many_categories`, naming 5 and 4, and nothing is written

### Requirement: A Change Of The Category Limit Derives Every Page Again
The semantic-language binding that each page holds SHALL carry the category limit whenever it is not 8, so that a change of the limit changes every page's binding and the existing re-derive path parses each page again. A limit of 8 SHALL keep today's binding bytes. No parser or structural format number SHALL change for it, and the overlay file's content hash SHALL NOT change.

#### Scenario: Raising the limit turns a stored line into a unit
- **WHEN** a store derived under the limit of 8 holds a hand-written line with 9 valid categories, which is no unit, and the limit is raised to 32
- **THEN** every page's binding changes, the page derives again, and the line is a unit that carries all 9 categories

#### Scenario: Pages saved before and after a change agree
- **WHEN** two pages hold the same 9-category line, one saved before the limit was raised and one after
- **THEN** once the re-derive has run, both answer a search for those categories with a unit

### Requirement: Lowering The Category Limit Never Drops A Stored Unit
A change to a lower category limit SHALL be refused while any current statement carries more categories than the new value, and the refusal SHALL name how many statements on how many pages do.

#### Scenario: A stored long statement blocks a lower limit
- **WHEN** a page holds a stored statement with 6 categories and the owner asks for a limit of 4
- **THEN** the change is refused, naming one statement on one page, and the limit stays as it was

### Requirement: Python And Rust Read The Same Category Limit
The `max_categories` value that the read engine's unit state hands the Rust side beside the vocabulary SHALL be the store's effective limit and SHALL be the only source of the limit that the Rust side reads. A Rust save SHALL refuse a frame that states a different limit than the store. Both engines SHALL build the same binding suffix for the limit.

#### Scenario: A nine-category line in both engines
- **WHEN** a 9-category line is read under the limit of 8 and again after a raise to 32
- **THEN** Python and the Rust side both read no unit under 8 and the same unit under 32, with the same page binding
