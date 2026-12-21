# Design

## Context

ListenBrainz serves a user's listens at `GET https://api.listenbrainz.org/1/user/<name>/listens` with no token. With `min_ts`, the server selects `listened_at > min_ts ORDER BY listened_at ASC LIMIT count`, then returns the page newest first. Both bounds are exclusive, and the selection has no tiebreaker. `count` is at most 1,000. The API asks for one call per second and a contact `User-Agent`. A 429 carries `X-RateLimit-*` headers and no `Retry-After`.

Soundiiz accepts `POST https://soundiiz.com/go/import-playlist` with JSON `{title, tracklist, destination?, description?}`, with 1 to 200 tracklist items of `{title, artists?, album?, isrc?}`. It needs no key. It answers 200 with `{status, nbTracks, shareUrl, expiresAt}`, where `expiresAt` is unix seconds and the link lasts 24 hours. It allows 10 requests a minute per IP, and a 429 carries `Retry-After`.

A write command's leaf runs on the store writer's thread. A Cloud cell has no outbound network.

## Decisions

### D1: The outer call holds no writer boundary

`refresh_source` fetches over the network, so its leaf cannot run on the store writer's thread. `commands.invocation_dispatches_write` classifies it the way it classifies a redeem: the outer call is a read for the lease, and every write it makes is its own keyed `invoke_command` under the caller's principal:

- the Evidence preserve;
- the manifest create or revise;
- the import start.

Each step's idempotency key derives from the provider, the account and the SHA-256 of the kept document. Every argument of a step comes from that content, so a resend of the same fetch replays its steps. The create key adds the capture setting, which decides the create. The connect key adds the manifest hash, which its guards carry. A refresh reads the current state of the import it finds, because a resend replays the start's first reply. A failed import starts again under a key named after the failed job, up to ten times per fetch. The refresh resumes no paused job and restarts no cancelled one: their rest is saved by a refresh whose fetch differs, after a newer item arrives, and the reply says so.

`deliver_list` writes nothing to the vault, so `commands.invocation_writes_outside_writer` lists it.

### D2: The cursor comes from the data

The refresh reads the newest cursor value through the query engine, one row sorted newest first on the cursor field's descending index (D9), and subtracts the overlap. It keeps no window between calls. Pages arrive newest first, so the refresh keeps the fetched items oldest first (D3). An import commits a prefix of its file, so after a stopped import no fetched item older than the stored maximum is missing. The next call therefore covers the gap. The forward order from `min_ts` makes the fetched range contiguous. A backward walk with `max_ts` would raise the maximum before the older pages arrive.

The next bound after a page is that page's newest value minus one unit, so a run of items sharing one second is fetched again across a page boundary. The natural key collapses the repeats. A full page whose items all share one value cannot advance, so the refresh stops with `CONNECTED_SOURCE_PAGE_STUCK` and names the value.

### D3: One Evidence file and one import per refresh

The fetched items are kept once each, oldest first, as `{"items":[...]}`, each item as the provider sent it, re-serialised. The importer reads that document with `rows: items[]`. The file's name comes from the account, the newest item's time and the document's digest. One file and one import job per refresh keep the importer's status as the one record of progress. A JSON document avoids the ZIP members flow, which needs a held upload. Before preserving, the refresh asks the store which of the fetched natural keys exist. When all exist, the refresh answers `up_to_date` and writes nothing, so a quiet day adds no file.

### D4: The connection lives on the saved import

`imports.<provider>` gains an optional `connection: {provider, account}`. The importer already validates saved imports at every create and revise, so the connection is checked in the same place. A collection is found by scanning the store's collections for a saved import with that connection. A new top-level manifest block would need its own parser and governance path for one string.

### D4a: Reads take the store's last commit, and stored items are found by item key

A refresh dispatches its writes, so the dispatcher binds it to no store snapshot. Each read runs on one snapshot of the store's last commit (`runtime.read_served`), outside the call's own ownership scope, so a read after a create sees the new collection. The stored-item check derives each fetched item's item key from the natural key and looks them up among the stored rows of the fetched time window (D9). An item whose key fields are not valid scalars has no item key; it goes to the importer, which skips and counts it (D9).

