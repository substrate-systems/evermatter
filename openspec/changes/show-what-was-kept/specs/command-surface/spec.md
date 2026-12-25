## ADDED Requirements

### Requirement: An empty search says what it does not prove

When `search_memory` finds nothing, its `user_summary` SHALL say that this does not prove that the thing was never saved, and SHALL name what the search did not read: the rows of collections, words inside pictures, or the part outside a narrower scope or filter. It SHALL name nothing that was read. `next_action` SHALL name the call that lists the saves of a day. The read engine SHALL give the same words.

#### Scenario: Nothing found in the whole memory

- **WHEN** a search without filters over the whole memory has no hit
- **THEN** `user_summary` starts "Found no matches in your notes." and says that lists were not searched

#### Scenario: Nothing found in a part

- **WHEN** a search with a filter has no hit
- **THEN** `user_summary` says that only a part was searched

#### Scenario: Something found

- **WHEN** a search has a hit
- **THEN** its sentence is unchanged
