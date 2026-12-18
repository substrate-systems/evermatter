## Context

`rederive.read()` reports the registry state `unknown` whenever the stored parser version differs from `semantic_index.PARSER_VERSION`. About twenty call sites refuse on that flag. The first on the search path refuses before the cache and before any lane. Rows already carry their own parser version: `semantic_units.parser_version` and `parser_version` in each page's stored summary. `semantic_index.Interpretations.parent` already rejects a stale summary, one parent at a time.

## Decisions

### Two classes of reader

Every site that checks the parser falls into one of two classes. A comment at each site names its class.

- **Answer reads** return results to a caller: page search, BM25 and FTS, the title-contact and carry lanes, unit search lanes, semantic parent-path seeding, graph reads for display, unit-edge totals, unit embeds and the recall lanes. During a pass they serve the snapshot's rows.
- **Decision reads** decide a write: the unit reference check that stops an edit from dropping a referenced unit, unit moves and corrections, and vocabulary usage counts that can remove a category. During a pass they refuse as before.

Search, recall, activation and display reads mark the request as an answer read. Every other caller keeps the refusal. The exception requires a known earlier parser and stored owner objects that answers can read. It gives no authority to interpret a newer or unrecognised format.

### Owner objects behind the build

A release can raise the owner schema with the parser. On 2026-12-18 a release did both, and every answer refused until the pass ended. The store records its owner version. Answers serve when that version is at or past `SERVING_OWNER_FLOOR` and the lexical catalogue is current. The objects at or below the floor exist, so their readers work unchanged. Each newer object's readers withhold what its unfilled rows cannot prove: sensitivity lineage answers None for an unproven item, and a filtering read refuses until the lineage settles. An owner bump whose readers would answer wrongly from unfilled objects raises the floor to its own version, and that release refuses as before. `SERVING_CHECKED_THROUGH` names the newest owner version whose readers were checked. A build past it refuses during its pass until someone checks the new readers, so a forgotten floor fails closed.

### Stale parents become page hits

`AdmittedParents` skips complete summaries that predate the running parser. `require_complete` still raises for other incompleteness. The parent stays a page hit where the lane returns pages. Only current units can qualify the page for a unit filter. Interpreting candidates precedes the result limit, so parsing them again at query time would have no bound.

A graph filter can still use the vocabulary of an explicit, admitted page anchor. The reader selects it from canonical frontmatter or the published frontmatter of an indexed collection manifest. It leaves out old units. An old hint about a unit's parent cannot select the unit's vocabulary.

### Nothing reads as exact

An unreached page can contain the answer to an earlier question. During the pass, display groups omit marks and counts that depend on edges. Filters propagate unknown membership through negation when a family could supply the missing evidence. A current kind or row key can still prove membership. A decision checks the parser before it enumerates candidates, including when there are none.

Search, recall and direct page or unit read summaries lead with the warning that results may be incomplete while the parser re-reads pages. Their diagnostics mark the `parser_pass`. Restricted callers receive the warning without the figures.

### Access is unchanged

Release reads admission facts only at the current facts version, so a page whose stored facts are stale falls back to its own release check or is withheld. The parser gate never decided release.

### Readiness

The unauthenticated readiness route reports `retrieval.parser_pass.state` as `running`, `current` or `unknown`. A direct loopback probe also receives `pages_done`, `pages_total`, `required_parser` and `recorded_parser`. A managed worker serves those figures only when its supervisor proves the probe came from loopback. A remote probe or an older supervisor that sends no proof receives the state alone. The installer checks the promoted worker once and reports the figures when its probe receives them.

The pass adds no retrieval state or reason. A reason would make the process unready. The upgrade wait, supervisor and cell monitoring each read a closed set of states. A separate bounded read supplies parser diagnostics and reports `unknown` when it runs out of time. The readiness proof keeps its normal cache.

The worker counts distinct paths on the first batch. Later batches add their page counts while the counts still match the store revision and lexical generation. An intervening write or a batch that drops an unowned path leaves the figures unknown for the rest of the pass. Readers and later batches do not recount the vault for progress.

### Resolver reuse

Each batch checks the vault triple in its transaction and publishes its catalogue after commit. If the triple changes without a matching catalogue update, the next batch rebuilds the resolver. A refresh with unchanged paths and titles shares the existing maps. Only the transaction binds its prior claims. A name change updates a private copy so a rollback cannot affect later batches.

The resolver has one entry for each indexed vault page. When the store revision and lexical generation match, the batch takes the count from the resolver. A cold start or a mismatch can still require a count over the vault. These checks do not bound the total cost of each batch or guarantee a response time.

## Risks

- Revision-keyed caches turn over at each batch of a pass. The change journal keeps that incremental. The outcome test records serving latency during a pass.
- A facts-only bump still restarts the full pass. Decoupling the admission-facts version from the parser version is a separate change.
