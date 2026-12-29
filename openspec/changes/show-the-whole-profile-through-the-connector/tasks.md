## 1. Build, on top of the change that serves recall from the read engine

- [x] 1.1 The setting `connector_profiles_max_chars`, with its bounds, its shipped default and its text (decision 1).
- [x] 1.2 A connector recall of the default size or more uses it for both budgets, in Python and in the read engine's settings for each request, never in the kept ones (decisions 1 and 3).
- [x] 1.3 The fit leaves the profiles of such a recall whole and outside the size. They stand last in the text that the server sends, after every notice, each with its number of lines before the lines. At most three names of profiles that are left out and a count follow them (decision 4).
- [x] 1.4 A compact reply of any size keeps the count of the missing lines of a profile that it shows (decision 5).
- [x] 1.5 Skills by name, and the note about a late list by what the caller may see (decision 8).
- [x] 1.6 The description of `max_chars`, within the size budget of the tools.
- [x] 1.7 A recall reply through the connector begins with `user_summary`, `limits` and `next_action` (decision 10).
- [x] 1.8 The text of a recall reply is written in lines (decision 10).
- [x] 1.9 The authored line (decision 6).
- [x] 1.10 The release check of every counted line and skill (decision 7).
- [x] 1.11 In Python, the short form for a product without room whole (decision 2).
- [ ] 1.12 The read engine's half: the forms of a profile, the bound on the names and the authored line. It is written and was never compiled. Build it, test it and compare it with Python.
- [x] 1.13 Whole profiles in full detail too (decision 3).
- [x] 1.14 A caller with limited access keeps the recall that it had: whole profiles, the authored line, the bound on the names and the names of skills are for callers with unrestricted access (decision 7).

## 2. Proof and delivery

- [ ] 2.1 The free tests of decision 11. The ones that Python answers pass. The comparison cases for both engines are written and never ran: they wait for 1.12.
- [ ] 2.2 The length of the block on long profiles, with the authored lines, against the shipped default and the published limits of the chat apps. One app publishes none.
- [x] 2.3 The time of an owner's recall that Python answers, compared with the state before this change. For a caller with limited access, a free test shows that no further profile page is read. Its time was not measured.
- [x] 2.4 One user note. Tick task 6.4 of `print-the-whole-profile-at-session-start`.
- [x] 2.5 Strict gate, public-artifact gate.
- [ ] 2.6 Blind review with a pass for isolation, which starts at decision 7.
- [ ] 2.7 After the release, read back one first recall through the connector, whole, in a client without hooks.
- [ ] 2.8 Before the merge, on a copy of a real memory, paired chats with a real assistant at the final commit, once with this change and once without it, three draws for each case, judged blind. The cases: the goal that decides stands in the middle of the reply; a profile is cut, so that the assistant must read its page to find the goal; one ordinary recall is about another subject, whose answer must not get worse. The default ships switched on for every owner, so one draw, which can pass by chance, and a judge that knows the version are not enough.
- [ ] 2.9 The comparison of 2.3 where the read engine answers, on a copy of a real memory. This change does not merge before 1.12, 2.1, 2.8 and 2.9 are done, because the read engine answers the callers that it serves.

## 3. Later work

- [ ] 3.1 Later work, optional for closing this change: a change of its own designs and times the choice of profiles by keywords over admitted text alone for a caller with limited access. It designs that rule together with a keyword floor that follows the number of profile pages, and with a store of the admitted text of a page, so that such a caller neither loses its profiles nor waits for every page on each recall. That change is not open yet.
