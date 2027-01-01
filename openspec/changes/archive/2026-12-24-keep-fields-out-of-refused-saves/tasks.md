# Tasks

- [x] 1. Add tests for each refusal that only the row's commit gives; verify that each fails on the earlier code because the field stays declared.
- [x] 2. Declare the fields in the row's store transaction; verify one commit, one event for the fields and one for the row, and that a failure at the row's event leaves neither.
- [x] 3. Verify that two saves at the same time that add different fields both land, and that a save which fetches an original lands with its field.
