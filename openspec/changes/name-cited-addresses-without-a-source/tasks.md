The merge of this change waits until the port of the save replies to the other engine is settled, because it changes a reply text.

## 1. Build

- [x] 1.1 Measure the lookup of eight addresses and the parse of a long note on a large invented vault. Apply the limit of D2 to decide where the step runs. Result: D2 bounds the largest case, and the step stays in the save.
- [ ] 1.2 In a new `src/evermatter/cited_addresses.py`, take the added addresses of a write, skip those of D3, look up the rest, and keep the memory of D4.
- [ ] 1.3 Call it after the commit in `src/evermatter/semantic_writes.py`, beside the structure suggestion. A fault there leaves the write and its reply unchanged.
- [ ] 1.4 Carry `unsaved_addresses` through `src/evermatter/mutation_terminal.py` at the default detail, within its ceilings.
- [x] 1.5 Change the adoption passage of `src/evermatter/_scaffold/_Schema/references/engagement.md` as D5 says.
- [ ] 1.6 Regenerate the plugin copies and the files that describe replies, and add the user note.

## 2. Tests, in `tests/test_cited_addresses.py`

- [ ] 2.1 A new note, an edit and an observation each name an address that no Source holds, as a Markdown link and as a bare address. An address in code is not named.
- [ ] 2.2 These name nothing: an address that a Source holds in another spelling of the same canonical form, an address that the page had before, an address without a path, a local host, a Record, a plan item, an entity page, a Source, a recap, and `proactive_capture` at `off`.
- [ ] 2.3 Four or more addresses give three. A repeat for the same caller gives none. A host is quiet after three addresses without a Source, and speaks again after one of them became a Source.
- [ ] 2.4 An index that cannot answer, a fault and the time limit leave the write committed and the reply without a wrong claim.
- [ ] 2.5 A Source that the caller may not read is not disclosed. Another caller's memory does not change this caller's reply.

## 3. Real client

- [x] 3.1 Add the cases `pasted-article-is-kept` and `pull-request-note-saves-no-source` to `benchmarks/membench/outcome/incidents/cases/`. They get their admission lines from the runs of 3.2; until then `tests/test_incident_replay_set.py` names them as not admitted.
- [ ] 3.2 Run both with and without this change. Finish only if more runs keep the article and no run stores the pull request as a Source.
