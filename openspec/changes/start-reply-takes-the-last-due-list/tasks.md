# Tasks

## 1. The list

- [x] 1.1 One worker for each vault builds the served rows, their release answers and the promotion notices.
- [x] 1.2 The start reply takes the last finished build, asks again only for pages whose answer can have changed, and names the time of an older list.
- [x] 1.3 The list of a caller who may see the whole vault is stored beside the projection and answers after a restart.

## 2. What the reply and the log say

- [x] 2.1 `due_state_unavailable` tells `being_built` from `read_failed`.
- [x] 2.2 The reason, each try and the end of a projection rebuild are logged.

## 3. After the release

- [ ] 3.1 Confirm on a running service that the first start reply after a restart carries the last list with its time.
