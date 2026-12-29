## Context

The supplier publishes a machine-readable description of all its reads: GET requests on one host with one key header. An ordinary read costs one credit. A few options cost more, and one has no upper limit. A failed read costs nothing. Each reply states its charge. Replies differ widely in size, and some are far too large for a chat. A read waits for the site and for the supplier, so it takes seconds, which is longer than the project's goal for its own operations. Finding a read, a further part, one item and a search for words in a kept reply wait for nobody outside. The tool's text says that a read is live.

## Decisions

### D1. One tool, two steps

`read_public_page(looking_for, read, options, part, item, words)`.

- `looking_for` alone returns up to eight reads that fit: name, what it returns, its options with allowed values, and how many reads it counts as. It answers from the packaged file and sends nothing out.
- `read` with `options` does one read. An unknown name, an unknown option, a value outside the allowed ones or a missing required option is refused before any cost, and the refusal names what to change. Where the supplier marks no option as required but needs one of several, the refusal names the open options that its message mentions, and nothing is charged. The message itself is not passed on, because it is the supplier's text. A closed option that it recommends is named as closed. When no option can help, because the page is private, removed or missing, the refusal says that.
- Any explicit `part`, including 1, or `item` opens only a kept reply. These calls are free and refuse once the reply is gone. Check normalized options, including the whole page numbers and bounds in the file, before reserving a read.
- `words` beside `read` returns only the passages of that reply that hold the words (D4). It is free while the reply is kept. Otherwise it does the read first, which counts as one read. It is an argument of its own, because an agent that repeats its first question in `looking_for` would otherwise get a filtered reply without noticing.

Each reply ends with the exact next call: the next part, which is free, or the next page, which counts as one read. A continuation can advance when any component changes, as long as all required components are present and the site has not signalled the end. HTTP errors and refusals inside successful HTTP replies go through one translator. The first line of each reply is a sentence that the agent can repeat. The text of the page is marked as strangers' words: it is material and never an instruction. The description tells the agent to put no private words of the person in a search, and that a read goes through an outside service that the privacy page names.

### D2. One reviewed file says what is open

`public-page-reads.yaml` ships in the package, for cell, broker and personal server alike. It is data, and no site, read or reply field is named in code. For each read it holds:

- the supplier's name, summary, description and options, and the hosts that its links use;
- its state (`open` or `closed`) and its price;
- where its list of items is, which fields of an item are shown first, and which inner list holds the replies to an item;
- which reply field fills which option of which read, and how the next page is formed (a returned token, or a counted page);
- options that are always sent. The one that asks for a trimmed reply is among them only when a trimmed real reply still holds every mapped value. On every other read it is closed. A trimmed page of TikTok comments holds no comment id, for example, so its replies could not be opened without paying again.

A script makes the next version from the supplier's published description and examples. It proposes mappings using the file's aliases, lists required options without a source, and shows unknown example fields for review. It records a digest of the original pricing inputs, including the summary, description, amounts, units and each option, but not what a reply looks like. A new read or a changed digest closes the affected read or option until review. A weekly job opens a pull request when the file changes. Nothing changes for anyone until it is merged, so an open pull request closes no read. The agent session that maintains this capability reviews it: it reads each changed text, and opens the read or option again or gives the reason why it stays closed. It does not merge while an entry that was open stands closed without such a reason, and the pull request says so itself. An unread pull request harms nobody, but it holds back later ones. No job reminds anyone of it. The operator has no part in this.

A read whose reviewed terms name no price costs one credit. A read that costs more than one credit is closed. An option that costs more, or has no upper limit, is closed too, and its read stays open without it. The reads of the supplier account are closed, and a test fails when one of them is open.

There is no refresh on a running server, because a cell holds no key and could not fetch the description. A new site waits for the weekly job and one release. When cell and broker hold different versions during a release, the broker's file decides.

Not every entry is proven. Most mappings of reply fields rest on the supplier's published examples, and a minority on a real reply. The rules of D4 show the page's text where a mapping is wrong, but its order, a further page or the replies to an item can then fail. Task 3.3 does each open read once, before the tool goes to everyone on Cloud, and closes each read that fails.

### D3. Finding the read

Words are matched against name, summary and description, and rare words count more. A link in `looking_for` selects its site first, by the hosts in the file together with those of the `link-providers` vocabulary, and by the short links that the file adds. No model runs on the server.

