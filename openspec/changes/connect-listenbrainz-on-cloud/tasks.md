## 1. Substrate

- [ ] 1.1 Add the table of connections, with one live row for each cell and provider. Erase the rows with the person.
- [ ] 1.2 Add the form in Home: check the token once, show the account name, connect. Test that no log, error, row or event holds the token.
- [ ] 1.3 Add the disconnect in Home, with what stays and what stops.
- [ ] 1.4 Sign the permit for `records.refresh_source` at the gateway, with an audience of its own and test vectors that both repositories share.
- [ ] 1.5 Add the address that answers whether a permit's connection is live, with a rate limit.
- [ ] 1.6 Name ListenBrainz on the privacy page.

## 2. The broker

- [ ] 2.1 Add the source role to the provider route: the row's two addresses only, and the permit checked for each fetch.
- [ ] 2.2 Ask whether the connection is live, and keep the answer as design D2 says. Test an ended, replaced and expired connection, a failure of Substrate, and each grant in place of another.
- [ ] 2.3 Add the queue of design D4. Test turns between cells, three in a row, the wait limit and the pace with an injected clock.

## 3. The cell

- [ ] 3.1 Add the `ownership` attribute, the Cloud cadences and their loader rules, and switch the row's `hosted` column on.
- [ ] 3.2 Refresh through the broker on Cloud, keep the permit with the schedule, and refuse with the address in Home. Prove that an export holds no permit.
- [ ] 3.3 Run a schedule again after the named wait, spread the first runs, and stop the schedule when the connection ended or the account is unknown.
- [ ] 3.4 Test a restore of the same cell with an old permit and with a pending import.

## 4. Text and live

- [ ] 4.1 Describe the connection in `docs/cloud-security-model.md` and in the runbook, and add a user note.
- [ ] 4.2 Two blind reviews, one of them for credentials. Then the ordinary release.
- [ ] 4.3 The operator settles MetaBrainz's support for companies.
- [ ] 4.4 With the operator's yes: the test cell on, connect a test account, two scheduled runs, disconnect, restore, then all cells on.
