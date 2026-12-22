# Spec Delta

## Purpose

Keep each sub-second command under its latency bar: bound its work in every pull request, judge it on each installed service, and keep each miss visible until it is fixed.

## ADDED Requirements

### Requirement: A pull request cannot add much work unnoticed

A check SHALL count the work of each core case at the base and at the head of a pull request, on two vault sizes. The count SHALL include work inside SQLite. The check SHALL fail in each of these cases:
- the work rises by more than 10% over the base;
- the work grows more with the vault than it does at the base;
- the work rises above the tolerance, and the pull request states no reason;
- the pull request removes a case.

#### Scenario: Ordinary change

- **WHEN** a pull request changes a core case's count by less than the tolerance
- **THEN** the check passes without a declaration

#### Scenario: A bound case loses its stable count

- **WHEN** a case gives one count at the base and different counts at the head, also after the check counted it again
- **THEN** the check fails, and gives the line to add after the owner's approval

### Requirement: A new pass over the vault fails, however small

The check SHALL count the steps of each Python function and the walks of each table. It SHALL fail when a function does more for each page of the vault than at the base, or when the queries walk a whole table more often. The share of the case's work SHALL NOT matter.

#### Scenario: A pass starts to walk the whole vault

- **WHEN** a pull request makes a core read visit every page
- **THEN** the check fails, and names the case and the function

#### Scenario: A small new pass in a large command

- **WHEN** a pull request adds a loop over all pages to a recall case, and the case's work rises by less than the tolerance
- **THEN** the check fails, and names the case and the function

#### Scenario: A function moves

- **WHEN** a pull request renames a function that visits every page, and the case does no more work
- **THEN** the check passes

#### Scenario: A lookup becomes a full scan

- **WHEN** a pull request replaces an indexed query with a full table scan
- **THEN** the check fails, and names the case and the table

### Requirement: The engine's own work counts

The check SHALL count the work of the engine for each case that the engine serves, for page reads and for records. It SHALL fail a pull request whose engine no longer serves a case that the base's engine serves. It SHALL name each kind of case that the engine does not serve.

#### Scenario: The engine gets slower

- **WHEN** a pull request makes the engine do 15% more work for a page that it serves, and Python does the same as before
- **THEN** the check fails, and names the engine's case

### Requirement: Many small rises do not add up

The check SHALL also compare the head with an anchor, with a wider limit of 20%. The anchor SHALL be a fixed commit that no release moves. It SHALL fail a pull request that takes a case above that limit, and one that adds work to a case above it. It SHALL NOT fail a pull request that adds no work to such a case. When the anchor has no count for a case, the check SHALL fail each rise of that case that it can tell from no change.

#### Scenario: A slow creep

- **WHEN** each of many pull requests adds 1.9% work to a case, with several releases among them, and the next one takes the case above the wider limit
- **THEN** the check fails that pull request, and names the case and the ratio

#### Scenario: A pull request after an approved rise

- **WHEN** the owner approved a rise of 30% that is on `main`, and another pull request leaves the case as it is
- **THEN** the check passes, and says that the base is above the limit

### Requirement: The anchor moves only in the open

The base revision SHALL name the anchor in one file. While that file names no commit, the anchor SHALL be the oldest release that holds the check. A pull request that changes the anchor SHALL fail without the owner's approval when a case does more work at the new anchor than at the old one. An anchor that cannot be counted SHALL fail the check by name.

#### Scenario: Nobody sets the anchor

- **WHEN** the file names no commit, and ten releases hold the check
- **THEN** the anchor is the oldest of the ten

#### Scenario: A pull request moves the anchor past a rise

- **WHEN** a pull request names a newer commit, and one case does 15% more work there
- **THEN** the check fails, names the case, and gives the line to add after the owner's approval

#### Scenario: The anchor no longer builds

- **WHEN** the anchor's counts are not in the cache, and its engine cannot be built
- **THEN** the check fails, and names the anchor

### Requirement: No count is stored or published

The check SHALL count each revision that it compares. The repository SHALL hold no count and no limit for a single case. The public log, the report and each failure SHALL give ratios only. The counts of the anchor MAY stay in the CI cache under its commit.

#### Scenario: A case fails

- **WHEN** a case does more work than its limit allows
- **THEN** the public log names the case and the ratio, and holds no count

### Requirement: A pull request cannot weaken its own check

The checker and the existing cases SHALL come from the base revision.

#### Scenario: A pull request edits the checker

- **WHEN** a pull request changes the checker so that every case passes
- **THEN** the base revision's checker still judges that pull request

### Requirement: Only the owner allows a slower case

