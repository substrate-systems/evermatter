## Context

`serve-connected-sources-on-cloud` lets a cell reach a provider through the artifact broker and only there. A list for Soundiiz needs one grant for one call. A listening history also needs fetches at times when nobody calls.

ListenBrainz shows every account's listens in public. The token of an account can also submit and delete listens. `validate-token` answers the account name of a token. A person can reset the token at any time. The API asks each client application for at most one call a second.

So the proof protects no secret of the provider. It keeps the service from collecting the listening history of other people, and a vault from filling with a stranger's plays.

## Decisions

### D1: Home holds the connection and never the token

Substrate keeps one row for each connection: a secret random identifier, the person's tenant, the provider, the account name, when it was made, when it runs out and when it ended. The person enters the token in Home. One request does everything: Substrate sends the token to `validate-token` over TLS, takes the account name from the answer, makes the row and drops the token. When Home must ask about a new account name (D3), this request makes nothing and returns the question. The answer sends the token again from the open form, and Substrate checks it again. The browser never sends an account name. The token enters no log, error, row or analytics event. It is never a tool argument, because a chat provider keeps its transcript.

One tenant has at most one live connection for each provider. A new check of the same account renews the row for another year. It keeps the identifier while more than ten minutes are left, so a schedule goes on without a gap. In every other case it ends the old row and makes a new identifier. A connection runs out after one year. Home and the refresh replies say so from 30 days before. The row names the tenant and not the cell, so it stays right when a person moves to a new cell. Until a move is through, an answer can name the other cell. The cell then fetches nothing, asks again after five minutes, and does not call the connection ended.

### D2: The cell holds only the identifier, and Home can end it at once

When a call asks for `records.refresh_source`, the gateway looks up the tenant's live connection once, before it contacts the cell, and passes its identifier in a header of its own. No other call gets that lookup. A client that sends the header itself is refused, as for the other internal headers. The header has a value of its own for "no connection". A missing header, or one that says that the lookup failed, means "could not check", and the cell answers `retry_later`. The person then reads no false "not connected".

The cell keeps the identifier in its run state for the schedule and sends it with each fetch. The broker asks one Substrate address about it and gets the answer live or not, with the provider, the account name, a confirmed earlier name, the end date and the tenant's present cell. A fetch names no account and no cell, and the broker refuses unknown fields. It keeps a yes for five minutes. It applies its switch, the refused cells and the limits to the cell in that answer. When Substrate cannot be reached and no answer is kept, the fetch waits: the reply is `retry_later`.

The identifier is the only credential of that question, as a bearer is. It has 256 random bits. Substrate stores it as it is, under a unique index, because the gateway must read it and the row shows the account name anyway. The address limits unknown identifiers and not the broker's own calls. Whoever steals an identifier can learn one account name and have public listens fetched until the connection ends.

A permit signed by the gateway was considered. It needs the same question to Substrate, because a signature cannot be taken back. It adds a format that two repositories share, and a permit for a year would keep an old signing key in use for a year.

This settles these cases:

- **Disconnect.** The row ends, and no fetch goes out after five minutes.
- **A restore of the same cell.** The old identifier returns with the run state, but its row ended or was replaced. Rows live in Substrate's database and do not return with a vault.
- **A copy or a move of the vault.** The identifier works only while the connection is live, for the tenant's present cell.
- **An erased account.** Its rows go with the other rows of the person.

### D3: Connecting starts the refresh

After the row is made, Home sends one short call through the gateway, the way in that Home already uses. The cell stores the identifier with a schedule that is due now and answers. Its schedule worker makes the collection, if there is none, and fetches. So the call is over before Home's time limit, and a slow provider cannot make it fail. The history arrives without a word in a chat. The call starts a schedule again that stopped because its connection ended.

Home says "connected" on that answer. So the cell refuses there, and saves nothing, whenever no play could ever arrive: the vault keeps files, or the collection with the template's title is a file collection, lacks a mapped field, has another key or holds an import of its own under the provider's name. Home then names the list to rename.

