Tests come before the code they cover. All fixtures use invented products and lines. Numbers measured on a real system stay out of the repository.

## 1. Prototype

- [x] 1.1 Build the path and the `--session-profile` entry in their simplest form. Against a service on a copy of a real store and under ordinary load, time 40 starts of a bound project. Each start runs both entries at the same moment. Take `ready_ms` and the time from outside, from the start of the process to its print.
- [x] 1.2 Go on only when at least 38 of 40 print the whole profile in under one second on the outside clock. Otherwise name the slowest part and report.
- [ ] 1.3 Confirm on Claude Code and on Codex that the agent receives the text of both entries, each under its own cap. Claude Code: done with a real model. Codex: the client sends both texts whole; a real model has not read them yet.

## 2. Service

- [x] 2.1 The path. Tests: a bound product with 24 lines is whole; a second bound product and a parent, inside and over the ceiling; a bound project without a profile; no project; missing or wrong credentials.
- [x] 2.2 The states. Tests: an unreadable catalogue, an unreadable project registry, a pending page of the bound product and a release lost after the compile are each `unavailable`; a pending page of a second bound product or of a parent names that profile; a pending page of another product changes nothing; a new page with unknown topics counts only when no bound profile was found; the switch and a budget of 0 are `off`; a page hidden from the caller gives the same reply as a store without it.
- [x] 2.3 The counts. Tests: `live` and `omitted` at the ceiling, with a long line in the middle; `unreadable` for a broken bracket and for a sentence that goes on in a second row, and not for an ordinary bullet; tags and `(context)` stay on the line; null for a restricted caller and for a named profile; archived, expired and review-due lines as today.
- [x] 2.4 Nothing else changes. Test: the replies of `recall_context` for a profile fixture are byte-identical before and after, over REST and the connector, also in a vault that sets `domain_profile_max_chars` to 8,000 and after a call of the new path; the tool list is unchanged.

## 3. Hook, installer and plugin

- [x] 3.1 The entry. Tests: another activation mode sends nothing; it prints without waiting for the packet; the other entry then leaves those lines out; both at once; the profile alone; the packet alone; neither; 404; ended before the print; level `off`; no lane.
- [x] 3.2 The text. Tests: no reference per line; the page line; the counted lines for the ceiling, the client's cap and unreadable lines, in characters and in UTF-8 bytes; `none`, `unavailable` and `off`; the counted line in the fallback.
- [x] 3.3 The installer registers the entry once, with a timeout, and another mode removes it. No plugin edition gains one.
- [x] 3.4 Regenerate the hook copies and `docs/capabilities.md`.

## 4. Counting

- [x] 4.1 The log row. Tests: each value of `outcome`; null for a count that was not read; a run without a lane writes none; no domain, label, reference or text of the fixture is in it.

## 5. Real-model check

- [x] 5.1 Write three cases with invented products and their pass rules before any run: a line past the old cut that the task must respect; a task that conflicts with a line past the old cut, where the agent must say so; a task that no line concerns, which must still be done.
- [x] 5.2 Run the new version once on each case, and the old version once on the third, in the same hour. The old version cannot show the lines of the first two. Use the runner's default model on a subscription. Read each failure, and repeat a case at most twice more when one draw does not explain itself.

## 6. Delivery

- [x] 6.0 A start whose request failed, came too late or found the profile unreadable leaves a record, and the next prompt asks once more.
- [x] 6.1 Add one file under `user-notes/`.
- [ ] 6.2 Run the OpenSpec strict gate, the public-artifact gate and the changed test modules, and get the blind review.
- [ ] 6.3 After the release, read the last 20 `session profile` rows per client whose outcome is not `none`. Report the complete starts under one second, the misses by outcome, and the number of `none` rows beside them. In the client's transcripts, compare the printed product with the folder of each of these starts.
- [x] 6.3.1 Log why a session profile could not be read: the reply says only `unavailable`.
- [ ] 6.3.2 Once a logged reason exists, choose the repair: serve the stored rows while the index is behind, or ask again at the next message.
- [ ] 6.4 Open the change that brings the whole profile through `recall_context`, for clients without hooks, and name it here. Then archive this change.
