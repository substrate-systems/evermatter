# Tasks

## 1. Before the code

- [ ] 1.1 Wait until `let-agents-read-whats-due` is on `main`, and fit the agenda delta to what it shipped.

## 2. The rule

- [ ] 2.1 Add `python-dateutil` as a direct dependency. Write one module that checks a rule against its start day, gives the next occurrence, and turns a day, a time and a zone into an instant.
- [ ] 2.2 Prove it: each accepted rule gives the same series when every occurrence becomes the new start; a rule that matches no day is refused without a search; the skipped and the repeated hour read as specified.

## 3. Planning

- [ ] 3.1 Add the five fields as a set with the first write that needs them, and read them only in a plan that declares all five.
- [ ] 3.2 Close, skip, move, change and end a series in `planning.update` and `planning.triage`, so every route that writes a plan item follows one rule. Keep the completion advisory away from a closed occurrence.
- [ ] 3.3 Make the replies open with the closed and the next occurrence. Make `validate` refuse what the commit refuses.
- [ ] 3.4 Hand a write on an item with these fields from the read engine to Python, and prove that the engine still serves the writes that it serves today.

## 4. The agenda

- [ ] 4.1 Index a timed item by its instant, and warm the plans that hold times when the `tzdata` version changes.
- [ ] 4.2 Add `repeat`, `occurrence`, `time_zone` and `next` to the due row and the census row, and to `row_schema`.
- [ ] 4.3 Prove that recall in Python and in the read engine gives the same block for a store with timed and repeating items, and an unchanged block for a store without them.

## 5. What agents read

- [ ] 5.1 Update the help of `add_plan_item` and `edit_plan_item`, the planning reference of the skill, and the recall rule that tells an agent to set a status. Regenerate the tool fixtures.
- [ ] 5.2 Run on real models, in new conversations, with three unrelated invented subjects: set a weekly item at an hour; read what is due and close it; skip one; move one; say "done" when two days are open; end the series. Compare with the last release for an ordinary item, which must not change.

## 6. Delivery

- [ ] 6.1 Add the user note, and run the strict OpenSpec gate and the tests of the changed files.
- [ ] 6.2 After the release, watch one connected agent read, close and read again on the installed service. Write down the date and what was seen, then archive this change.
