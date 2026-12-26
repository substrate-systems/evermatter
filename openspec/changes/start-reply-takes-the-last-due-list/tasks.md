# Tasks

## 1. The list

- [x] 1.1 One worker for each vault builds the served rows and proves the promotion notices: after the start of a server process for the owner without connector limits, at the first start reply of every other reader, after a change of the projection or the review state, and when an item becomes due with no write.
- [x] 1.2 The start reply takes the last finished build, asks again for every page, asks for a newer build after a change without waiting for it, and names the time of an older list. Age alone asks for a build and says nothing.
- [x] 1.3 A build belongs to one reader, with the scopes that its connector is denied, and records whether it holds the owner's queues.
- [x] 1.4 The background pauses ten times as long as its builds took, and at least a minute. It tries a failed build once more after five minutes, and logs one that runs for longer than ten. A reply that knows of a change asks at once.
- [x] 1.5 A reader that something is withheld from gets one fixed marker in place of `as_of`.
- [x] 1.6 In both storage modes, a start with a projection that is missing, unreadable or of an older version rebuilds it, and builds the list after that, without a conversation.
- [x] 1.7 Where no finished build can answer, the reply builds the list itself in the time that it has, once for each reader and process until one such build succeeds. It waits for no other build.
- [x] 1.8 A page that is gone or withheld since the build takes the items that do not hold without it off the list. The other items stay, also the findings about the roles of other pages. A page that is gone counts as a known change, also when no policy withholds anything.
- [x] 1.9 A dismissed finding about the role of a page leaves an older list at once.
- [x] 1.10 A build that ends after its store closed holds up no build of the next start.

## 2. What the reply and the log say

- [x] 2.1 `due_state_unavailable` tells `being_built` from `read_failed`, also when the rebuild of the projection fails, and the guidance says what `being_built` and `as_of` mean.
- [x] 2.2 The reason, each try and the end of a projection rebuild are logged.

## 3. After the release

- [ ] 3.1 Confirm on a running service that a start reply carries the list once the first build after a restart has ended.
