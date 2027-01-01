## 1. Substrate

- [ ] 1.1 Add the table of connections, with one live row for each tenant and provider. Erase the rows with the person.
- [ ] 1.2 Add the form in Home. One request checks the token and makes the row, after the question about a new name when the last connection, live or ended, names another account. Test that no log, error, row or event holds the token, and that a posted account name changes nothing.
- [ ] 1.3 Store the identifier and a schedule that is due now after a connection, with the button to start again, the reach of the first refresh and the way to import older plays.
- [ ] 1.4 Add the disconnect, with what stays and what stops, and the notice before the year ends.
- [ ] 1.5 Pass the identifier from the gateway for `records.refresh_source` only, with values of their own for no connection and for a failed lookup.
- [ ] 1.6 Add the address that answers for an identifier, with its limit for unknown ones.
- [ ] 1.7 Name ListenBrainz on the privacy page, before any customer's cell is on.

## 2. The broker

- [x] 2.1 Add the source role to the provider route: the row's two addresses only, the account and the cell from Substrate's answer.
- [x] 2.2 Test an ended, replaced, expired and unknown connection, a failure of Substrate, an account or a cell in the request, and a refused cell.
- [x] 2.3 Add the queue of design D5. Test the turns, the time left and the pace with an injected clock.

## 3. The cell

- [x] 3.1 Add the `ownership` attribute with its one value `home_connection`, the Cloud cadences and their loader rules, and switch the row's `hosted` column on.
- [x] 3.2 On Cloud, a call with `schedule` saves it as due now and returns before any fetch. Refresh through the broker, keep the identifier with the schedule, and refuse with the address in Home. Prove that an export holds no identifier.
- [x] 3.3 Take the new name when the broker's answer carries the recorded one as confirmed. Make a collection that Home asked for without the mark of an automatic one.
- [x] 3.4 Run a schedule again after a wait or a cut that the broker named, and after a minute when the run's own time or page limit ended it after it saved pages. Stop it when the connection ended or the account is unknown, and start it again with a new connection. Test that a personal server keeps its waits.
- [x] 3.5 Refuse Home's call when the collection with the template's title cannot take the plays, so that Home never shows a connection that fetches nothing.
- [x] 3.6 Test a restore of the same cell with an old identifier and with a pending import.

## 4. Text and live

- [x] 4.1 Describe the connection in `docs/cloud-security-model.md` and in the runbook.
- [ ] 4.2 Two blind reviews, one of them for credentials. Then the ordinary release.
- [ ] 4.3 With the operator's yes: the test cell on, connect a test account, two scheduled runs, disconnect, restore, then all cells on.
- [ ] 4.4 Add the user note with the release in which a customer can connect.
