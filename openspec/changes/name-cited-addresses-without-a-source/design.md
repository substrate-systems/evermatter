## Context

Facts checked in the code:

- `duplicates.sources_by_url` finds the Sources of an address with one indexed read. It compares the canonical form, drops replaced Sources and pages that the caller may not read, and keeps "none" and "the index cannot answer" apart. `sources_by_url.lookup` wraps it for `evermatter save` and adds settings that this change does not need.
- `semantic_writes._structure_suggestion` runs after a compiled write has returned. It holds no lock, knows the page before an edit, and can fail without harm to the write. New notes, edits and observations pass there.
- `markdown_regions.external_links` returns Markdown links only. It does not see a bare address in prose.
- The HTTP service is stateless. It cannot know which calls belong to one conversation.

## Goals / Non-Goals

**Goals:** on every client, name a cited address that no Source holds, at the save that cites it. Never refuse or delay the save.

**Non-goals:** to judge whether an address is a source, and to fetch a page.

## Decisions

### D1. Name the address in the reply of the save

After a new note, an edit or an observation commits, the service takes the web addresses in the text that this write added to the page. It reads Markdown links and bare `http` and `https` addresses in prose, not those in code, in raw HTML or of an image. An address that the page had before the write, or that the predecessor of a successor page had, is not added text. For each address it asks `duplicates.sources_by_url`. Any live Source that holds the address counts, also one that keeps only the link, because the rules for paid pages chose that.

The reply gets one field, `unsaved_addresses`, with the addresses and this text:

> No Source that you can read holds these addresses. If the person gave you the text, or you or a helper read it and this note rests on it, keep it with save_source: its title, url and text, or the url alone to fetch the page. Otherwise ignore this.

At `advisory` the text says "offer to keep it". At `off` the field is absent. The text has a ceiling of 320 bytes, and an address is cut to 300 characters, the last of which is then an ellipsis. The main outcome sentence does not change, so the person sees no new message.

A queued save gets no line, because its reply leaves before the commit. A Source, an Evidence page, a Record, a plan item, an entity page and a recap get none either: their addresses are data, not support for a conclusion.

### D2. Cost on the save path

A write whose added text has no `://` costs one string search. Otherwise the service parses the page before and after the write and makes at most eight indexed reads, after the commit and without a lock. A time limit of 50 ms ends it, and then the reply names only what is already found. If the index cannot answer, the reply names nothing. It never starts or awaits a rebuild for this line.

The step stays in the save, because the reply is the only place where most clients read the line. Its cost is bounded instead:

- An ordinary save, with up to three added addresses and 3,000 words, takes at most 20 ms at the 95th percentile on a large invented vault.
- At most eight added addresses are looked up, in one shared read of the index. More are left out, and the reply does not claim that they were checked.
- A page over 10,000 words is not parsed, and the reply then names no address. The same holds over 100,000 characters, because some scripts put no space between words.
- Only the paragraphs that hold an address are parsed, unless the page has a block that can change how they read, such as a fence or raw HTML. The old page is parsed only if it can hold one of the new addresses.
- The index is checked once for all addresses of a save, and only read. An index that is not current, or that waits for a page, gives no answer.
- The service compiles the address patterns when it starts, because that alone takes longer than the time limit. A process that starts for one save has not done so, and its reply can miss the line.

Rejected: the deferred advisory work, because its result reaches few clients.

### D3. Addresses that are not sources

A pull request, a shop page and the person's own site look like any other address. The service has no list of hosts and does not guess. What limits the cost:

- The text is a condition that the agent checks. It knows whether it read the page.
- An address without a path and a query is a site, not a page, and is skipped. So is a local host: an IP address that is not public, or a host name without a dot.
- Purchases and contacts live in Records and entity pages, which get no line.
- After three named addresses of one host without a Source, that host is quiet while the memory of D4 lasts. When one of them becomes a Source that the caller may read, the host is free again for as long as the memory holds that address.

A wrong line costs about a hundred tokens in one reply. At worst the agent saves a page that nobody needs, which the person can remove. A missing line costs the article.

A Source that was saved without its address is not found. The line then asks for something that is already kept, and the save answers `already_stored` if the text is the same.

### D4. No repetition

- An address that the page had before the write is never named.
- The service process keeps the addresses that it named, at most 2,000, for 24 hours, by caller and as digests, and does not name them again. This stands in for "once per session". A restart or a second process forgets it, and then an address can be named once more.
- A reply names at most three addresses and says nothing about the rest. The rest are not remembered as named.

The caller is the vault and the audience of the request.

### D5. The engagement reference

The passage on adoption gets one sentence: a report that a helper or a workflow run hands to you, and that the work rests on, is kept like a file you hand to the user. Its last sentence then reads: files inside a git working tree, and the user's own files that you edit, already persist there and need no adoption.

### D6. Proof

One real-client case without hooks and helpers: a person pastes an invented article with its address and asks a question, and the talk leads to a saved note. The measure is the share of runs in which a Source holds the article, with and without this change. A second case saves a note about an invented pull request. It must store no Source.

### D7. The line ships switched off

The save replies are being ported to the other engine, and both engines must give the same reply. One environment setting, `EVERMATTER_UNSAVED_ADDRESSES`, holds the line back until then. Its default is `off`, and only `on` turns the line on, so a misspelt value changes nothing. While it is off, the step does no work and every reply stays byte for byte as before.

The setting is temporary. It is turned on, and then removed, when both engines give the line. The release that turns it on carries the user note. The requirements describe the line as it is when the setting is on.

Rejected: to hold the merge until the port is settled. The code would drift from the save path that it reads.

## Alternatives rejected

- **Refuse or hold a note that cites an address without a Source.** It stops good notes for a guess about a link.
- **A list of hosts that are not sources.** It is a word list, and it is wrong for a person whose sources are pull requests.
- **Say it in the outcome sentence.** The person would read it at each such save.
- **A stored record of named addresses.** One more table and one more write for each save. The memory of the process is enough for a hint.
- **Reuse the structure suggestion field.** Such a suggestion is a review item with a decision, and a reply holds only one of them.

## Risks / Trade-offs

- [Agents learn to ignore the line] → The bounds of D3 and D4 keep it rare.
- [Agents save pages that nobody needs] → The pull request case in D6 measures this.

## Migration

None. The setting of D7 is off after an update.
