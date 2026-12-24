# Tasks

## 1. The list

- [x] 1.1 One worker for each vault builds the served rows and proves the promotion notices, after a start, after a change of the projection, and when an item becomes due with no write.
- [x] 1.2 The start reply takes the last finished build, asks again for every page, waits out its time for a newer build when it knows of a change, and names the time of an older list.
- [x] 1.3 A build belongs to one reader, with the scopes that its connector is denied, and records whether it holds the owner's queues.

## 2. What the reply and the log say

- [x] 2.1 `due_state_unavailable` tells `being_built` from `read_failed`, and the guidance says what `being_built` and `as_of` mean.
- [x] 2.2 The reason, each try and the end of a projection rebuild are logged.

## 3. After the release

- [ ] 3.1 Confirm on a running service that a start reply carries the list once the first build after a restart has ended.
