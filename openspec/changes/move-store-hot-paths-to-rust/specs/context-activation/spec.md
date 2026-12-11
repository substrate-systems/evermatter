## ADDED Requirements

### Requirement: The native lexical engine serves only admitted ranking

The native lexical engine SHALL serve only a query that ranks over a caller's admitted pages. Activation's restricted callers and find's restricted lexical lane share that ranking. The Python admitted ranking is the ranking that serves such a query with `EVERMATTER_NATIVE_LEXICAL=off`. A query that ranks on the catalogue SHALL stay on its current rung, and `EVERMATTER_LEXICAL_BACKEND` SHALL keep its values.

#### Scenario: An unrestricted caller's ranking does not change

- **WHEN** an unrestricted caller activates a turn on a vault where the native engine is on
- **THEN** the stage ranks on its current catalogue rung
- **AND** the stage's span does not name the native engine

### Requirement: The native lexical stage runs as one GIL-released call

When the native lexical engine serves the stage, one native call SHALL cover the parts of the stage that the native build holds. That call SHALL release the GIL for its whole length. Only the query's stems, filters and limits, its candidates' page ids and a handle to the admitted set SHALL cross into the call. An admitted set SHALL cross once for each content digest, not once for each query.

#### Scenario: An admitted set crosses once

- **WHEN** a restricted caller activates two turns with the same admitted set
- **THEN** the admitted set crosses into the native engine once
- **AND** the second query passes only its stems, filters, limits, candidates and the set's handle

### Requirement: The native lexical stage keeps its time beside busy threads

The bar applies on the harness's store-mode arm with a restricted caller, beside two busy pure-Python threads. There the native stage's p95 SHALL be at most 0.7 times the Python admitted ranking's p95 on the same arm. It SHALL also be at most a quarter of the `activation-live-warm` threshold. Each figure is the median of five repeats. The nightly latency measurements SHALL report both figures against this bar.

#### Scenario: Two busy threads leave the native stage within its bar

- **WHEN** the harness runs the store-mode restricted arm beside two busy pure-Python threads at the service's switch interval
- **AND** runs the arm once with the native engine and once with the Python admitted ranking, five times each
- **THEN** the native stage's median p95 is at most 0.7 times the Python admitted ranking's median p95
- **AND** it is at most a quarter of the `activation-live-warm` threshold

### Requirement: The native lexical stage ranks over the caller's admitted pages

The native lexical engine SHALL take its stems from the Python tokenizer and SHALL NOT tokenize text itself. It SHALL take the corroboration filters as data from Python and SHALL hold no copy of their rule. Its page count, average length and document frequencies SHALL cover only the caller's admitted pages. A page that the caller cannot see then moves no score.

#### Scenario: A withheld page moves no score

- **WHEN** a restricted caller activates a turn whose words occur on a page that the caller cannot see
- **THEN** the native engine's scores for the caller's admitted pages are the same as when that page does not exist

### Requirement: The native lexical ranking equals the Python admitted ranking

The native lexical engine's paths, scores, order and tie-breaks SHALL equal the Python admitted ranking. That ranking is Okapi BM25 over the admitted pages as `rank_bm25.BM25Okapi` 0.2.2 computes it, including the idf floor.

#### Scenario: The admitted ranking assertions pass on the native engine

- **WHEN** the exact-ranking and withheld-page assertions of the admitted ranking equivalence tests run against the native engine
- **THEN** every ranked path, score, order and tie-break equals the Python admitted ranking
- **AND** a native control, not a check of Python postings, shows that the native engine served

### Requirement: A native lexical stage that cannot answer leaves the stage to the Python admitted ranking

The Python admitted ranking SHALL serve the stage when the native module is missing or the native call fails. It SHALL also serve when the native index holds another catalogue generation than the query's pinned one. It ranks the same way, so a fallback SHALL NOT change a ranking. The stage's span SHALL name the engine that served it.

#### Scenario: An index behind the catalogue leaves the stage to the Python admitted ranking

- **WHEN** a query pins a catalogue generation that the native index does not hold
- **THEN** the Python admitted ranking serves the stage with the same ranking
- **AND** the stage's span names the Python admitted ranking as the engine that served

### Requirement: The native lexical index builds off the request path

The native index SHALL apply a page change after the commit of that page's lexical rows. Its first build SHALL read stored stems in bounded batches at background priority, and no request SHALL wait for a whole-vault build. The Python admitted ranking SHALL serve until the build completes.

#### Scenario: A request during the first build gets the Python admitted ranking

- **WHEN** a restricted caller activates a turn while the native index's first build runs
- **THEN** the Python admitted ranking serves the stage without waiting for the build
- **AND** the stage's span names the Python admitted ranking
