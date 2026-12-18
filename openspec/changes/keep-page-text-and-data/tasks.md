# Tasks

## 1. Build

- [ ] 1.1 Turn on recall mode and count the page's visible text.
- [ ] 1.2 Read the data blocks of an HTML original in `dataset.query`, with strings that hold JSON objects, the depth check on each block, the existing limits and the removal of secrets on each path with its value.
- [ ] 1.3 Add the look for a saved page, and for every JSON dataset `search` with grouped entries and a path to an object or a single value.
- [ ] 1.4 Add the service-owned field and its sentence in the save reply, `read_page` and search replies, also for a page saved earlier.
- [ ] 1.5 Keep the HTML of a page that has data and no text.
- [ ] 1.6 Give an original whose store cannot be reached its own answer.
- [ ] 1.7 Update the shipped skill and the reference page, regenerate, and add the user note.

## 2. Proof

- [ ] 2.1 Make an invented fixture with the structure and size of the reported page: short sections, counters that read 0, thousands of members, and figures in an object inside a list inside a string, under names that differ from the page's words. The look lists every name. A search for a name that fits the figure gives it in the first entries, within the reply limit, and its exact path works in the next call.
- [ ] 2.2 On ten ordinary articles of different sites, recall mode keeps every paragraph that today's mode keeps and adds at most a tenth of its length on at least eight. If the limit fails, drop recall mode.
- [ ] 2.3 The existing tests of `dataset.query` on JSON, CSV and TSV files pass unchanged, with new cases for filters on a JSON file without `record_path`, and for a member whose value is null. Try invalid, empty, very deep and very large blocks, and an original whose store is away. Each call answers within the existing limits and names the reason.
- [ ] 2.4 Query the data of a page that the caller may not read. The answer is the one for a missing path. Put a card number and a credential under its usual name in a block. Neither comes back.
- [ ] 2.5 Before release, on real models, give a fresh agent the fixture twice: saved by this version, and saved by the version before it. Ask in the page's visible words for three figures and for one that is not there, five times each, once starting from a search hit on a line that reads 0. No answer gives a zero from the text. Each figure is right in at least four of five, and the report names the figures that were right every time. For the missing one, the agent says that it did not find it. State the cost before the run when it is a dollar or more.
- [ ] 2.6 Ask a fresh agent five questions that the text of an ordinary article answers, on a page whose only block is site state. At least four get their answer without a call for the data.
- [ ] 2.7 On the released service, ask the questions of 2.5 about the reported page as it was saved before, and set the incident to fixed after that.
