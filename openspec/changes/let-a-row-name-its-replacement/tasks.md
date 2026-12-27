# Tasks

## 1. Store
- [ ] 1.1 Write `replaced_by` on the `retract` effect and into its hashed material, and verify chains with and without it.
- [ ] 1.2 Record the new row on each retraction of a rekey, split and merge, and end it on undo.

## 2. Calls
- [ ] 2.1 `records.retract` takes and checks `replaced_by`; its reply names the fields only the removed row held and the rows that link to it.
- [ ] 2.2 The refusal of a removed row's id carries the replacement for a caller who may see it.
- [ ] 2.3 A save that brings a replaced row back names the row that had replaced it.
- [ ] 2.4 The links report names the replacement beside a link to a replaced row.

## 3. Rust
- [ ] 3.1 The save and read paths know the replacement, or hand the call to Python.

## 4. Proof
- [ ] 4.1 On a copy of a store with existing retractions, every chain verifies before and after.
- [ ] 4.2 A real-model case: a concert saved twice, one row removed in favour of the other, then asked for by its old id.
