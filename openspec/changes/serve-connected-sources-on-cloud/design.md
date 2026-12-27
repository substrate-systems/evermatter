## Context

A cell pod has a default-deny network policy. It reaches only named services of the platform, and the artifact broker is one of them. The broker fetches client attachments and approved links for a cell. It has public egress on TCP 443 outside the private ranges, verifies grants that the gateway signs, refuses replays and keeps no access log. `provider_request.send` already checks public addresses, pins the address for TLS, follows no redirect and caps the answer.

Soundiiz's import endpoint is public: no key, 1 to 200 tracks, 10 requests a minute for each address. ListenBrainz asks each client for at most one request a second. Its `validate-token` answers the user name of a token. Listens are public, but the same token can also submit and delete listens.

## Decisions

### D1: The artifact broker makes the call

The cell sends `POST /internal/providers/v1` with a provider key and that role's fields. The broker finds the row in its own shipped pack and builds the host, the method and the path. It validates the fields again with the validators that `deliver_list` uses, and rebuilds the body from them. It branches on the row's `role`, never on its key.

A separate service would isolate this traffic better. It would also need a new peer in every cell's network policy, a new cell setting and a restart of every cell. A network policy names addresses and not hosts, so it could not hold the service to these hosts either. The host limit is therefore broker code in both designs, and the security page says so.

### D2: The gateway's origin proof names the cell

For a call that a person makes, the cell forwards the origin proof that the gateway signed for that request. It names the cell, lives one minute, and the broker holds its public key. The broker accepts one provider request for each proof.

The proof names the cell, the account's grant and the client, but neither the tool nor the list. A compromised cell can replace the content of a list, or send one list for a request that asked for something else, inside its limits. A grant that binds the content would tie the gateway to the shape of a tool's arguments. The gain is small, because the cell composes the list in any case.

So this route could carry text of a vault out as invented track names. That stays an accepted limit, made small by three rules: the broker caps the length and the number of the values in each field and refuses an unknown field, D3 limits how often a cell may send, and the broker returns only the fields that it knows, with a link only on the provider's own host.

### D3: Limits

- One body of at most 256 KiB. A list of 200 tracks in a non-Latin script exceeds the broker's present 64 KiB. Only this route gets the larger limit.
- A pace for each provider across all cells, and a limit for each cell, as attributes of the row. Soundiiz: 8 requests a minute in all, 2 a minute and 20 a day for one cell. ListenBrainz: the row's own interval.
- At a limit the broker sends nothing and names the seconds to wait. The caller answers `retry_later`.
- The counters live in the broker's memory. It has one replica. A restart clears them, and the provider's own limit still holds.
- A restart can also cut a delivery in the middle. The cell never sends a list again by itself, because the first one may have arrived. The reply says so, and the person decides.

### D4: The switch is on the broker

The pack's `hosted` column says that the product supports the provider on Cloud. The broker's own setting says for which cells it is on: a list of cells, or a separate value for all. An empty list means no cell. The chart's schema refuses an unknown provider and a malformed cell name. A cell that is not in the list gets `CONNECTED_SOURCE_OFF`, as today. The link acquisition setting stays untouched: a change there restarts each cell and also governs links that people save.

### D5: Prove the account once and keep no token

The token goes into a form in Home and never into a tool argument, because a chat provider keeps its transcript. Substrate calls `validate-token`, drops the token and signs a grant with the cell, the provider, the account name and an expiry of one year. Home hands the grant to the cell, which keeps it with the connection's run state. The broker checks it for each fetch: the signature, the cell, the provider, the expiry, and that the requested account is the granted one.

A stored token would be a write credential, kept to read public data. A cell's state is part of its backups, which stay under a retention lock, so removing the token would not be true for weeks. A stored token could notice a renamed account and may get a higher request limit. The ListenBrainz part names, before its security review, the key that signs the grant and the way to end a grant before its year is over. Reopen this decision if the shared address is throttled in practice.

### D6: The schedule on Cloud

A scheduled run has no live request, so it has no origin proof. The grant alone authorizes its fetches. The broker paces all cells on one clock for each provider and serves a person's own request before a scheduled one. On Cloud the default cadence is six hours and the shortest is one hour, as attributes of the row. A cell whose collections are still files refuses, as it does today.

### D7: Order

Soundiiz ships alone and touches nothing that saves pages or records. ListenBrainz follows, because a refresh saves rows and files, and that code is under a freeze while saves move to Rust.

## Risks / Trade-offs

- **The broker carries more.** The process that fetches attachments also carries lists. The route shares no state with the attachment path except the process and its slots, and it takes its own slots.
- **One address for all cells.** The provider sees Cloud as one client. The pace in D3 stays below the provider's limit, and a person gets a time to wait.
- **A provider's terms.** Soundiiz's page names no rule for hosted services, and its terms were not read. The switch turns the provider off within one broker restart.
- **A list leaves Cloud.** The person asks for that delivery. The privacy page names the provider.

## Migration Plan

1. The broker image with the route, all providers off. The release publishes its digest, and it goes in with the same platform upgrade as the cell image.
2. The cell image with the ordinary release. A cell without the switch answers as today.
3. The test cell on. One delivery with an invented list, opened by no one.
4. All cells on.

Steps 3 and 4 restart the broker, which has one replica, so attachments and link fetches fail for some seconds. They run outside backups and outside store moves.

Undo for steps 3 and 4: take the cell out of the list, or set all cells to off.
