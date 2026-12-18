# Tasks

## 1. Build

- [ ] 1.1 Turn on recall mode and count the page's visible text.
- [ ] 1.2 Read the data blocks of an HTML original in `dataset.query`, with strings that hold JSON objects, the depth check on each block, the existing limits and the same removal of secrets as the page's text.
- [ ] 1.3 Add `search`, the path syntax with `[]` and a path to an object, for every JSON dataset.
- [ ] 1.4 Add the service-owned field and its sentence in the save reply, `read_page` and search hits.
- [ ] 1.5 Keep the HTML of a page that has data and no text.
- [ ] 1.6 Give an original whose store cannot be reached its own answer.
- [ ] 1.7 Update the shipped skill and the reference page, regenerate, and add the user note.

## 2. Proof

- [ ] 2.1 Make an invented fixture with the structure of the reported page: short sections, counters that read 0, and one block whose figures sit in an object inside a list inside a string, among large unrelated members. One `search` call returns each figure, and each returned path works in the next call.
- [ ] 2.2 On ten ordinary articles of different sites, recall mode keeps every paragraph that today's mode keeps and adds at most a tenth of its length on at least eight. Record on how many pages the sentence of D4 appears. If the limit fails, drop recall mode.
- [ ] 2.3 Try invalid, empty, very deep and very large blocks, and an original whose store is away. Each call answers within the existing limits and names the reason.
- [ ] 2.4 Query the data of a page that the caller may not read. The answer is the one for a missing path. Put a card number in a block, and it does not come back.
- [ ] 2.5 Before release, on real models, ask a fresh agent for three figures of the fixture and for one that is not there, five times each, once starting from a search hit on a line that reads 0. No answer gives a zero from the text, and the last question gets "not on the page". State the cost before the run when it is a dollar or more.
- [ ] 2.6 On the released service, ask the same of the reported page, and set the incident to fixed after that.
