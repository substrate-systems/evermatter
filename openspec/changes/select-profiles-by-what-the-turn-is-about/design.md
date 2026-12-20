## Context

`domain_profile_selection.select` scores each profile page twice. The vector reading takes the page's best chunk cosine against the turn vector the activation pass already encoded. The keyword reading takes a BM25 score from one bounded catalogue query. A page is admitted when either score clears its floor (0.50 and 8.5 by default). Admitted pages rank by the raw sum of both scores, and `profile_domains_max` (2) keeps the first two domains. Ancestors are added after the cap.

The floors were calibrated in round R1 of `add-domain-profiles-and-curation`, on one fixture of about 3,300 notes and six profile pages. BM25's inverse document frequency grows with the number of documents, so the keyword floor means something different on every vault size. A reproduction on a synthetic vault shows the defect:

| Vault | Games cosine | Games BM25 | Health cosine | Served |
|---|---|---|---|---|
| 28 pages, one shared incidental word per profile | 0.42 | 4.4 | 0.53 | health |
| Same pages plus 3,000 filler notes | 0.42 | 8.9 | 0.50 | games, media |

On the larger vault the vector reading still separates the subjects, but the keyword reading admits two unrelated profiles, and the summed ranking (about 9.3 against about 0.5) pushes the health profile past the cap, with no trace.

## Goals / Non-Goals

Goals: a turn-selected profile is served only when the turn is about its subject; each served or cut profile says why it was chosen.

Non-goals: changing the floors, the cap or the subject-domain route; a learned or model-judged selector; making the keyword score scale-free for the lexical-only mode.

## Decisions

### D1. The vector reading alone admits when it ran

When the vector reading scored any profile, a page is turn-selected only when its cosine reaches `profile_semantic_floor`. The keyword score neither admits nor ranks. When the vector reading could not run (no resident encoder, a disabled encoder, or an encoder whose index does not match), the keyword reading keeps today's rule.

The cosine is bounded in 0..1 and does not depend on the vault's size, so the shipped floor keeps one meaning across vaults. The keyword score does not.

Rejected:
- A scale-free keyword score, such as BM25 divided by the turn's own maximum. It still admits an incidental shared word, at whatever floor admits real ones.
- A margin over the best non-matching page. With two to eight profile pages there is no population to measure a margin against.
- Requiring both readings. The vector reading already reaches a profile that shares no word with the turn, which the existing scenario "A turn that shares no word with a profile still reaches it by meaning" requires.

### D2. Rank by the admitting score

Turn-selected pages rank by cosine when the vector reading ran, and by keyword score in the lexical-only mode. Adding the two scores mixed a 0..1 value with an unbounded one.

### D3. Each profile says why it is there

Each served or omitted profile entry carries `basis`:

- `{"route": "semantic", "score": <cosine>, "floor": <floor>}` or `{"route": "lexical", "score": <bm25>, "floor": <floor>}` for a turn-selected domain;
- `{"route": "subject"}` for a working-subject domain, beside the existing `subjects` attribution;
- `{"route": "ancestor", "of": <domain>}` for an ancestor added for a touched domain.

A domain reached by several routes names the first in fitting order. Scores are rounded to three decimals. `recall_summary` keeps `basis` in the compact MCP reply. A restricted caller's `basis` reports only scores over pages it can see, as the readings already do.

### D4. A cap cut is listed

A turn-selected domain that `profile_domains_max` cuts is listed in `omitted` with its `domain`, `label`, `ref` and `basis`, as a subject domain that `profile_subject_domains_max` cuts already is. It is admitted for the caller before it is listed, so a hidden page leaves no trace.

## Measurement

The R1 fixture and run files are not available. The proof builds a new realistic synthetic fixture and compares the two rules on it, with the encoder that the service ships (bge-m3 int8).

1. A fixture lane writes about 3,000 synthetic notes across everyday and work subjects, and eight profile pages: games, media (parent of games and music), music, health, food, travel, and two work projects. Profile lines read like real ones and contain ordinary words.
2. A turn lane that sees only the profile list writes 48 turns: 30 about one or two profiled subjects, 12 about no profiled subject but sharing ordinary words with some profile, and 6 that mix one profiled subject with incidental words from another.
3. A key lane that sees only each turn's text writes which profiled subjects the turn is about. Keys are final before any run.
4. Both rules run on the same fixture, turns and encoder, through `recall_context` at the MCP door with maps mode.

Metrics per turn: precision and recall of turn-selected domains against the key; a wrong fire is any served profile whose subject the key does not name. Reported: mean F1 per rule, the paired F1 difference with a bootstrap 95% interval, and wrong fires per rule.

Bar: the new rule has fewer wrong fires, and the lower end of the paired F1 interval (new minus old) is at least -0.05. Below the bar, the change stops and the design is revisited. The run records in the eval-runs collection.

Selection is deterministic for a fixed encoder and fixture, so one draw answers the question.

## Risks / Trade-offs

- A turn that names a subject only by a rare word that the encoder does not place near the profile loses that profile. The measurement's 30 on-subject turns bound this loss.
- The lexical-only mode keeps the scale defect. It serves vaults without a resident encoder, which are rare, and `selection` already says `lexical` there. A scale-free keyword score is a later change if that mode matters.
- `basis` adds about 60 characters per served profile to the block, outside the request's `max_chars`, as profile lines already are.