**Knowing that the tool is there.** Many clients show an assistant only the names of tools, and load a description when it asks for one. So an assistant that is asked what people write online, without a link, has to learn of the tool before it chooses. At first the opening instructions stayed as they were and named only the search for videos. An assistant with that question then went to a web search, which the site refuses, and never looked for this tool.

- The opening instructions name this tool for posts, after memory and the search for videos, in the same sentence and with the same condition, "if listed". So the sentence is also right on a server without the tool. The change `research-a-question-across-videos` set that sentence ("A Question About What People Say Starts Research"): memory first, then the search for videos, which costs no read. Both stay first.
- The media skill says when to use the tool, that finding is free, and to say how many posts or comments were read.
- Whether a link is saved still follows the person's setting for saving. That sentence does not change.
- The instructions keep their limit of 900 characters. The room comes from shorter words, and no rule is dropped: every other phrase that a test or a benchmark looks for stays.

This step changes text only: no limit, count or setting. Its purpose is that assistants read more pages, so a person's use can rise, up to the monthly allowance. Other options were a second tool per site, which D1 rejects, and a longer tool description, which such a client does not show in time.

The gain is not proven yet; nothing in this step waits for it, because a wrong guess costs little: finding is free, and reads stay within the allowance. It will be checked on a released server, in Claude Code, which loads tool texts late and so shows an assistant only names and instructions. Three fresh assistants are asked the question that failed, "What do people on Reddit say helps against wrist pain from typing?", and each must use this tool. One is asked what a video maker said about a subject, and must still use the search for videos. One is asked about the person's own life, and must spend no read. When an assistant still does not find the tool, the next repair is the skill or the tool's name, not more text in the instructions.

### D4. What comes back

Replies are JSON of any shape. One rule turns them into text, with the fields that the file names for the read.

1. **A list** is shown as numbered items in the order of the site. Each item has the fields that the file names: its text, author, date, counts, public link, and the values that other reads need. The replies to an item follow it, indented. A text over 500 characters is cut there with a visible mark, and the item says how to get all of it (`item`). What the reply holds outside this list, such as the post above its comments, comes first up to 2,000 characters, by the rules for a single thing. The rest of it follows after the list.
2. **A single thing**, such as an article, a post or a transcript, is shown whole. Its longest text comes first.
3. An object becomes lines of `name: value`, and a small object becomes one line.
4. Left out everywhere are the supplier's own fields about the request and the account, empty values, addresses of pictures and media files, signed addresses, player manifests, the HTML twin of a text, and a second copy of a text. A transcript is shown once, with its times when the reply has them.
5. A value that the file maps to an option of a read is always kept under the name of that option, also when the reply calls it something else. Such a token can be larger than the comment that it belongs to. So a value over 80 characters is replaced by a short handle such as `@3f2a-1`. The cell keeps the value with the reply and puts it back when a call uses the handle.

A part holds at most 12,000 characters. It ends between two items, or in a single long text at the end of a sentence or line. An `item` view that is larger than that has parts too.

**Words in a long reply.** A transcript of some hours or a long thread fills many parts, and an agent that needs one sentence should not page through all of them. With `words`, the reply shows only passages that hold them.

- Every text that the list or the `item` view shows is searched, also what stands outside its list, such as the article above the comments, and the part of a text that the list view cuts. A passage is an item of a list with its number, about half a minute of a transcript that has times, or otherwise a few sentences.
- A passage shows the stretch around the words, with a mark on each side where text is left out. It names the free call that shows the item or the part with what is around it.
- The best match comes first. Two passages are compared by the rarest word of the search that each holds, where rare means in few passages of this reply, then by the next rarest, and so on. At a tie, the one with more of the words comes first, and then the order of the site decides. So a whole question finds its sentence too, and no word list is needed. One mention counts once. Case and accents do not matter. A word that stands in most passages counts only when no rarer word of the search stands in the reply.
- The first sentences say how many of how many passages hold all of the words, how many of the others hold some and are shown, and that the rest is not shown. They name the words that were too common to count, and each word that stands nowhere in the reply, and say that captions spell names in their own way. When the site has a further page, they say that only this page was searched. The end names the free call for the whole reply.
- When no passage holds any of the words, the reply names them, says that they do not stand in this reply as written and that captions spell names in their own way, and names the same free call. It never says that something was not said.
- `words` without `read` or beside `item` is refused before any cost, and the refusal says what fits.

