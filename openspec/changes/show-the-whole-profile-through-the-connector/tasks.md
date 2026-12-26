## 1. Build, on top of the change that serves recall from the read engine

- [x] 1.1 The setting `connector_profiles_max_chars`, with its bounds, its shipped default and its text (decision 1).
- [x] 1.2 A connector recall of the default size or more uses it for both budgets, in Python and in the read engine's settings for each request, never in the kept ones (decisions 1 and 2).
- [x] 1.3 The fit leaves the profiles of such a recall whole and outside the size. They stand last in the text that the server sends, after every notice, each with its number of lines before the lines. At most three names of profiles that are left out and a count follow them (decision 3).
- [x] 1.4 From the default size up, the short form keeps the count of missing lines (decision 4).
- [x] 1.5 Skills by name, and the note about a late list by what the caller may see (decision 5).
- [x] 1.6 The description of `max_chars`, within the size budget of the tools.
- [x] 1.7 A connector reply begins with `user_summary`, `limits` and `next_action` (decision 7).
- [x] 1.8 The text of a recall reply is written in lines (decision 7).

## 2. Proof and delivery

- [x] 2.1 The free tests of decision 8, first, with comparison cases for both engines.
- [x] 2.2 The length of the block on real profiles sets the shipped default, against the published limits of the chat apps. One app publishes none (decision 8).
- [x] 2.3 Three runs with a real assistant, and the time comparison.
- [x] 2.4 One user note. Tick task 6.4 of `print-the-whole-profile-at-session-start`.
- [ ] 2.5 Strict gate, public-artifact gate, blind review with a pass for isolation.
- [ ] 2.6 After the release, read back one first recall through the connector, whole, in a client without hooks.
