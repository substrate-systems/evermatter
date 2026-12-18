## 1. Build

- [ ] 1.1 Parse `enforce`, show it in the normalized contract, and keep the field-grant digest of existing collections unchanged
- [ ] 1.2 Write the test of who is bound, which refuses as retryable when an owner's authority cannot be read
- [ ] 1.3 Write the one check of D4 and call it from candidate preparation, from bulk planning and from the write transaction, and refuse an import into a collection with an enforced reference
- [ ] 1.4 Refuse a retract or key change of a row that is still named, with the bounded list and the cached declarations
- [ ] 1.5 Check stored rows when enforcement turns on or its target or mapping changes
- [ ] 1.6 Add remediation for the five codes, the sentence in the reply that turns `enforce` on, the manifest description, `docs/records.md` and `docs/release.md`

## 2. Proof

- [ ] 2.1 End to end on a store: every scenario of the delta, for a single-field and a composite reference, with a bound and an unbound writer, on a vault with and without a connector boundary
- [ ] 2.2 On real models: an agent that gets each refusal corrects its call or tells the user what to change, from the reply alone
