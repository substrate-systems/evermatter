## 1. Blank values of removed fields

- [ ] 1.1 In the shared revise preparation, find removed optional fields whose items hold only blanks, so validate and revise agree, and refuse a value or a required blank with the remedy.
- [ ] 1.2 Clear those blanks through the collection's ordinary batched writes (Records `bulk_upsert`, Planning update), each batch its own commit, then run the revise, clearing in its mutation any blank added meanwhile.
- [ ] 1.3 Report the cleared count in validate and beside the revise receipt.
- [ ] 1.4 Prove each scenario in the store suites: items, typed and summary layouts, Planning, edit-back, validate, a concurrent blank and the refusals.