Connecting in Home is the person's own request. The collection is therefore made as asked for, and no engagement level holds it back as an automatic one.

When the cell is stopped or the call fails, Home says that the account is connected and that the fetch has not started. The button "Start again" stays beside a connection at all times. It also serves a vault that was restored from before the connection.

The first refresh of an empty collection fetches the newest plays only, one page. Home says this and points to the import of the ListenBrainz export for the older ones.

A person may have a new account name. When the tenant's last connection, live or ended, names another account, Home asks whether this is the same listener under a new name. On a yes the new row keeps the old name as well, and a later row for the same account keeps it too. So a vault that is restored from before the new name still finds its collection. On a no, Home makes no connection. An earlier one stays as it is, and the text says that this vault follows the old account. The broker's answer to the cell carries the confirmed old name, and the cell then takes the new name for the collection that records the old one. No tool has an argument for this, so no agent in a chat can mix two accounts.

### D4: What the proof does not promise

A reset token does not end the connection, because the service keeps nothing to notice it with. The listens stay public, and the person ends the connection in Home. The text beside the form says both.

A renamed account answers 404 under its old name. The schedule stops, and the reply sends the person to Home. If the provider gave the old name to someone else, the vault would receive that person's plays until the connection ends or runs out. The provider's rules on old names were not found. This risk stays, with the year as its limit.

### D5: One queue for all cells

All cells share one address and one start of a request for each second, so the broker keeps one queue for each provider. The cells take turns, one request each. That alone keeps one cell from holding up the others. A person's own request gets no precedence: the broker has only the cell's word for who asks.

- The cell names the time that its refresh has left. When a request cannot go out within it, the broker sends nothing and names the seconds to wait.
- A refresh that stops there saves the pages that it has. The reply says that more plays will follow and when to ask again.
- A scheduled run that the broker cut short or held back runs again after the named wait, not a whole cadence later, and counts no failure. A run that its own time or page limit ends after it saved pages runs again after a minute. A run whose import failed counts as a failure, whatever ended its fetch. On Cloud the cell adds no pause of its own between pages, because the broker keeps the pace. This holds for the way through the broker only. A personal server keeps its rules, and so does the provider's own 429.
- On Cloud the default cadence is six hours and the shortest is one hour, as attributes of the row.

An ordinary refresh has two requests. A full one has eleven and is rare after the first day. The provider's pace allows 21,600 requests in six hours. The broker reports the length of its queue as a metric without content. The design is opened again when a schedule waits longer than one hour.

### D6: What a disconnect leaves

The saved plays stay, because they are the person's. The schedule stops at its next run, when the broker answers that the connection ended. A page that was fetched before the disconnect is still saved. Home names the three facts before the person confirms.

An import that was pending when the vault was backed up may finish after a restore. It holds plays that were fetched while the connection was live, and it fetches nothing.

### D7: Order and switch

No part changes how pages and records are saved. The cell's part calls the saving commands as they are. The order live is: Substrate, the broker with the provider off, the cells, the test cell, then all cells. Home shows ListenBrainz only to a person whose cell is on.

MetaBrainz runs ListenBrainz and asks companies to support it with a monthly amount by their size. Its page names datasets and not the API, and its API page names no rule for companies. Support is therefore a choice of its own and holds no switch. The broker's `User-Agent` names Evermatter, its version and a contact address, as the API requires.

## Risks / Trade-offs

- **The broker depends on Substrate.** Only for a source, and a schedule catches up after a failure. Lists and attachments do not ask.
- **One address for all cells.** A block by the provider stops the refresh for everyone. The rows that were saved stay, and each reply says when the last plays arrived.
- **A person pastes the wrong token.** Any valid token connects the account that it belongs to. Home shows the account name, and a disconnect ends it. The plays of the first page may be saved by then.

## Open Questions

None that hold the design. The missing rule on old names is named above as a risk.
