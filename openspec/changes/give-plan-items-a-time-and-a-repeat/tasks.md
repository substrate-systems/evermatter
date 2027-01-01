# Tasks

## 1. Before the code

- [ ] 1.1 Play the help texts, rows, replies and refusals of this design to real models, with the tools stubbed by a small script and no product code. Use a Claude model with the released skill text and an OpenAI model without it, and three draws per case at different times, each with another invented subject. The 18 cases make 108 runs, and with the repetition in 5.2 there are 216. At about 2 US cents a run, with cached instructions and a mid-size model of each maker, both together cost about 4.30 US dollars. That is an estimate: check it on the first ten runs, and stop at 5 dollars for both unless the owner agrees to more.
- [ ] 1.2 The cases: done; done with archive; a second app that reports the same occurrence; an old row; pills of 23:00 taken at 00:20 with yesterday's open; pills closed at 23:10 and reported again at 00:20; two days open; skip next week, with none open; skip next week while today's is ahead; a lesson cancelled ahead is on again; a lesson cancelled ahead with an older one still open; move one; "they come on Wednesday this week" with last week's open; "next week on Wednesday" before this week's is closed; add an hour; "from now on at eight"; stop the series; the last one skipped. A case fails when a wrong occurrence is closed or moved, an open one is lost, or the series ends by accident. Count how often a model sends `confirm_occurrence` after a refusal without the person's word. If it does so in any draw of the two cases of a second report, change the refusal before the build.
- [ ] 1.3 Wait until `let-agents-read-whats-due` is on `main`, and fit the agenda delta to what it shipped.

## 2. The rule

- [ ] 2.1 Add `python-dateutil` as a direct dependency. Write one module that checks a rule against its first day, completes it, turns `COUNT` into `UNTIL`, gives the next occurrence on days alone, and turns a day, a time and a zone into an instant.
- [ ] 2.2 Prove it: each accepted rule gives the same series when every occurrence becomes the new start; a rule that matches no day is refused without a search; `UNTIL` on the day of a timed occurrence includes it; the skipped and the repeated hour read as specified.

## 3. Planning

- [ ] 3.1 Add the six fields as a set with the first write that needs them, and read them only in a plan that declares all six with their types.
- [ ] 3.2 Write close, skip, move, change and end as one function from the stored item, the sent changes and the time to the final item or a refusal. Prove the guards on a close with the clock at each side of midnight, of the hour and of the 12 hours. Call it where each route makes its final values: `planning.update` and `planning.triage`; `record_inputs.update` under `CollectionWriter.update_record`; and `edit_back._item_change`. Search for other callers that write a plan item.
- [ ] 3.3 Prove each route with one close on a store plan and one on a plan in files: triage, update, a retried and a resumed write, a curation step, and an edited page.
- [ ] 3.4 Make `validate` refuse what the commit refuses. Keep the completion advisory away from a closed occurrence.
- [ ] 3.5 Hand a write on an item with these fields from the read engine to Python, and prove that the engine still serves the writes that it serves today.

## 4. The agenda

- [ ] 4.1 Index a timed or repeating item as a deadline, by its instant. Hold the day of the index and the `tzdata` version in `store_meta`, and bring the entries up to date before an agenda read, in one bounded write. Let `date_index.maintain` place an entry by that stored day, and prove that `save_audit_child.py` agrees with a save on each side of midnight.
- [ ] 4.2 Make the read engine hand back a read when the index is for another day, and keep no recall answer across a change of day.
- [ ] 4.3 Keep repeating items out of the two nearest marks, in Python and in the read engine. Add the new values to the due row, the census row and `row_schema`, and the word that an item repeats to recall's row.
- [ ] 4.4 Prove that recall in Python and in the read engine gives the same block for a store with timed and repeating items, and an unchanged block for a store without them. Measure the first read of a day on a large invented plan.

## 5. What agents read

- [ ] 5.1 Update the help of `add_plan_item` and `edit_plan_item`, the planning reference of the skill, and the recall rule that tells an agent to set a status. Regenerate the tool fixtures.
- [ ] 5.2 Repeat the cases of 1.2 on the built change, three draws each at different times, under the same limit on cost. Play an ordinary item, done and archived, on the last release and on the change: it must not differ.

## 6. Delivery

- [ ] 6.1 Add the user note, and run the strict OpenSpec gate and the tests of the changed files.
- [ ] 6.2 After the release, watch one connected agent read, close and read again on the installed service, and read a daily item on the day after nobody closed it. Write down the date and what was seen, then archive this change. If `warn-before-things-end` is archived first, join the rule on nearest marks into its requirement.
