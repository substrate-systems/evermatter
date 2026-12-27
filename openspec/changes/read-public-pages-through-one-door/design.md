## Context

The supplier publishes a machine-readable description of all its reads: GET requests on one host with one key header. An ordinary read costs one credit. A few options cost more, and one has no upper limit. A failed read costs nothing. Each reply states its charge. Replies differ widely in size, and some are far too large for a chat. A read is live and takes seconds, so this tool is outside the goal of subsecond recall, and its text says so.

## Decisions

### D1. One tool, two steps

`read_public_page(looking_for, read, options, part)`.

- `looking_for` alone returns up to eight reads that fit: name, what it returns, its options with allowed values, and its cost. It answers from the packaged file and sends nothing out.
- `read` with `options` does one read. An unknown name, an unknown option, a value outside the allowed ones or a missing required option is refused before any cost, and the refusal names what to change. Where the supplier marks no option as required but needs one of several, its own message is passed on, and it charges nothing.
- `part` returns a later part of a reply that was already paid for, at no cost.

Each reply ends with the exact next call: the next part, which is free, or the next page, which costs a credit. The first line of each reply is a sentence that the agent can repeat. The text of the page is marked as strangers' words: it is material and never an instruction. The description tells the agent to put no private words of the person in a search.

### D2. One reviewed file says what is open

`public-page-reads.yaml` ships in the package, for cell, broker and personal server alike. For each read it holds the supplier's name, summary, description and options, the hosts that its links use, its state (`open` or `closed`) and its price. It is data, and no site or read is named in code.

A script makes the next version from the supplier's published description. It keeps every reviewed state and price, and marks each new read and each changed price as `closed` until a person has looked at it in the pull request. It never opens anything by the shape of a path: an account read and an ordinary page can look the same.

A read whose text names no price costs one credit. The script searches the options for price words too. An option that costs more than one credit, or has no upper limit, is closed, and its read stays open without it. The reads of the supplier account are closed, and a test fails when one of them is open.

There is no refresh on a running server. A cell holds no key and could not fetch the description, and a new site then waits for one release. When cell and broker hold different versions during a release, the broker's file decides.

### D3. Finding the read

Words are matched against name, summary and description, and rare words count more. A link in `looking_for` selects its site first, by the hosts in the file together with those of the `link-providers` vocabulary, which knows the short links. No model runs on the server.

### D4. What comes back

Replies are JSON of any shape, so one rule renders them all, in the order of the site:

1. An object becomes lines of `name: value`, a list becomes numbered items, and a small object becomes one line.
2. A long text that is a field of the reply itself comes first. Texts inside lists stay with their author and place.
3. Left out are empty values, addresses of pictures and media files, signed addresses, player manifests, and the HTML twin of a text.
4. A value that another read takes as an option is always kept. The long tokens among them can be larger than the comments around them. So a value over 80 characters is replaced by a short handle such as `@3f2a-1`. The cell keeps the value with the reply and puts it back when a call uses the handle.

A part holds at most 12,000 characters and ends between two items. A test takes every text of a reply and checks that it is in the parts, except the HTML twins and manifests of rule 3.

Whether an item is pinned, how comments are ordered and whether a date is exact is not known in general. The reply says that it shows the site's order as received, and how many of how many items it holds when the reply says so.

### D5. Replies are kept in the person's own cell

The cell keeps a reply for six hours under the read and its options, as rebuildable state that no backup carries. The same question again, a later part, and the handles of a reply then need no new read. The bound is 20 MB, and the oldest reply goes first. After that time a handle is refused with the advice to read the page again. The broker keeps no reply and no list of what was read: it streams the reply to the cell, as it does with a file.

### D6. Limits

| Limit | Value | What the person sees |
| --- | --- | --- |
| Allowance | 500 credits for each account and UTC month | "You have N of 500 reads left this month." |
| Brake | 30 reads at once, then 10 a minute, for each account | "Wait N seconds." |
| Price of one read | 1 credit | the cost, before the read |
| All of Cloud, each day | 2,000 credits, or 50 for each account that has the tool, whichever is more | "Reading public pages is paused until tomorrow." |
| Balance | a floor of 500 credits | "Reading public pages is paused." |

The numbers are settings. A personal server has the same allowance by default, because the brake alone would let an agent in a loop spend a whole pack within days. Its owner can change it.

The credit ledger of the unmerged change reserves the charge before the request leaves, settles what the reply states and keeps the reservation when a reply is lost. It gains a row for the day. A read that the supplier does not charge costs the person nothing.

When a reply states more than was reserved, that one read closes, the operator hears it, and other reads go on. In the unmerged change this stopped all paid calls, so one wrong price would have stopped everybody.

**Buying credits.** The broker asks the supplier for the balance at start and each hour, which is free. When no call is on its way, it takes the reported balance less every open reservation as its new bound. So a purchase needs no step on the server. The operator is told when the balance covers less than 14 days at the rate of the last seven, and again at the floor. The supplier offers no automatic purchase that we know of, so buying a pack stays with the operator, and the alert says how many credits to buy for the next 60 days.

### D7. Cloud

The cell has no key. It asks the artifact broker, with a grant from the gateway. The gateway holds the tenant of the signed-in session and signs a grant when a call of this tool names a read: the cell, the tenant as a digest, the operation, one use, two minutes. The grant does not name the read or its options, because the cell puts a handle back before it asks. A cell that misuses its grant can therefore read one other public page on its own owner's allowance, and nothing else.

A tenant has one active cell. The allowance counts for the tenant, so a moved or restored cell starts no new one.

The broker checks the grant, the limits and its own copy of the file, makes the request and returns the reply. It sends the supplier the read and its options only. The supplier's storage of requests is switched off before the first Cloud read.

The ledger lies on a small volume of the broker, after the pattern of the media edge. Three consequences are accepted:

- A lost volume resets the counts. The prepaid pack is then the real upper limit, and no payment method is stored with the supplier.
- The count is written before the call goes out. A crash between the two costs the account one read.
- With a volume the broker is replaced by stop and start, so reads pause for some seconds at each release. The cell says "try again in a moment".

### D8. Switching on

On a personal server the key switches it on. On Cloud it goes to a test cell first and then to everyone, once the privacy page is live. The tool is in the tool list only where reads are possible. Undo: remove the key or empty the cell list. New chats then have no such tool, and a call from an open chat is told that it is not available here.

## Risks

- The sites' own terms bind us as the reader, and we indemnify the supplier. A site that objects is closed by its line in the file.
- We found no agreement on data processing with the supplier. It receives links and search words without an account, but a link can name a person. This is settled with the supplier, or described on the privacy page as it is, before Cloud users get the tool.
- One supplier. Transport, ledger and limits do not know its shape. The file and its script do.
- An agent may read more than it needs. The brake, the kept replies and the visible allowance bound this.
