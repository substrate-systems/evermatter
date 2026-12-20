## Context

`domain_profile_selection.select` scores each profile page twice. The vector reading takes the page's best chunk cosine against the turn vector the activation pass already encoded. The keyword reading takes a BM25 score from one bounded catalogue query. A page is admitted when either score clears its floor (0.50 and 8.5 by default). Admitted pages rank by the raw sum of both scores, and `profile_domains_max` (2) keeps the first two domains. Ancestors are added after the cap.

The floors were calibrated in round R1 of `add-domain-profiles-and-curation`, on one fixture of about 3,300 notes and six profile pages. BM25's inverse document frequency grows with the number of documents, so the keyword floor means something different on every vault size.

A reproduction with the shipped encoder (bge-m3 int8) and floors shows the effect. A synthetic vault held three profile pages and 3,000 filler notes. The games and media pages each shared one incidental word with a turn about an unrelated everyday subject; the profile for that subject shared none. The games and media pages scored BM25 8.9 and 8.7 against the 8.5 floor and cosine 0.42 and 0.37 against the 0.50 floor. They were served on the keyword score alone. The profile for the turn's subject scored cosine 0.498 and was not selected. With 28 pages instead of 3,000, the same shared words scored BM25 4.4, and no profile reached the keyword floor.

A second, suspected cause works through the vector reading itself. The chunker (`embeddings.chunk_text`) splits a body on blank lines and prefixes each piece with the page title, so a section heading such as `## Observations` becomes a chunk of its own: the title and the heading, with no line of the profile. In a scratch run of one unrelated turn against two profile pages in that shape, the title-and-heading chunk was each page's best chunk and sat just under the 0.50 floor, while each page's best line sat well below it. Neither page was selected in that run, so this route is not reproduced. It is a hazard: a small difference in the turn vector decides whether a profile whose lines are far from the turn is served.

Two further effects follow from the code but did not show in that run. The summed ranking adds a 0..1 cosine to an unbounded BM25, so a page that the keyword reading admits outranks every page that the vector reading admits. With the cap of two, that can push a profile the turn is about out of the block. Such a cut leaves no trace today, because only subject cuts are listed in `omitted`.

## Goals / Non-Goals

Goals: a turn-selected profile is served only when the turn is about its subject; each served or cut profile says why it was chosen.

Non-goals: changing the floors, the cap or the subject-domain route; a learned or model-judged selector; making the keyword score scale-free for the lexical-only mode.

## Decisions

### D0. A profile is scored by the chunks that hold its lines (hardening)

D0 hardens selection against the suspected vector-side cause; it ships only if, against D1 alone, it has fewer wrong fires and loses no further keyed subject (see the arms below). If it does not ship, its spec lines and task are removed before the archive.

The vector reading skips a chunk row when every non-blank line of its chunk, after the title prefix that the chunker adds, is a Markdown ATX heading (`semantic_blocks._HEADING_RE`). A short profile line is prose and still counts. A page whose rows are all skipped has no line the reading can score: it is not selected by meaning, and since it is embedded, the keyword rule does not apply to it either. Such a page holds no line to serve.

A row carries only its page and chunk index at scoring time. The keep mask covers profile pages only and is kept per page, keyed by the page path and the identity of that page's own chunk rows (their chunk indexes and the page's embedded content hash), never by matrix offsets, so a write to another page leaves the mask valid. Building it reads the chunk text of that one page's rows. It is rebuilt only for a profile page whose rows changed since the last build, which is at most the two to eight profile pages and normally none. The rebuild runs inside the stage budget. When the budget cannot afford it, the page is scored without its mask for that request, and `basis` says `mask: "unread"`.

Dropping the heading chunk can lower a page's best score against a 0.50 floor that R1 calibrated with those chunks present. The dev-half floor sensitivity reports that shift.

Rejected:
- Scoring profiles by their observation-unit vectors (`semantic_unit_vectors`). It scores exactly the lines, but on a different score distribution, so it needs new floors and a wider calibration.
- Dropping heading-only pieces in the chunker for all retrieval. That is the sounder fix for recall as a whole, but it changes every page's rows, needs a full re-embed and shifts chunk indexes that other code holds. It is reported as debt for the recall owner.
- `find_results._chunk_carries_prose`. Its 40-character test would also drop a short profile line.

### D1. A page's vector score decides when it has one

Selection applies per page. A page that the vector reading scored is selected only when its cosine reaches `profile_semantic_floor`; its keyword score neither selects nor ranks it. A page that the vector reading did not score keeps the keyword rule: a profile page created or edited since the last embedding pass has no matrix rows (`best_scores` skips it), and when no encoder is resident no page has any. The keyword query runs only when at least one candidate page has no vector score, so a fully embedded vault no longer pays for it.

The cosine is bounded in 0..1 and does not depend on the vault's size, so the shipped floor keeps one meaning across vaults. The keyword score does not.

D1 removes profiles that only an incidental word selected. It does not lower the floor, so a profile whose cosine sits just under 0.50 stays unserved, as the health page in the reproduction did. The measurement reports how often that happens, and how the result moves with the floor.

