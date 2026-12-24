## 1. Build, on top of the change that serves recall from the read engine

- [ ] 1.1 The setting `connector_profiles_max_chars`, with its bounds, its shipped default and its text (decision 1).
- [ ] 1.2 A default connector recall uses it as both budgets, in Python and in the settings for the read engine (decisions 1 and 2).
- [ ] 1.3 The fit leaves the profiles of a default recall whole and outside the size, and they stand before the long lists (decision 3).
- [ ] 1.4 The short form keeps the count of missing lines (decision 4).
- [ ] 1.5 Skills by name (decision 5).
- [ ] 1.6 The description of `max_chars`, within the size budget of the tools.

## 2. Proof and delivery

- [ ] 2.1 The free tests of decision 7, first, with comparison cases for both engines.
- [ ] 2.2 Three runs with a real assistant, and the time comparison.
- [ ] 2.3 One user note. Tick task 6.4 of `print-the-whole-profile-at-session-start`.
- [ ] 2.4 Strict gate, public-artifact gate, blind review with a pass for isolation.
- [ ] 2.5 After the release, read back one first recall in a chat app, whole and not cut by the app.