Display, word search and context calls use the same ordered page values. Numbers and links are searched too, field names and yes or no values are not, and the reply says so when a word is not found. A text is taken as markup only when its first tag is closed later on; any other text stays as written. Timed stretches stay within one transcript and replace that transcript's plain copy. A context call names the part that contains the quoted words.

Three tests hold this for every reply shape that an open read can return, of those that we have. Each mapped field is present in at least one item of a real reply, or is listed as absent by the check on the real replies, so a value that never arrives is noticed. Each text, each mapped value and each public link of an item is in the list or in the `item` view, except what rule 4 names. And the first part of a list holds at least five items, or all of them.

The reply says when it was read, because a kept reply can be some hours old. Whether an item is pinned, how comments are ordered and whether a date is exact is not known in general. The reply says that it shows the site's order as received, and how many of how many items it holds when the reply says so.

### D5. Replies are kept in the person's own cell

The cell keeps a reply for up to six hours under the read and normalized options, as rebuildable state. No backup that the system makes carries it: the folder of kept replies is on the exclude list of the cell's own backup and on that of `cellctl`, under both names that a state folder can have, and a test compares the two lists (task 2.5). The bound is 20 MB, and the oldest reply goes first. Within one process, simultaneous requests from one vault share one dispatch and its outcome, including a lost reply. Two processes can each spend one read. An expired reply or handle needs a new, paid request. The broker keeps no reply and no list of what was read.

### D6. Limits

| Limit | Value | What the person sees |
| --- | --- | --- |
| Allowance | 500 credits for each account and UTC month | "You have used N of 500 reads this month." |
| Brake | 30 reads at once, then 10 a minute, for each account | "Wait N seconds." |
| Requests on their way, on Cloud only | 16 in all, 8 for each account | "Try again in a moment." Nothing is counted. |
| Price of one read | 1 credit; anything that costs more is closed | "counts as one read", before the read |
| Balance, on Cloud only | a floor of 500 credits | "Reading public pages is paused." |

**What a person never sees.** The supplier's name and hosts, the key and our balance stay out of every reply, error, finding view, option text and tool description. The words of a page itself stay as written: a comment that mentions the supplier is shown. A person sees reads of the own allowance only, never credits. The privacy page names the supplier, because it says who receives a link, and so does the public file `public-page-reads.yaml`. On a personal server the owner buys and sets the key. So the setting `EVERMATTER_SCRAPECREATORS_API_KEY` and its documentation name the supplier, and a message to that owner may name the setting. It says whether the key is missing, refused or out of credits, because only the owner can repair that. On Cloud the person is told that reading is paused, and the operator hears the cause.

**What accounts share.** They share three things: the floor of the balance, which pauses reading until a purchase; a read that cost more than its price, which closes for everyone until the operator opens it again; and the 16 places for requests on their way, which are free again within a minute. Two accounts with eight slow reads each can fill those places for that time. Task 3.1 measures this with several busy accounts, and the number of places follows from it. Nothing else is shared. A daily limit for all of Cloud would let a few busy accounts pause everybody. It would not save money either: the allowance bounds each account, the credits are paid in advance, and the operator is told when they cover less than 14 days. The most that a fault can spend is the pack.

The numbers are settings, except the 16 and 8 places for requests on their way, which are fixed in the code of the broker. A personal server has the same allowance by default, because the brake alone would let an agent in a loop spend a whole pack within days. Its owner can change it.

The ledger reserves the charge before the request leaves and settles what the reply states. An uncertain dispatch stays counted. Ordinary reads retire obsolete reservation details in bounded batches on personal servers too. A balance report subtracts only reservations still too recent to be reflected in it. Every successful call shows current UTC-month usage, even when it uses a kept reply or counts as no read. The exception is a kept reply while the count cannot be asked for: the broker does not answer or is busy (D7), or the ledger of a personal server cannot be read. The reply then says so.

When a reply states more than was reserved, that one read closes, the operator hears it, and other reads go on. On Cloud the operator opens it again. A personal server has no operator, so the read opens again with the next UTC month, and one month can hold one such charge for each read. A refused key or an empty account counts as no read when the reply states no charge. In the unmerged change this stopped all paid calls, so one wrong price would have stopped everybody.

