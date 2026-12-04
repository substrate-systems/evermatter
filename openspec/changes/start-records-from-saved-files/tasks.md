# Tasks

`keep-fields-an-import-does-not-name` merges first.

## 1. Name the tables

- [ ] 1.1 Find the tables of a parsed document by structure, and list them in the save reply with the ready preview call where an import can run.
      Verify: reply tests for nested tables under unfamiliar names, a list of plain values, more than 20 tables, a file over the inspection limit, a file that does not parse, and a vault without a collection store. The card of each file equals today's card.
- [ ] 1.2 Carry the list in the finished `imports.file` reply.
      Verify: one run over invented files that passes the byte limit and the file limit.

## 2. Draft the calls

- [ ] 2.1 Serve the preview without a collection, with its routing and request shape, and list the collections that hold the same rows.
      Verify: tests for one table, two tables, none, a newer export, one that leaves out a field, another file about the same rows in the same format, two lists of one shape, and a caller who is not the owner.
- [ ] 2.2 Draft the create call, then the revise call for an existing collection.
      Verify: one workflow in a vault with the real store previews a file, sends the drafted create and start as they are, sets a person's field, extends the collection from a second file by its drafted calls, refreshes the first file and reads everything back. One case for each draft rule that branches: the key choice, no key, a refresh with a fraction, mixed types, two paths of one name, CSV types, a `time` mapping, more than 64 fields, two tables of one file, each reason for no draft, and a running, a paused and a stranded import.
- [ ] 2.3 Measure a save with a 1 MiB data file, a preview in a generated vault of 20,000 pages and 300 collections, and a drafted revise on 50,000 rows.
      Verify: before and after on the same instrument. Keep the numbers private and state only the outcome.

## 3. Limits, teaching and proof

- [ ] 3.1 Change the automatic limits in `automatic_collection.py` as `capture-structured-work-automatically` now states them.
      Read every text that states a limit: that change's files, `SKILL.md` and `references/planning-records.md`.
      Verify: a create with 20 imported fields, a create with 13 fields that no import fills, a guessed field added later, the tenth and the eleventh creation of a day, and each key that stays refused.
- [ ] 3.2 Teach the rule of design decision 5 in the served contract and the shipped skill, then regenerate the stamps, plugin skills and descriptors with their own tools.
      Verify: the agent-contract and scaffold suites and each generator's own check.
- [ ] 3.3 Prove the behaviour on real models with clients that have no hooks, by the eval-loop method. Use several varied invented exports: a wide table, two files that share an id, an export of lookup lists, and a person who said not to file anything.
      Verify: the run's record names the cases, the arms and the per-case difference. It counts how often an agent makes the useful tables without being asked, and how often it makes a useless one.
- [ ] 3.4 Add a user note, deliver with an independent review, repeat the workflow on the released version, then archive this change with `openspec archive`.
      Verify: the strict OpenSpec gate before and after the archive.
