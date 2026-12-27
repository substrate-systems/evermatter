## ADDED Requirements

### Requirement: Every stored original has a copy in a second account

The platform SHALL copy every object of the Cloud media bucket into a bucket of a second provider account in the EU, including the objects that existed before. The second account SHALL have its own owner key. No key that a running service or the replication rule holds SHALL be able to delete a version in either bucket.

#### Scenario: A new original

- **WHEN** a cell offloads an original
- **THEN** a copy with the same name, size and recorded digest appears in the second account
- **AND** the cell sends the bytes once

#### Scenario: The first account's owner key deletes a version

- **WHEN** the owner key of the first account deletes a stored version
- **THEN** the copy in the second account stays

### Requirement: An original leaves the volume only when its copy exists

While the store policy requires a copy, a cell SHALL evict an original only when the media edge has just confirmed both the pinned version and a copy of the same name, size and recorded digest. A missing answer about the copy SHALL count as no copy. Offload and uploads SHALL NOT wait for the copy.

#### Scenario: The copy has not arrived

- **WHEN** an original is eligible for eviction and the second bucket does not hold its name
- **THEN** the original stays on the volume
- **AND** a later pass evicts it once the copy is there

#### Scenario: The edge has no second bucket

- **WHEN** the policy requires a copy and the edge gives no answer about one
- **THEN** the cell evicts nothing

### Requirement: A read survives the loss of a version in the first bucket

When the first bucket does not hold a version, the media edge SHALL serve a read of it from the copy of the same name. The cell SHALL verify the bytes as it does for every read. A HEAD SHALL still report the version as absent.

#### Scenario: A lost version is read

- **WHEN** the owner opens an evicted original whose version is gone from the first bucket
- **THEN** the owner gets the original from the copy
- **AND** the operator gets an alert

#### Scenario: The copy holds other bytes

- **WHEN** the bytes of the copy do not match the original's recorded digest
- **THEN** the read fails and no file appears on the volume

### Requirement: A deletion reaches the copy

At least once a day the media edge SHALL hide in the second bucket each name that carries a hide marker in the first bucket. The provider SHALL then delete it after the same grace as in the first bucket. The edge SHALL NOT hide a copy because its name is missing from the first bucket.

#### Scenario: A deleted memory

- **WHEN** the purge has hidden the names of a deleted cell in the first bucket
- **THEN** the next pass hides the same names in the second bucket
- **AND** the provider deletes them after the grace

#### Scenario: A name vanishes without a marker

- **WHEN** a name is gone from the first bucket and no hide marker names it
- **THEN** its copy stays current

#### Scenario: A pass fails

- **WHEN** a pass stops half-way
- **THEN** the next pass hides the names that still have a marker and a current copy

### Requirement: Missing copies are reported

The media edge SHALL report how many current objects of the first bucket are older than one day and have no matching copy, when the last pass finished, and how many reads used the copy. The report SHALL name no object and no cell. An alert SHALL fire when an object stays without a copy, when no pass has finished for two days, and when a read used the copy.

#### Scenario: A copy failed

- **WHEN** the provider did not copy an object within a day
- **THEN** the report counts it and the alert fires
- **AND** its original stays on the volume while the policy requires a copy
