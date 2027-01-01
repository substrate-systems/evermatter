# Tasks

## 1. Before the code

- [ ] 1.1 Play the help texts, rows, replies and refusals of this design to real models, with the tools stubbed by a small script and no product code. Use the released skill text for one client and no skill for another, a Claude model and an OpenAI model, three invented subjects, and three draws per case at different times. State the cost first; the whole test stays below 5 US dollars, or the owner agrees to more.
- [ ] 1.2 The cases: done; done with archive; a second app that reports the same occurrence; an old row; pills of 23:00 at 00:20; two days open; skip next week ahead; move one; add an hour; stop the series; the last one skipped. A case fails when a wrong occurrence is closed or the series ends by accident. Count how often a model sends `confirm_occurrence` after a refusal without the person's word. If it does so in any draw of the second-app case, change the refusal before the build.
- [ ] 1.3 Wait until `let-agents-read-whats-due` is on `main`, and fit the agenda delta to what it shipped.

## 2. The rule

- [ ] 2.1 Add `python-dateutil` as a direct dependency. Write one module that checks a rule against its first day, completes it, turns `COUNT` into `UNTIL`, gives the next occurrence on days alone, and turns a day, a time and a zone into an instant.
- [ ] 2.2 Prove it: each accepted rule gives the same series when every occurrence becomes the new start; a rule that matches no day is refused without a search; `UNTIL` on the day of a timed occurrence includes it; the skipped and the repeated hour read as specified.

## 3. Planning

- [ ] 3.1 Add the five fields as a set with the first write that needs them, and read them only in a plan that declares all five with their types.
- [ ] 3.2 Write close, skip, move, change and end as one function from the stored item, the sent changes and the time to the final item or a refusal. Call it where each route makes its final values: `planning.update` and `planning.triage`; `record_inputs.update` under `CollectionWriter.update_record`; and `edit_back._item_change`. Search for other callers that write a plan item.
- [ ] 3.3 Prove each route with one close on a store plan and one on a plan in files: triage, update, a retried and a resumed write, a curation step, and an edited page.
- [ ] 3.4 Make `validate` refuse what the commit refuses. Keep the completion advisory away from a closed occurrence.
- [ ] 3.5 Hand a write on an item with these fields from the read engine to Python, and prove that the engine still serves the writes that it serves today.

## 4. The agenda

- [ ] 4.1 Index a timed or repeating item as a deadline, by its instant. Hold the day of the index and the `tzdata` version in `store_meta`, and bring the entries up to date before an agenda read, in one bounded write.
- [ ] 4.2 Make the read engine hand back a read when the index is for another day, and keep no recall answer across a change of day.
- [ ] 4.3 Add the new values to the due row, the census row and `row_schema`, and the word that an item repeats to recall's row.
- [ ] 4.4 Prove that recall in Python and in the read engine gives the same block for a store with timed and repeating items, and an unchanged block for a store without them. Measure the first read of a day on a large invented plan.

## 5. What agents read

- [ ] 5.1 Update the help of `add_plan_item` and `edit_plan_item`, the planning reference of the skill, and the recall rule that tells an agent to set a status. Regenerate the tool fixtures.
- [ ] 5.2 Repeat the cases of 1.2 on the built change, three draws each at different times, under the same limit on cost. Play an ordinary item, done and archived, on the last release and on the change: it must not differ.

## 6. Delivery

- [ ] 6.1 Add the user note, and run the strict OpenSpec gate and the tests of the changed files.
- [ ] 6.2 After the release, watch one connected agent read, close and read again on the installed service, and read a daily item on the day after nobody closed it. Write down the date and what was seen, then archive this change.
