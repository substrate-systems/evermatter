## Context

`capture_sweep.undeclared_referents` runs after a committed durable page write. It reads the written page's parsed state and the preflight corpus, lists up to 3 wikilinked names that resolve to nothing, and rides the post-batch carrier (`commands._carrying_batch_advisories`) into the compact response. The same seam builds the Entity registry index (path, title, aliases, status) from the preflight corpus's pages, once per write.

When a note mentions an existing Entity in prose, the server can find exact names that the Entity answers to. It offers one call to link them. The agent decides which names to link.

## Goals / Non-Goals

Goals:

- An agent that writes a note naming an existing Entity in plain text learns it in the same response, with a ready call that links it.
- The offer is cheap enough to run on every durable page write at the scale of the largest vaults, with no vault walk and no model call.
- A restricted writer learns nothing about Entities it may not see.

Non-goals:

- The server never writes a link by itself.
- A separate change adds derived `mentions` connections (see Follow-up).
- No fuzzy matching, stemming, inflection or translation. A name the agent spells differently is not offered.

## Decisions

### D1. Read prose, but only for names the vault defines

`undeclared_referents` reads wikilink markup only, so that the server never guesses which prose is a name. This block reads prose, but it looks only for the titles and aliases of the writer's own active Entities. The set of names is data: the vault defines it, and an owner adds a name by creating or editing an Entity. The output is an offer that the agent accepts or ignores; nothing reads the match as meaning. This keeps it outside the unsound patterns (registry C6): no list in code decides what a person meant.

### D2. The match rule

1. Build a name index for the write, from the Entity registry entries that the write's preflight corpus already yields to `undeclared_referents` (`capture_sweep._registry_index`, built once per write): each active, writer-visible Entity's title and aliases, normalised with the existing `entity_candidates.identity_key` (NFKC, casefold, collapsed spaces), as word runs. A key that two or more Entities share is ambiguous. A name longer than the name bound is not indexed. A name of one word matches only when it is written as the title or alias is written (after NFC), so a common word that the vault happens to title does not link every sentence that uses it; names of two or more words match whatever their case.
2. Scan the page body with the regions that are not prose masked out: the Markdown parser's code (fenced and inline), links, images, HTML and headings (`markdown_regions.inert_spans`), existing wikilinks (`vault.find_body_wikilinks`), and any word that has the shape of a URL. Frontmatter is not part of the body. At each whitespace-delimited word, take the longest run of words that is a key, allowing a few punctuation characters at the run's outer edges (a combining mark is never one); a name never spans a line break, and matches do not overlap.
3. Drop ambiguous keys, the page's own Entity (a page never offers a link to itself), and any Entity the page already links anywhere in its body or `## Relations`.
4. "New" is decided against the page's pre-write state, as for `entity_candidate`: an Entity is offered only when the write raised its count of unlinked mentions. Editing an old note does not re-offer names it already held.
5. Keep at most 5 Entities, preferring longer names (more words, then more characters), then first position in the page. Dismissed Entities and a quieted family are filtered before the limit, as for `undeclared_referents`.

### D3. The ready call

The block carries one `edit_note` call with `action: "replace_text"` and one `edits` item per listed Entity. Each item replaces the first unlinked mention with `[[<entity link target>|<name as written>]]`. `replace_text` refuses an `old_text` that occurs more than once, so `old_text` is the shortest span around the mention, extended a word at a time, that occurs once in the page as written and once in the page as a surface that shows links by title reads it (a linked page's title can hold the name); the span stays inside the mention's line and between the masked regions around it, and is at most 400 characters. Items run from the last mention to the first. Each anchor stays unique in both views for every subset of the edits that can run before it. The five-item cap bounds the check to 16 page variants. An Entity whose mention has no such anchor stays out of the offer. The offered wikilink must parse as one link in its line and resolve to the named Entity in the writer’s view. An existing local Markdown link also counts when its relative destination names that Entity. The agent removes unwanted edits before calling. The call binds the saved page version, so a later edit makes the call refuse. The edit applies all kept items or none. The call is spelled for the serving surface, like every other `next_action`.

### D4. Gates, dismissal and batches follow `undeclared_referents`

The block is withheld when `structural_suggestions` is `off` or `proactive_capture` resolves to `off`. Its family, `unlinked_mentions`, is quietable. A write-advisory fingerprint dismisses one Entity for one page. Inside a mutation batch the page seam holds each page's group, replacing an earlier hold for that page, and the post-batch carrier lists whole pages in commit order until 5 Entities are listed; each carried page keeps its names and ready call together. The compact response projection carries the block.

The block groups by page, because a batch commits several pages and an Entity is listed once per page: `{"pages": [{"note", "mentions": [{"name", "link", "review", "fingerprint"}], "call"}]}`. `review` and `fingerprint` are the write-advisory handle that dismisses one Entity for that page, the same mechanism `undeclared_referents` uses.

### D5. Disclosure

The index is built from the writer-visible registry only. A name that matches only a withheld Entity is never offered, so a restricted writer sees the same block whether that Entity exists or not.

### D6. Cost

The write already builds the registry index from the preflight corpus's pages for `undeclared_referents` and `entity_candidate`. Building the name index adds one pass over the visible Entity names. A write whose corpus has no registry yields no block. The scan does one dictionary lookup per word per candidate run length, up to the longest key in words. The matcher needs no vault walk, catalogue query or model call. A matcher fault leaves the write successful and omits the block.

## Risks / Trade-offs

- Short or common Entity names (a two-letter nickname, a name that is also an everyday word) will sometimes match an unrelated word. The offer costs one listed line, the agent decides, and dismissal is per page. The development round measures whether false offers train agents to ignore the block.
- An Entity created after a note was written is not offered for that note until the note is next edited with a new mention. Backfilling old notes is a separate, owner-approved repair.

## Follow-up

- The `epistemic-graph` follow-up reuses this change's name index to record derived `mentions` connections for exact, unambiguous matches. It writes them in the same commit as the page and preserves the note's text. The graph then includes the connection when the agent declines or ignores the offer.

## Proof

- Unit tests over the matcher's branches: title, alias, longest match, ambiguous key, own page, already linked, masked regions, Unicode names, pre-write comparison.
- One workflow test through the MCP door: a note naming two existing Entities and one ambiguous name returns the block with two Entities; the ready call commits both links and nothing else; a restricted writer's block is identical with and without a withheld Entity of the same name.
- Before release, one development round on real models (task 3.1) compares the share of existing-Entity names linked with and without the block, on cases that an evaluation lane writes, at one draw.
