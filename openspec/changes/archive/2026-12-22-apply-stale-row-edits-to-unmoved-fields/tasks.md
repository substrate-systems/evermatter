# Tasks

## 1. Apply a stale edit whose fields did not move

- [x] 1.1 Compare the fields an edit changes between the named version and the current version of a store row, and bind the current version when none differs.
- [x] 1.2 Keep the named version in the edit's receipt as `named_item_hash`, and show it in row history.
- [x] 1.3 Name the stale id and the applied id in the reply.
- [x] 1.4 Apply the same rule in the busy save's check before it queues.
- [x] 1.5 Prove it: an edit of another field applies and history keeps both versions, an edit of the moved field is refused, and a busy edit queues.
