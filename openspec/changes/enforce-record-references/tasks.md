## 1. Build

- [ ] 1.1 Parse `enforce`, show it in the normalized contract, and keep the field-grant digest of existing collections unchanged
- [ ] 1.2 Write the one check of D4 and call it from candidate preparation and from the write transaction, for the values that an unrestricted writer adds
- [ ] 1.3 Reject unresolved rows in `bulk_upsert`, imports and import preview, carry a rejection to the rows that rely on it, check before an import collapses repeated keys, and plan an import batch again when its basis moved
- [ ] 1.4 Refuse a retract or key change of a row that is still named, with the bounded list and the cached declarations
- [ ] 1.5 Check stored rows when enforcement turns on or its target or mapping changes
- [ ] 1.6 Add remediation for the four codes, the manifest description, `docs/records.md` and `docs/release.md`

## 2. Proof

- [ ] 2.1 End to end on a store: every scenario of the delta, for a single-field and a composite reference, with an unrestricted and a restricted writer
- [ ] 2.2 On real models: an agent that gets each refusal corrects its call or tells the user what to change, from the reply alone
