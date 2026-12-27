## Context

`serve-connected-sources-on-cloud` lets a cell reach a provider through the artifact broker and only there. A list for Soundiiz needs one grant for one call. A listening history also needs fetches at times when nobody calls.

ListenBrainz shows every account's listens in public. The token of an account can also submit and delete listens. `validate-token` answers the account name of a token. A person can reset the token at any time. The API asks each client application for at most one call a second.

So the proof protects no secret of the provider. It keeps the service from collecting the listening history of other people, and a vault from filling with a stranger's plays.

## Decisions

### D1: Home holds the connection and never the token

Substrate keeps one row for each connection: a random identifier, the person, the cell, the provider, the account name, when it was made, when it runs out and when it ended. The person enters the token in Home. Substrate sends it once to `validate-token` over TLS, takes the account name from the answer and drops the token. The token enters no log, error, row or analytics event. It is never a tool argument, because a chat provider keeps its transcript.

A new check replaces the row of the same cell and provider: the old one ends and a new identifier starts. A connection runs out after one year.

### D2: The permit is signed, and Home can end it at once

When a call asks for `records.refresh_source`, the gateway looks for a live connection of that person's cell. If there is one, it signs a permit with the operation `refresh_source`, the cell, the provider, the account name, the connection's identifier and its end. It uses the key and the header of the other grants, but an audience of its own, so no permit passes for a grant and no grant for a permit. The cell keeps the permit beside the schedule in its run state. Home needs no way into the cell.

The permit alone is not enough. The broker sends it to one Substrate address, which verifies it again and answers whether that connection is live. The permit is the only credential of that question, so the broker needs no new secret. The answer holds no account data. The broker keeps a yes for five minutes and a no for one minute. When Substrate cannot be reached, a yes counts for one hour more. After that, the fetch waits and the reply says when to try again.

This settles four cases:

- **Disconnect.** The row ends. Within five minutes no fetch goes out, or within 65 minutes when Substrate cannot be reached.
- **Restore of the same cell.** The old permit returns with the run state, but its connection ended or was replaced. The row lives in Substrate's database and does not return with a vault.
- **Restore to another cell, or a copy.** The permit names another cell. The broker takes the cell from the permit and never from the request, so a copied permit could still fetch those public listens until the connection ends. It opens nothing else.
- **An erased account.** Its rows go with the other rows of the person.

A permit that the gateway renews every few hours would need a call of the person, and a schedule has none. A renewal by the broker would hand a signing key to the broker.

### D3: What the proof does not promise

A reset token does not end the connection, because the service keeps nothing to notice it with. That is acceptable: the listens stay public, and the person ends the connection in Home. The text beside the form says both.

A renamed account answers 404 under its old name. The broker passes that on, the schedule stops, and the reply sends the person to Home. If the provider gave the old name to someone else, the vault would receive that person's plays until the connection ends or runs out. The provider's rules on old names were not found. This risk stays, with the year as its limit.

### D4: One queue for all cells

All cells share one address and one second for each request, so the broker keeps one queue for each provider.

- A person's own request goes before a scheduled one. At most three go in a row while a scheduled one waits. Within each kind, the cells take turns, one page each.
- One cell has at most one refresh in the queue, and a refresh has at most ten pages.
- When a page cannot go out within 20 seconds, the broker sends nothing and names the seconds to wait. The cell answers `retry_later`.
- A scheduled refresh that must wait runs again after the named time, not a whole cadence later. It keeps its failure count. This changes `_next` in `source_schedule.py` for a personal server too, for a wait that is shorter than its cadence.
- The start of a schedule on Cloud is spread over the cadence by a digest of the cell, so that a release does not make all cells due together.
- On Cloud the default cadence is six hours and the shortest is one hour, as attributes of the row.

At one page a second and at most eleven requests for a refresh, six hours hold about 1,900 scheduled refreshes when every one is full. The ordinary refresh has two requests. The broker reports the length of its queue as a metric without content, and the design is opened again when schedules wait longer than one hour.

### D5: What a disconnect leaves

The saved plays stay, because they are the person's. The schedule stops at its next run, when the broker answers that the connection ended. A page that was fetched before the disconnect is still saved. Home names the three facts before the person confirms.

An import that was pending when the vault was backed up may finish after a restore. It holds plays that were fetched while the connection was live, and it fetches nothing.

### D6: Order and switch

The code that saves pages and records is under a freeze while saves move to Rust, so this change merges after that. The order is: Substrate's table and address, the broker and the gateway with the provider off, the cells, the test cell, then all cells. Nothing in Home shows ListenBrainz before the switch for that cell is on.

MetaBrainz runs ListenBrainz and asks companies to support it with a monthly amount by their size. Its page names datasets and not the API, and its API page names no rule for companies. The operator settles this with MetaBrainz before the switch. The broker's `User-Agent` names Evermatter, its version and a contact address, as the API requires.

## Risks / Trade-offs

- **The broker depends on Substrate.** Only for this provider, and a yes outlasts a short failure. Lists and attachments do not ask.
- **One address for all cells.** A block by the provider stops the refresh for everyone. The rows that were saved stay, and each reply says when the last plays arrived.
- **A person pastes the wrong token.** Any valid token connects the account that it belongs to. Home shows the account name before the first fetch.

## Open Questions

None that hold the design. The rules on old names and on commercial use are named above with their owner.
