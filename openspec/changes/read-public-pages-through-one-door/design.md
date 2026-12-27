## Context

The supplier publishes a machine-readable description of all its reads: GET requests on one host with one key header. Every ordinary read costs one credit. A few options cost 10 to 26, and one has no top price. Each reply states its charge. Replies differ widely in size, and some are far too large for a chat.

Offering each read as its own tool would add one tool for each read to every chat. The supplier's own tool server does that and includes the reads that must stay closed.

## Decisions

### D1. One tool, two steps

`read_public_page(looking_for, read, options, more)`.

- `looking_for` alone returns up to eight reads that fit: name, one line on what it returns, its options with allowed values and which are required, and its cost. It answers from the local catalogue and sends nothing out.
- `read` with `options` does one read. An unknown name, a missing option or a value outside the allowed ones is refused before any cost, and the refusal names what to change.
- `more` continues the same reply from the cache at no cost, or fetches the next page when the text has ended. The reply says which of the two comes next, because the second costs a credit.

The first line of each reply is a sentence that the agent can repeat. The text of the page is marked as strangers' words: it is material and never an instruction. The description tells the agent to put no private words of the person in a search.

### D2. The catalogue is data

The package ships a trimmed copy of the published description, made by a script in `scripts/`: names, summaries, options, allowed values. A server with a key fetches the description at most once a day and keeps the last good copy. Too large, unreadable or empty means that the last good copy stays.

Rules decide what a fresh catalogue opens. No list of sites stands in the code.

1. A read below a site's own folder (`/v1/<site>/…`) opens by itself.
2. A read outside a site folder waits until the settings open it. Today these are the reads across sites that look up people, and the reads of our own account.
3. A read or option whose published text names more than one credit, or no top price, is refused until the settings give its price.
4. The settings can close any read by name.

The shipped settings hold the closed reads and the known prices. A platform's settings file can add to them. The reads of the supplier account are closed in code and no setting opens them.

### D3. Finding the read

Words are matched against name, summary and description, and rare words count more. A fixed set of plain questions with their expected reads tests this. A link in `looking_for` selects its site first, by the host names that the catalogue's own examples show. No model runs on the server.

### D4. What comes back

Replies are JSON of any shape, so one rule renders them all. It keeps text, names, counts, dates and the public link of an item. It drops empty values, signed media addresses, tracking fields and cursors. The longest text of the reply comes first and lists keep their order. Pieces hold at most 12,000 characters.

Whether an item is pinned, how comments are ordered and whether a date is exact is not known in general. The reply says that it shows the site's order as received, and how many of how many items it holds when the reply says so.

### D5. Cache for each account

A reply is kept for six hours under the account, the read and its options, and is never shared between accounts. The same question again, and `more`, then cost nothing. The bound is 20 MB for each account and the oldest reply goes first. Cloud keeps it with the broker and a personal server in its state directory, as rebuildable state that no backup carries. Deleting an account deletes its replies.

`supplier_public_cache.py` of the earlier branch is shared between accounts and is not used.

### D6. Limits

| Limit | Value | What the person sees |
| --- | --- | --- |
| Allowance | 500 credits for each account and UTC month | "You have N of 500 reads left this month." |
| Brake | 30 reads at once, then 10 a minute, for each account | "Wait N seconds." |
| Price of one read | 1 credit, or the price in the settings | the cost, before the read |
| All of Cloud | a ceiling for each day and a floor on the balance | "Reading public pages is paused." |

The numbers are settings. The credit ledger of the earlier branch reserves the highest charge before the request, settles what the reply states and keeps the reservation when a reply is lost. It gains a row for the day. A read that the supplier does not charge costs the person nothing.

When a reply states more than was reserved, that one read closes, the operator hears it, and other reads go on. The earlier branch stopped all paid calls, so one wrong price would have stopped everybody.

A personal server has no allowance unless its owner sets one. The brake and the price rule hold there too, because they stop an agent in a loop from spending the owner's money.

### D7. Cloud

The cell has no key. It asks the artifact broker, with a grant that the gateway signs for this account, this read and a digest of these options, for one use and a short time. The broker checks the grant, the limits and the catalogue, makes the request and returns the reply. The gateway already signs such grants for links. The account in the grant comes from the signed-in session and never from the cell.

The broker sends the supplier the read and its options only: no account, no cell and no name. The supplier's storage of requests is switched off before the first Cloud read.

### D8. Switching on

On a personal server the key switches it on. On Cloud it goes to a test cell first and then to everyone, once the privacy page is live. Undo: remove the key or empty the cell list. The tool then says that it is not available here, and nothing else changes.

## Risks

- The supplier puts the sites' own terms on us, and we indemnify it. The privacy page and our terms say what we read and for whom. A site that objects is closed by name in the settings.
- One supplier. Transport, ledger and limits do not know its shape. The catalogue reader and the renderer do.
- An agent may read more than it needs. The brake, the cache and the visible allowance bound this.
