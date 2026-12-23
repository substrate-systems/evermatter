# Tasks

Merge after 1 January, in the programme's one pull request. Every task proves itself with a test in temporary state, except the real-model runs of group 3.

## 1. Save tool category list

- [ ] 1.1 Take over `_CATEGORY_HELP` and the `category` descriptions of `AddObservation` and `EditNote` from commit `6168c179b7`, and nothing else from it. Check: the description lists every shipped core category from the registry and says when to list two, and the scaffold no-leak test passes.
- [ ] 1.2 Add the `contrast` attribute to the shipped `categories.yaml` pack, filled for `goal` and the pairs that task 3.1 shows agents confuse, and serve it in the `category` description (D8). Check: changing a pack line changes the description with no code change. A vault overlay entry's `contrast` is not read. Semgrep C6 passes.
- [ ] 1.3 Regenerate the tool surface contract and the plugin and skill packages once.

## 2. Near categories

- [ ] 2.1 Red first: a vault with 12 `aim` statements, 3 `shop_goal` statements and no `goal` statement. An exact `goal` search replies with `near_categories` `shop_goal` (3, "spelled like goal") then `aim` (12, "often used"), and the first line names both. An exact search with three or more matches is byte for byte unchanged.
- [ ] 2.2 Give `usage.categories()` a mode that keeps unregistered keys, and cache its result per process on the store revision, or outside the store on the graph rows' own generation. Check: the registered-only callers are unchanged, and a second short search with no write reads the graph rows once.
- [ ] 2.3 Build the candidate pool and the scoped count of D2 through the complete-list reader with the request's filters, scope and caller. Check: a search scoped to one project counts only that project's units and drops zero counts. The pool never exceeds 64.
- [ ] 2.4 Implement close spelling and the order of D2. Check: `goal` and `shop_goal` share a part, a one-letter change of a five-letter key is close and a two-letter change is not, and the same request on a warm and a cold process gives the same bytes.
- [ ] 2.5 Bound the step by the request's time budget. Check: with the budget exhausted, the reply has no `near_categories` and the diagnostics say they were skipped for time.
- [ ] 2.6 Serve near categories only where the complete list runs. Check: a restricted caller's short search, a page search and a relation check carry no `near_categories`.

- [ ] 2.7 Add `list_categories` (D7), run as a unit search with the implicit "has a category" unit filter. Check: a request with only a project scope runs through the complete list. A `more` value with `list_categories` is refused. A project-scoped list counts only that project's units, sorted by count then key. A list over 200 says how many were left out. Query text is refused naming it. A restricted caller gets no counts and the clause. The same request with no write between gives the same bytes.

## 3. Real-model proof

- [ ] 3.1 Failure-first: run the two-category capture cases and their single-category controls on the base commit, and record the result.
- [ ] 3.2 Rerun them with the text of tasks 1.1 and 1.2. Pass: the case that needs two gets two keys, primary first, and the controls get one.
- [ ] 3.3 Failure-first: run the search-again probe of D6 on the base commit, then with near categories. Pass: the agent searches again with a named category and reports its lines. Also run the probe where the agent may call `list_categories` first, and record whether it does.

## 4. Parity and delivery

- [ ] 4.1 Before merge, confirm with the Rust owner that the Rust search hands back every request with `options.categories`. This is unverified here. Without it, group 2 waits.
- [ ] 4.2 Add Python-side parity fixtures for a short exact reply with near categories, a scoped one, a `list_categories` reply, and the save tool text.
- [ ] 4.3 Add one file under `user-notes/`.
- [ ] 4.4 Run the scoped tests, the OpenSpec strict gate and the public-artifact privacy gate. Record a C4 verdict in the review.
