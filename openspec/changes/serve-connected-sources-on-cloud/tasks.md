## 1. Soundiiz: the broker

- [ ] 1.1 Add the provider route to the artifact broker: the grant for a list, one request for each grant, the switch, the body limit, the pace and the limits for one cell, all before any request. Leave the attachment path unchanged.
- [ ] 1.2 Rebuild the request from the broker's own row with the validators of `deliver_list`, and send it with `provider_request`.
- [ ] 1.3 Test each refusal against a local origin: a URL or an unknown field, a used, expired, foreign or early grant, a grant for a file or a link, a changed list, a cell that is off, each limit, an answer that is too large, a redirect, and a private address. Test that no log line or metric holds content.

## 2. Soundiiz: the cell

- [ ] 2.1 Send a list through the broker when the deployment column is `hosted`, with the grant of the current request. A personal server keeps its direct request.
- [ ] 2.2 Declare the pace and limits in the Soundiiz row and switch its `hosted` column on. Refuse a row that is on for Cloud without them.
- [ ] 2.3 Test that each outcome on Cloud has the same reply as on a personal server, and that a cell without the switch refuses as before.

## 3. Soundiiz: platform and text

- [ ] 3.1 Add the provider switch to the chart: a list of cells, or a separate value for all cells, with a closed schema and off by default. The schema refuses an unknown provider and a malformed cell name, and an empty list means no cell. Test the rendered broker, and that no cell object changes.
- [ ] 3.2 Describe the way out, its limits and what a compromised cell could do in `docs/cloud-security-model.md`, and the switch and its undo in the runbook. Add a user note.
- [ ] 3.3 Substrate: sign the grant for a list at the gateway, with test vectors that both repositories share.
- [ ] 3.4 Name Soundiiz on the privacy page in the Substrate repository.

## 4. Soundiiz: live

- [ ] 4.1 Two blind reviews, one of them for security. Then the ordinary release.
- [ ] 4.2 With the operator's yes: the test cell on, one delivery with an invented list, then all cells on. Record the undo of each step.

## 5. ListenBrainz: proof of the account

- [ ] 5.0 Settle the open points of design D5, with a critic of its own, before any code.
- [ ] 5.1 Substrate: a Home form that checks the token with the provider, discards it and signs the grant. Test that no log, error or stored row holds the token.
- [ ] 5.2 Keep the grant with the connection's run state. Add disconnect. Prove that an export holds no grant.
- [ ] 5.3 Add the `ownership` attribute and its loader rule.

## 6. ListenBrainz: fetches

- [ ] 6.1 Add the source role to the broker route: the row's two addresses only, the grant checked for each fetch, one clock for each provider, a person's request first.
- [ ] 6.2 Refresh through the broker on Cloud, and refuse with the Home address when no grant exists.
- [ ] 6.3 Run the schedule on Cloud with the cadence that the row declares.

## 7. ListenBrainz: live

- [ ] 7.1 Two blind reviews, one of them for security and credentials. Then the ordinary release.
- [ ] 7.2 With the operator's yes: the test cell on, connect an invented account, two scheduled runs, disconnect, then all cells on.