A case SHALL pass one of its limits only when the pull request names the owner's approval: the case, what the owner allows, and the date. An approval SHALL allow only what it names. A ratio SHALL bound the head against its base and against the anchor. The independent review MUST confirm that approval.

#### Scenario: A pull request only explains a large rise

- **WHEN** a pull request adds 12% work to a case and states a reason, and names no approval
- **THEN** the check fails, and gives the line to add after the owner's approval

#### Scenario: An approved ratio meets a new table walk

- **WHEN** the owner allowed 1.25 times the work of a case, and the pull request also adds a walk of a whole table
- **THEN** the check fails, and names the table

#### Scenario: A case does more than the owner allowed

- **WHEN** the approval allows 1.25 times the work, and the case does 1.30 times
- **THEN** the check fails, and names both ratios

### Requirement: A core command without a case is visible

The check SHALL list each sub-second command without a case, and SHALL fail a pull request that makes the list longer. A command MUST have a case before the core serves it by default.

#### Scenario: A new sub-second command has no case

- **WHEN** a pull request adds a sub-second command without a case
- **THEN** the check fails and names the command

### Requirement: An installed service judges every sub-second command

The service SHALL judge each sub-second command against a live latency bar, whichever implementation serves it, from records that survive a restart. It SHALL judge a command apart from every other command with which it shares an internal or a public name, and SHALL count a call that the core refused apart from a call that it served. It SHALL confirm a miss from the number of slow calls in a block of calls. A command with too few calls SHALL be `unknown`.

#### Scenario: Python serves a slow command

- **WHEN** a sub-second command that Python serves met its bar before, and then has 5 slow calls among the first 20 of a block
- **THEN** the service confirms a miss for that command

#### Scenario: The service restarts within a block

- **WHEN** a service restarts after 10 calls of a block
- **THEN** the block continues with the next call

#### Scenario: Too few calls

- **WHEN** a command has fewer than 20 calls in 14 days
- **THEN** its verdict is `unknown`, and the doctor check says that only the pull request check protects it

### Requirement: A confirmed miss opens one item

On a confirmed miss, the service SHALL open one item for the command, and SHALL update it while the miss lasts. The doctor check SHALL fail while an item is open, and the bootstrap advisory SHALL name the command, the implementation, the counts, the longest stage and the last release on which the command met its bar. A command that Python serves and that never held its bar on that installation SHALL show `not met yet` and SHALL NOT open an item.

#### Scenario: A client starts after a miss

- **WHEN** a client starts a session while an item is open
- **THEN** its bootstrap names the command, what made it slow and the last good release

### Requirement: Only a full clean block shows recovery

Only a full block of 60 calls with fewer than 8 slow ones SHALL close an open item or count towards arming. Any other block SHALL change nothing. A call that failed or was refused within the bar SHALL NOT count.

#### Scenario: The command recovers

- **WHEN** a full block of 60 calls after a miss has fewer than 8 slow calls
- **THEN** the item closes, and the doctor check passes

#### Scenario: People stop using a slow command

- **WHEN** a command with an open item gets 25 fast calls and then none for a month
- **THEN** the item stays open

#### Scenario: One burst of slow calls

- **WHEN** 8 of the 60 calls in a block are slow, all within one minute
- **THEN** the block confirms no miss, closes no item, and does not count towards arming

### Requirement: A slow core read goes back only when Python is faster now

After a confirmed miss of a read that the core serves, the service SHALL compare the core with Python on the same current calls. It SHALL leave the read with Python when Python was slow on fewer of them by the stated margin. It SHALL decide only after all calls of the comparison, and from no earlier measurement.

#### Scenario: Python is faster on the same calls

- **WHEN** a read misses, and in the comparison only the core was slow on at least 5 more calls than only Python was
- **THEN** Python keeps the read
- **AND** the doctor check shows the comparison

#### Scenario: Python is slower on the same calls

- **WHEN** a read misses, and in the comparison Python was slow on more calls than the core
- **THEN** the core serves the read again, and the item stays open

### Requirement: Python keeps a read that the core lost

Python SHALL keep the read across releases until the core meets the bar beside it.

#### Scenario: A release arrives while Python holds the read

- **WHEN** a new release starts, and the core has not met the bar beside Python
- **THEN** Python still serves the read

### Requirement: A save moves only by the owner's hand

A write SHALL NOT move between implementations without the owner.

#### Scenario: A core save is slow

- **WHEN** a save that the core serves has a confirmed miss
- **THEN** the core keeps the save, and the item stays open for the owner

### Requirement: An open item stops further moves

No further command SHALL move to the core by default while a core command has an open item, or while Python holds a read that the core lost, unless the owner overrides it.

#### Scenario: A second command is ready

- **WHEN** a release would move a second command to the core while the first has an open item
- **THEN** Python still serves the second command