A refresh does not look up jobs that an earlier refresh started. It waits a bounded time for its own import and otherwise answers `importing`. A refresh sent again with the same items replays the same start and reads that job. A refresh with new items keeps a new file and starts a new job beside the old one, and the natural key absorbs the overlap.

A refresh takes no `collection` argument. The dispatcher proves ownership of a named collection before the call, and the call's own create would change what it proved. A collection under another title is connected by retitling it to the template's title.

### D5: Adoption and creation reuse the existing paths

The row's template holds the manifest's `item_schema`, with field names that suit any listening history: `listened_at`, `recording_msid`, `artist`, `track`, `release`, `recording_mbid`, `release_mbid`, `artist_mbids` and `submission_client`. Creation sends `record_memory` create with `automatic: true`. The capture setting then decides as it decides any automatic create. A refusal returns the drafted create call. Adoption reads the collection's manifest, checks that each mapped target is declared, and sends `revise` with the saved import added. A collection that lacks a mapped field refuses with the fields it lacks and the revise that adds them.

### D6: Unix time is a basis option

`{instant: <path>, unix: seconds|milliseconds}` reads a number as an instant since the epoch at offset `+00:00`. It takes no zone, offset, floating flag or increment, because a unix time is already an instant. Any API source with epoch timestamps can use it.

### D7: Requests use the shared guards, with redirects off

`client_artifacts` validates the URL, resolves only global addresses and pins the connection. Its GET path forwards only a fixed set of headers and writes the body to a file. A small helper, `provider_request.py`, sends one GET or JSON POST through the same validation and pinned connection:

- `max_redirects=0`;
- the Evermatter `User-Agent`;
- a byte cap;
- an in-memory body;
- the status, the `Retry-After` header and the `X-RateLimit-Reset-In` header.

The helper refuses any host but the row's own.

### D9: Every bound holds on every path

Two blind review passes found places where a bound held on the expected path but not on another. Each rule below names the invariant and every path it covers.

