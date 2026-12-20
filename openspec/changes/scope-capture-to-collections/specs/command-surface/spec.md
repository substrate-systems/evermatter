## MODIFIED Requirements

### Requirement: Settings name each domain's saving value
`memory_settings` SHALL list every domain that carries its own saving-without-asking value and say why a value is not in force: above the vault-wide value, decided by a lower value on a parent (naming it), a key the registry no longer resolves (saying how to reset it), or a value that could not be read (saying that it counts as advisory, and how to repair or reset it). A deprecated domain's value SHALL show as in force, with its replacement named.

#### Scenario: A domain is set to ask first
- **WHEN** the owner changes saving without asking to advisory for the domain `health`
- **THEN** the domain entry carries advisory, the registry keeps the change in its history, the reply says "Saving without asking in health is now advisory" and what it replaced, and the show lists `health` with the value `advisory` and its meaning

#### Scenario: A domain value that could not be read
- **WHEN** the domain overlay holds `proactive_capture: off` without quotes for `health`
- **THEN** the show lists `health` with the value "could not be read", says that it counts as advisory, and names the repair and the reset

## ADDED Requirements

### Requirement: Settings show each collection's saving value
For an unrestricted caller, `memory_settings` SHALL list every collection that carries its own saving-without-asking value, with the value that applies and the scope that holds it. It SHALL say why a value is not in force: above the vault-wide value, decided by a lower value on its chain (naming it), a stranded collection, a collection it could not check, or a value that could not be read.

#### Scenario: A collection is listed by its memory reference
- **WHEN** a collection carries off and an unrestricted caller asks for the settings
- **THEN** the show lists the collection by its memory reference with off, its meaning, what applies and who holds it

### Requirement: Settings never name a collection's title or path
No `memory_settings` reply SHALL name a collection's title or manifest path. A reply SHALL name a collection by its memory reference. A restricted caller's show SHALL carry no collection value and no count of them. Its change, reset or repair of collection values SHALL be refused with one fixed sentence that names no collection.

#### Scenario: A restricted caller learns nothing about a collection
- **WHEN** a restricted caller sets a value for a collection by title
- **THEN** nothing changes, and the reply says only that this caller may not change collection settings

### Requirement: Settings change a collection's saving value
`change` SHALL take `{"saving_without_asking": {"value": ..., "collection": ...}}`, one scope per call. `reset` SHALL take a `collection` argument, as it takes `domain`. Every reply about a collection SHALL state the value that applies, from the resolver, and the scope that holds it.

#### Scenario: A collection is set to ask first
- **WHEN** the owner sets advisory for a collection by its memory reference
- **THEN** the reply names the collection by its memory reference, says that saving without asking in it is now advisory and what it replaced, and the registry keeps the change in its history

#### Scenario: A reset under a quieter domain
- **WHEN** the owner resets a collection whose manifest declares the topic `work`, and `work` carries off
- **THEN** the reply says that `work`'s off still applies

### Requirement: Settings resolve a collection themselves
`change` SHALL resolve a collection by memory reference, `evermatter_id` or exact title, from the collections and the store, never from the context catalogue. It SHALL refuse a name that matches no collection, and a title that matches several, naming the candidates by memory reference. It SHALL refuse a collection in a store this process does not serve, naming the service that serves it. When the store read fails, it SHALL write nothing and name the retry.

#### Scenario: Two collections share a title
- **WHEN** the owner sets a value for a title that two collections carry
- **THEN** nothing changes, and the reply names both candidates by memory reference and no title or path

#### Scenario: A change while the catalogue builds
- **WHEN** the context catalogue is still building and the owner sets advisory for a collection by its title
- **THEN** the tool finds the collection, and the overlay holds advisory for its id

#### Scenario: A collection in a store this process does not serve
- **WHEN** the owner sets a value for a collection by its memory reference, and the collection lives in a store that this process does not serve
- **THEN** nothing changes, and the reply says to send the call to the service that serves the vault

#### Scenario: A store read that fails
- **WHEN** the owner sets a value for a collection by its title, and the store read fails
- **THEN** nothing changes, and the reply says that the collection could not be checked and names the retry

