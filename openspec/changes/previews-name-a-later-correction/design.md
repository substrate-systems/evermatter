## Decisions

1. **A notice beside the words, not new words.** The preview is the page's own text. To cut the old claim out of it, the server would have to find the claim in free prose and write a sentence of its own. A notice only quotes the text that holds now, and it is true for each form of preview.
2. **Only a recorded replacement is a correction.** The relation registry says which relations replace, and the page or the store says which unit replaces which. Dates, categories and words do not decide it, as elsewhere in the product.
3. **A correction is quoted only beside the words that it corrects.** A preview gets "Later correction:" and the text that holds now only where its words state the replaced text, word for word. A summary that was written again after the correction can already hold a newer value, and nothing records when a summary was written. So a preview that stands for the whole page and states no replaced text only gets a count, "(1 corrected line on this page)", which names no value and no order in time. A preview that states only the text that holds now gets nothing. The words are compared before they are cut to their room, so a claim that the cut shortens still gets its correction. A claim that the summary states in other words is then counted and not quoted: that is less than a quote, and it is never false.
4. **A connection's reason answers for its line.** It quotes one line, so only a correction of that line belongs to it. Otherwise it stays as it is, without the count. The line is compared as the page writes it, before a link is shown by its name.
5. **Some texts are counted and not quoted.** Every caller shares a row, so a notice names no link. Where the text that holds now has a link, the text without it would have a hole. Where it has an end date, it can stop holding on a day on which no row is folded again. Both give the count, before that day too.
6. **The catalogue stores it.** The Python and the native engine read the same rows, so one fold repairs the map and the slice in both. One new column holds the corrections of the page, folded for comparison, for the reason of a connection, because that reason is made from the page and not from the description. A second one identifies the replacements that the store held for the page when its row was made.
7. **A replacement that the store holds as a relation alone moves no page.** Neither the page's signature nor the store's page log tells of it. Each fold therefore reads the store's current replacements once and folds the pages whose row was made with others, so a relation that is retired takes its notice with it. Where they cannot be read, the row says so, and the next fold that can read them folds it again.
8. **An old catalogue is folded once, in place.** The meta key that says how much the last full fold stored gets a new value, and the readers that decide on a fold ask for that value, also when no page moved. Until that fold ends, the rows serve as stale and the native engine leaves recall to Python.
9. **Skills are left out.** The description of a skill says when to use it, and its observations do not correct that.

## Going back

A release from before this change finds a value it does not know under that key, folds the whole catalogue once and writes descriptions without notices. The two extra columns stay and are ignored. Going forward again folds once more. Two releases that serve one catalogue at the same time each undo the other's fold, so the catalogue is folded again and again for as long as both run.

## Open decision: a correction that nothing records

A person or an agent can write a correction as a later paragraph, or as an observation that does not name the old one. Then nothing tells it from an addition, and the previews stay as they are. `replaces` can name a unit or a list item, but not the opening paragraph, and nothing tells the writer that the authored summary still states the old claim.

Recommended: record it when it is written. Let `replaces` also name the opening paragraph, and let the reply to a correction say that the summary still states the replaced text. Then the previews follow with the rule of this change.

Rejected: to guess it from the order on the page, from dates or from the page's history. An addition would be called a correction, and a true preview would become a false one.

## Proof

`tests/test_preview_after_a_correction.py` writes an invented page in two states, as first saved and as corrected, in five forms, and reads every field that previews it. On the code before the change each form fails; the controls (an addition, a later paragraph that names nothing, a summary that is already right) pass. It also reads pages whose previews nobody corrected, and an older catalogue through the entry that every reader uses, with and without a server. `tests/test_context_catalogue_store_mode.py` records a correction as a relation alone, retires it, and reads the row after each fold. Both engines hold the same cases of the rule for a quoted line and of the cutting rule, and `native/test_recall_work_parity.py` compares whole replies in five forms.
