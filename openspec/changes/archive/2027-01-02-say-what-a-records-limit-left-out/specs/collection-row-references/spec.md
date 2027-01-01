## ADDED Requirements

### Requirement: A cut list of unresolved values names the way to the rest

Every truncated list of unresolved values SHALL say in `omitted` how many distinct values it left out. Outside one group of a grouped result, and where the source is a Records collection, it SHALL also carry `rest`: for each reference that lost a value, the row query that reads the rows of every unresolved value in the collection. For a single-valued reference that query SHALL order the unresolved rows before all others. For a many-valued one it SHALL expand the reference in each row.

#### Scenario: The named call gives the values that were left out

- **WHEN** a collection holds more unresolved values of one reference than a reply lists, and the caller sends the call in `rest` and follows its cursor
- **THEN** the returned rows hold every unresolved value of that reference