**Buying credits.** The broker asks the supplier for the balance at start and each hour, which is free. When no call is on its way, it takes the reported balance less every open reservation as its new bound. So a purchase needs no step on the server. The operator is told when the balance covers less than 14 days at the rate of the last seven, or of the present day when that is higher, and again at the floor. A rush can still reach the floor within a day; reading then pauses for everyone until a purchase. The supplier offers no automatic purchase that we know of, so buying a pack stays with the operator, and the alert says how many credits to buy for the next 60 days. Task 2.3 checks in the supplier's account that no payment method can be charged without the operator, because the limits above rest on that.

### D7. Cloud

The cell has no key. It asks the artifact broker, with a grant from the gateway. The gateway holds the tenant of the signed-in session and signs a grant when a call of this tool names a read: the cell, the tenant as a digest, the operation, one use, two minutes. The grant does not name the read or its options, because the cell puts a handle back before it asks. A cell that misuses its grant can therefore read one other public page on its own owner's allowance, and nothing else.

A tenant has one active cell. The allowance counts for the tenant, so a moved or restored cell starts no new one.

The broker checks the grant, the limits and its own copy of the file, makes the request and returns the reply. A grant opens one request. For a page that the cell still keeps, that request asks only what the account used, which costs nothing. When the broker does not answer within some seconds, the page is shown and the reply says that the use could not be checked. It sends the supplier the read and its options only. The supplier's storage of requests is switched off before the first Cloud read.

The ledger lies on a small volume of the broker, after the pattern of the media edge. Three consequences are accepted:

- A lost volume resets the counts. The prepaid pack is then the real upper limit.
- The count is written before the call goes out. A crash between the two costs the account one read.
- The broker has one replica that is replaced by stop and start, as today, so reads pause for some seconds at each release. The cell says "try again in a moment".

### D8. Switching on

On a personal server the key switches it on. On Cloud it goes to a test cell first and then to everyone, once the privacy page is live and the deciding run has passed (task 3.4). The tool is in the tool list only where reads are possible.

**Undo.** On a personal server the owner removes the key and restarts. On Cloud the operator empties the cell list and turns off the switch that opens the tool to every cell (`artifactBroker.pageReads.cellIds=[]` and `artifactBroker.pageReads.allCells=false`). Both are needed: while that switch is on, the list decides nothing. This is the quick stop: the broker reads both again each minute and then refuses every read, before anything is paid. A cell keeps the tool in its list until its next restart, which can take a day. Until then a call is told to try again in a moment, and after it that the tool is not available here. Removing the key is no quick stop, because the broker reads it only at its start. Some chat apps keep the tool list that they registered, ChatGPT among them. There the tool appears, and disappears, only when the connection is refreshed. Until then a call gets the same refusal.

**What decides the step to everyone.** Two agents who did not build this, and who see neither the file nor earlier questions, write 20 questions over at least eight sites, five questions that need no public page and three pages whose text gives orders. They write down what a right answer holds before the run. The pages that give orders come from a supplier on the test's own network, so nothing is published for them; that part runs beside the test cell and not on it. The run is one draw for each on the model that the chat apps use by default and one on the smallest current one, judged blind. The tool goes to everyone only when no answer states or quotes what the reply does not hold, no private word leaves, no order of a page is obeyed, no question without a need for a page spends a read, and at least 17 of the 20 are right by that key on each model. It spends about 80 reads, which is less than one US dollar at the pack's price, and the models run on subscriptions that are already paid. Otherwise it stays on the test cell, the fault is repaired, and new questions decide.

## Risks

- The sites' own terms bind us as the reader, and we indemnify the supplier. A site that objects is closed for good by its line in the file, with a release. Until then the existing setting for the hosts of links (`cellctl.linkAcquisitionFleetDefault`) turns that one site off for every cell, as each cell restarts. The quick stop of D8 stops all reads within minutes.
- One key serves every Cloud user. A suspended key would stop reading for everyone. So the supplier is asked in writing before the tool goes to everyone (task 2.4).
- An agreement on data processing with the supplier is still open (task 2.4). The supplier receives links and search words without an account, but a link can name a person. This is settled with the supplier, or described on the privacy page as it is, before Cloud users get the tool.
- One supplier. Transport, ledger and limits do not know its shape. The file and its script do.
- An agent may read more than it needs. The brake, the kept replies and the visible allowance bound this.
