## 1. Test the engine module in isolation

- [ ] 1.1 Compare the top ten pages and first 150 passages with exhaustive scoring on invented vectors, with and without filters.
- [ ] 1.2 Test empty and small vaults, replacements, deletions, concurrent saves and corrupt rows.
- [ ] 1.3 Build the portable scan, second ranking and exact reads with no serving route.

## 2. Before serving

- [ ] 2.1 Prove background loading, log replay, model changes, memory limits and recovery against fresh loads.
- [ ] 2.2 Verify access and filters against Python, including changes while a request runs.
- [ ] 2.3 Compare the smaller sample and streamed pages with every full scoring decision.
- [ ] 2.4 Compare direct disk scoring, native coverage and total memory across vaults and isolated cells.
- [ ] 2.5 Run the recall suite, restart, shadow comparison and rollback drill before enabling exhaustive reads.
