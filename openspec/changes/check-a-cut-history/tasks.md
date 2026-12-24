## 1. The check

- [x] 1.1 Write failing tests for a removal event on plain rows, typed rows, an imported row with its original, an imported event whose original text is cut, two removals in one event, a split list and the store's copy, and for each kind of tampering that the spec names.
- [x] 1.2 Add the proofs on a large collection, a stop at every step, planning collections and imported collections that brought their own history.
- [x] 1.3 Define the fixed list behind the new number and its format number, and prove that an added column or another value form keeps an old removal valid.
- [x] 1.4 Add the schema step: store version number and compatibility ids. No history trigger changes.
- [x] 1.5 Teach every history check (cold, from a watermark, inspection, published copy) to accept a named event or description under its newest removal, and to check every neighbour event against the stored numbers.
- [x] 1.6 Hold each named event to the complete form of its kind, and each stored version, description and source to an event that wrote it.
- [x] 1.7 Say in the inspection what the history no longer proves.
- [x] 1.8 Say in the deployment document that an older release refuses the store and how to go back.

## 2. Delivery

- [ ] 2.1 Get two independent reviews of the check.
- [ ] 2.2 Ship it at least one release before the command of `forget-a-statement-everywhere`.