- **One deadline per call.** A refresh computes one absolute deadline from its time budget. Before each request it checks that the pause and the request still fit, and it passes the deadline to `provider_request`. `provider_request` bounds name resolution, the connect, the response headers and the body read by the time left, and cancels the connection when the deadline passes. A call whose budget is spent sends no request. A call that fetched nothing before its deadline answers `retry_later` and saves nothing.
- **Provider data never raises.** A cursor value counts only when it is a finite number that names an instant in the calendar. A key field counts only when it is a scalar. A page that does not parse, or nests deeper than the parser allows, is unreadable. An item that carries a lone surrogate is kept escaped. Any other item reaches the importer, whose skip policy counts it. No comparison, conversion, hash or lookup runs on an unchecked value.
- **A saved import is never replaced.** A collection that already holds a saved import of the row's name is not revised. If that import's connection names the same account, the refresh uses it. If it names another account, the refresh refuses with `CONNECTED_SOURCE_ACCOUNT_CHANGED`. If it has no connection, the import is the person's own, and the refresh refuses with `CONNECTED_SOURCE_IMPORT_TAKEN`, naming the rename that frees the name.
- **A revise uses the guards of the text it drafted from.** Each manifest revise of a refresh reads the manifest once and takes its text and its manifest hash from that read. The revise carries that hash, so the store refuses it when another change landed in between. The refresh then answers `CONNECTED_SOURCE_COLLECTION_CHANGED` and says to refresh again; it hands back no call built from the stale text.
- **Reads are charged by the answer, not the collection.** The query engine serves a sort only from an index in the same order, and charges a read that no index serves by every row of the collection. A connected collection therefore declares an index with one key, the cursor field descending; a composite index that starts with that field does not serve the read, so it does not count. An adoption declares it in the revise that saves the import. A create cannot declare an index, so a revise right after the create declares it. A refresh that finds a connected collection without one adds it the same way. The newest stored value is one row read on that index. The stored-item check reads the stored rows in the fetched items' time window on that index, a page at a time, so it is charged by the rows in the window.
- **A read with no ready index says so.** A collection that is not connected yet has no cursor index, so its first refresh reads the maximum with one aggregate read. The store serves that read only while the collection is small; a larger one refuses it by the row budget or by the interactive deadline. On any of those refusals, the refresh fetches to prove the account, adopts the collection with the index, saves nothing, and answers `retry_later`. A connected collection whose index is still being built gets the same refusals and also answers `retry_later`, before any fetch. When no ready index serves the stored-item check, every fetched item counts as new and the import's natural key absorbs the repeats. The row count comes from the store's own accounting, bounded by the items-mode row limit.
- **A busy store stops a refresh honestly.** Each nested write runs outside the write intake, because the next step needs its reply. A busy boundary or store refuses within the mutation timeout instead of queuing. The refresh then answers `retry_later`, says whether an earlier step saved anything, and a resend repeats the steps by their keys. Every wait after the fetch ends before the request budget does.
- **A listen stamped far ahead never moves the cursor.** A cursor value more than a day past now bounds no fetch, and the newest stored read skips such rows on the same index. A device clock set years ahead therefore cannot hide later listens.
- **Every step is derived from vault state.** A refresh's steps never rest on an idempotency receipt alone, because a receipt belongs to one client and lapses. Create and revise read the manifest they change. The preserve step looks for the file that its content names, with the same bytes, and uses it. A resend from another client, or a day later, therefore finishes what an earlier attempt started.
- **Only the owner sends.** Both operations refuse every caller but the vault's owner with unrestricted access (`CONNECTED_SOURCE_OWNER_ONLY`), before any request or write. A personal server serves its owner; this check makes that true in code.
- **The account names one path segment.** The account is percent-encoded with no safe characters. The dot segments `.` and `..`, control characters and lone surrogates are refused, so no server's path normalisation moves the request.
- **The tool's annotations follow its operations.** An operation entry declares `open_world` when it calls a service outside the vault. A door's `openWorldHint` is true when one of its served operations declares it.
- **A delivery reports `delivered` only for a link that works.** The link must be an `https` URL on the destination's own host or a subdomain of it, with no user information, no space or control character, and at most 2,048 characters. Its expiry must be a number in the future. Any other answer reports `failed`. A failure after the request went out says that the destination may hold the list. Track values are text or lists of text, bounded like every request field. A provider's wait is capped at one hour.
- **A mapping's unix unit is text.** A `unix` value that is not text is refused at its key with `IMPORT_MAPPING_INVALID`.

Under a vault whose release is not uniform (a policy rule, grant, tombstone or authorisation session), every store query walks the admitted rows. That is the store's behaviour for every query, not this change's, and it stays old debt.

### D8: Ownership proof is required before Cloud

A personal server serves one owner, so an account that its owner names needs no proof; the server does not check that the account is theirs. On Cloud, any caller could name a stranger's account. The pack loader therefore refuses a source row with `credential: none` that is `on` in the `hosted` or `business` column. The later Cloud change adds the proof, which verifies a token once and keeps nothing. It also adds the egress route: a gateway grant, a per-URL acquire grant or a cell Job.

## Risks

- **Overlap rewrites.** A refresh rewrites the mapped fields of rows inside the overlap. A person's edit to a mapped field of a listen from the last 48 hours is replaced. The published contract says so.
- **Deletions.** A listen deleted at the provider stays in the vault.
- **Growth.** Each refresh with new listens keeps one Evidence file holding the whole overlap, so growth is the overlap times the refresh frequency. An agent that refreshes hourly keeps the same 48 hours about 24 times a day.
- **Late items.** The cursor is the listen's own time. A listen that reaches the provider more than 48 hours after it was played, such as a back-fill of older history, is never fetched. A first refresh fetches only the newest page.
- **Cost per call.** Each call reads every store collection's manifest to find the connection, and may hold up to ten pages in memory at the row's byte cap.
- **Shared rate limits.** On a personal server, Soundiiz's per-IP limit and ListenBrainz's per-client limit belong to one person.