### Requirement: Settings change a collection's value only where it can take effect
`change` SHALL refuse a value above the vault-wide value, naming that value. It SHALL also refuse a value above what the page rule gives the collection's manifest, naming its holder. `reset` SHALL take any collection id or memory reference that the overlay holds, whatever the context catalogue says or whether it can answer. It SHALL remove a stranded value, a value that could not be read, and an entry that names no collection.

#### Scenario: A value above the collection's chain is refused
- **WHEN** a collection's manifest declares the topic `health`, `health` carries advisory, and the owner sets silent for that collection
- **THEN** nothing changes and the reply says that `health` holds advisory for that collection

#### Scenario: A stranded collection value can be reset
- **WHEN** the overlay holds a value for a collection id that no collection holds, and the owner resets it by its memory reference
- **THEN** the value is removed and the show no longer lists it

#### Scenario: A reset while the catalogue cannot answer
- **WHEN** a collection carries advisory, the context catalogue is still building, and the owner resets the collection by its memory reference
- **THEN** the value is removed, and the reply says what now applies

### Requirement: Settings check a whole call before they write
`memory_settings` SHALL check every part of a call before it writes any part. For a collection value, the check SHALL cover the registry's cap, a duplicate kind and match, the overlay hash, and a registry instance that the vault requires but has not assigned. A call that any check refuses SHALL write nothing. A concurrent change can still refuse a later write, such as involvement after a newer preference revision. The reply SHALL then say which settings were written and which were not.

#### Scenario: A mixed call that the cap refuses
- **WHEN** the overlay holds as many entries as its cap, and one call changes the involvement level and sets a value for a collection with no entry
- **THEN** the reply names the cap, and neither the involvement level nor the overlay changes

#### Scenario: A concurrent preference change after the collection value is written
- **WHEN** one call sets a collection's value and the involvement level, and another session changes the involvement level after the checks
- **THEN** the collection value is written, the involvement change is refused as a conflict, and the reply says which setting was written and which was not

### Requirement: The stale-change check covers only what the caller may learn
For an unrestricted caller, the stale-change check SHALL cover each overlay entry as read: its kind, its match, and its value or the fact that it could not be read. It SHALL cover no state that the context catalogue derives. For a restricted caller, it SHALL cover no part of the overlay.

#### Scenario: A catalogue build does not make settings stale
- **WHEN** the owner was shown the settings, and the context catalogue then finishes a build that makes a collection value stranded
- **THEN** the owner's next change is not refused as stale

#### Scenario: A restricted caller is not told of a collection change
- **WHEN** a restricted caller was shown the settings, and the owner then sets a collection's value
- **THEN** the restricted caller's next change is not refused as stale

### Requirement: Settings repair an unreadable collection settings file
When the `capture-scopes` overlay cannot be read, `memory_settings` `{"repair": "capture-scopes"}` SHALL write the newest kept version that reads, else an empty overlay. Its reply SHALL name each lost change by time, reason and after-hash, and ask the owner to set it again. After a clear, it SHALL name the newest change and say that every value is gone. The repair SHALL be refused while the overlay reads. Until then, `change` and `reset` SHALL refuse a collection value, naming the repair.

#### Scenario: A broken file is repaired
- **WHEN** the overlay holds invalid YAML, an earlier kept version reads, and the owner calls the repair
- **THEN** the overlay holds that kept version, and the reply names the newest kept version's change by time, reason and after-hash, says to set it again, and says which values now apply

#### Scenario: A repair that finds no readable version
- **WHEN** the overlay holds invalid YAML, no kept version reads, and the owner calls the repair
- **THEN** the overlay is empty, and the reply names the newest kept version's change, says that every collection value is gone, and asks the owner to set them again

#### Scenario: A change while the file cannot be read
- **WHEN** the overlay holds invalid YAML and the owner sets a value for a collection
- **THEN** nothing changes, and the reply names the repair

#### Scenario: A readable file is not repaired
- **WHEN** the overlay reads and the owner calls the repair
- **THEN** nothing changes, and the reply says that the file can be read and names the reset
