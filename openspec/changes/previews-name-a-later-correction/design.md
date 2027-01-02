## Decisions

1. **A notice beside the words, not new words.** The preview is the page's own text. To cut the old claim out of it, the server would have to find the claim in free prose and write a sentence of its own. A notice only quotes the text that holds now, and it is true for each form of preview.
2. **Only a recorded replacement is a correction.** The relation registry says which relations replace, and the page or the store says which unit replaces which. Dates, categories and words do not decide it, as elsewhere in the product.
3. **One notice for all corrections of the page.** A summary can state a claim in other words than the corrected unit, so the server cannot always tell whether a preview states it. The correction of a claim that stands in the preview word for word comes first, then the newest one, with a count of the rest. So a preview can name a correction of something that it does not mention. That costs room and states nothing false.
4. **The catalogue stores it.** The Python and the native engine read the same rows, so one fold repairs the map and the slice in both. A second column holds the notice for the page's first paragraph, which a connection's reason quotes, because the reason is made from the page and not from the description.
5. **An old catalogue is folded once, in place.** The meta key that says how much the last full fold stored gets a new value. Until that fold ends, the rows serve as stale and the native engine leaves recall to Python.
6. **Skills are left out.** The description of a skill says when to use it, and its observations do not correct that.

## Going back

A release from before this change finds a value it does not know under that key, folds the whole catalogue once and writes descriptions without notices. The extra column stays and is ignored. Going forward again folds once more.

## Open decision: a correction that nothing records

A person or an agent can write a correction as a later paragraph, or as an observation that does not name the old one. Then nothing tells it from an addition, and the previews stay as they are. `replaces` can name a unit or a list item, but not the opening paragraph, and nothing tells the writer that the authored summary still states the old claim.

Recommended: record it when it is written. Let `replaces` also name the opening paragraph, and let the reply to a correction say that the summary still states the replaced text. Then the previews follow with the rule of this change.

Rejected: to guess it from the order on the page, from dates or from the page's history. An addition would be called a correction, and a true preview would become a false one.

## Proof

`tests/test_preview_after_a_correction.py` writes an invented page in two states, as first saved and as corrected, in five forms, and reads every field that previews it. On the code before the change each form fails; the controls (an addition, a later paragraph that names nothing, a summary that is already right) pass. Both engines hold the same cases of the shared cutting rule.
