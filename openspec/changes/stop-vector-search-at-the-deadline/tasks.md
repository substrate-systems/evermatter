# Tasks

## 1. Statement vector lane

- [ ] 1.1 The matrix load runs once on a background thread, and a search waits for it until its deadline
- [ ] 1.2 The lane asks between release decisions; an undecided page is left out
- [ ] 1.3 A lane that ends at the deadline reports `unavailable` with reason `request_budget`, and the word matches answer

## 2. After a refusal

- [ ] 2.1 The fallback of the statement metadata read keeps to the result limit

## 3. Reply

- [ ] 3.1 `_search_notice` puts the time notice before the start-up notice

## 4. Proof

- [ ] 4.1 A slow load, a wait for a load and a slow release decision each end in time, name `vector` and return the word matches
- [ ] 4.2 A page that the caller may not see never appears when the decision was cut
- [ ] 4.3 The reply with time left is byte-identical to the reply before the change
- [ ] 4.4 The load ends by itself and the next search uses it