Rejected:
- A scale-free keyword score, such as BM25 divided by the turn's own maximum. It still admits an incidental shared word, at whatever floor admits real ones.
- A margin over the best non-matching page. With two to eight profile pages there is no population to measure a margin against.
- Requiring both readings. The vector reading already reaches a profile that shares no word with the turn, which the scenario "A turn that shares no word with a profile still reaches it by meaning" requires.

### D2. Rank by the selecting score against its floor

Selected pages rank by the selecting score divided by its floor, so a page selected by meaning and a page selected by keywords compare on one scale. On a fully embedded vault this is the cosine order.

### D3. Each profile says why it is there

Each served or omitted profile entry carries `basis`:

- `{"route": "semantic", "score": <cosine>, "floor": <floor>}` or `{"route": "lexical", "score": <bm25>, "floor": <floor>}` for a turn-selected domain;
- `{"route": "subject"}` for a working-subject domain, beside the existing `subjects` attribution;
- `{"route": "ancestor", "of": <domain>}` for an ancestor added for a touched domain;
- and, on a `semantic` basis, `"mask": "unread"` when the page was scored without its keep mask (D0).

A domain reached by several routes names one, in this order: turn-selected, then subject, then ancestor. Scores are rounded to three decimals. `recall_summary` keeps `basis` in the compact MCP reply. A restricted caller's `basis` reports only scores over pages it can see, as the readings already do.

`basis` stays out of a profile's `generation` and out of the compiled profile cache, so a changed score never resends an unchanged profile.

Not adopted: naming the best-scoring line. The vector reading scores chunks, and a chunk can span several lines, so a line reference would claim more than the reading measured.

### D4. A cap cut is listed

A turn-selected domain that `profile_domains_max` cuts is listed in `omitted` with its `domain`, `label`, `ref` and `basis`, as a subject domain that `profile_subject_domains_max` cuts already is. A cut domain that is already served as an ancestor of a kept domain is not listed again, as the subject cut already excludes inherited domains. It is admitted for the caller before it is listed, so a hidden page leaves no trace.

## Measurement

The R1 fixture and run files are not available. The proof builds a new synthetic fixture and compares the old and new rules on it with the shipped encoder. Three lanes build it, and none of them sees the others' output:

1. A fixture lane writes about 3,000 synthetic notes across everyday and work subjects, and eight profile pages: games, media (parent of games and music), music, health, food, travel, and two work projects. Profile lines read like real ones and use ordinary words.
2. A turn lane writes 60 turns. It writes the 36 on-subject turns from the subject names alone, without the profile lines. They include turns that name a subject only through a title, a person or a project codename, and 8 turns about two subjects at once. A second turn lane, which sees the profile lines, writes 24 bait turns: 12 about no profiled subject that share ordinary words with a profile, and 12 about one profiled subject that also share words with another.
3. A key lane that sees only each turn's text writes which profiled subjects the turn is about. Keys are final before any run.

The fixture's profile pages use the shipped profile shape, with an `## Observations` heading, so the title-and-heading chunk exists. Three arms run on the same fixture, turns and encoder: the old rule, D1 alone, and D0 with D1. D1 alone is judged against the old rule. D0 with D1 is judged against D1 alone: D0 ships only with fewer wrong fires and no further lost keyed subject. D0 is built last, so the D1-alone arm runs at the commit before it. They run through `recall_context` at the MCP door in maps mode. The turns split into dev and test halves at random, stratified by kind; floor sensitivity is read on dev, and the bar is judged on test.

Metrics count turn-selected domains only, never ancestors or subject domains:
- Recall on on-subject turns: the share of keyed subjects served.
- Wrong fires: served turn-selected domains that the key does not name, over all turns.
- F1 per turn, where a turn with an empty key and nothing served scores 1 and any wrong fire there scores 0.

Bar, on the test half:
- Wrong fires fall.
- At most one keyed subject on the test half's on-subject turns is lost against the old rule, and each loss is listed with its scores. With about 18 on-subject test turns an interval is too wide to bound a small loss, so the bar counts losses.

Reported beside the bar: the mean F1 per rule with the paired difference, and dev-half recall and wrong fires at floors 0.40, 0.45, 0.50 and 0.55. Below the bar, the change stops and the design is revisited. The shipped floor changes only through a later change backed by this sensitivity data. The run records in the eval-runs collection.

Selection is deterministic for a fixed encoder and fixture, so one draw answers the question.

## Latency

The profile selection stage already has a timing span in `context_views` (`working_set.profiles`). The proof times that span through `recall_context` on the measurement fixture, with a resident encoder, for all 60 turns, before and after the change on the same machine. It reports the median and the 95th percentile of the warm run, and, apart from them, the first request after a profile page changes, which pays the mask rebuild. D1 skips the keyword query on a fully embedded vault, D0 adds a mask lookup and D4 admits cut domains, so the expected net change is small. The general recall latency gate does not exercise profile selection, so it is not this change's instrument.

## Risks / Trade-offs

- A turn that names a subject only by a rare word that the encoder does not place near the profile loses that profile. The measurement's 36 on-subject turns bound this loss.
- The lexical-only mode keeps the scale defect. It serves vaults without a resident encoder, which are rare, and `selection` already says `lexical` there. A scale-free keyword score is a later change if that mode matters.
- `basis` adds about 60 characters per served profile to the block, outside the request's `max_chars`, as profile lines already are.
