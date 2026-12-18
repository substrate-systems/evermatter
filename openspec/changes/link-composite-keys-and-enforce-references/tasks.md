## 1. Composite references

- [ ] 1.1 Parse and validate `with` on create, revise and pack preview through one target-shape rule
- [ ] 1.2 Return row-level reference values, and build the key text in one function for forward and inverse resolution
- [ ] 1.3 Carry composite values through related, paths, filters, grouping, inverse, SQL `__ref`, warnings and inspect, and require every sibling field to be readable
- [ ] 1.4 Update the manifest description that agents read and the Records documentation

## 2. Enforced references

- [ ] 2.1 Check enforced values before commit for create, append, update and bulk writes
- [ ] 2.2 Refuse a retract or key change of a row that a readable enforced reference names
- [ ] 2.3 Refuse to turn enforcement on while stored values do not resolve
- [ ] 2.4 Check enforced values in import preview and in each batch

## 3. Proof

- [ ] 3.1 End to end on a store: link by a two-field key, read through it, refuse an unresolved save, refuse a retract, and show that withheld and missing rows read alike
- [ ] 3.2 On real models: an agent declares a two-field reference, and recovers from each refusal without telling the user a false state
