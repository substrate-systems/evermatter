# Select excerpts from the text that retrieval chose

## Search

Search chooses a page and, for a semantic hit, a chunk. The ranker gives no position inside that text.
A lookup of word frequencies across the whole corpus for each hit would add a query to the request.
The selector therefore counts matches in the text already available for each hit.

The selector uses the ranking tokenizer and checks stems against whole ASCII words.
It weighs each distinct query word by the reciprocal of its accepted match count.
The request tokenizes each query once. A moving window scans backwards so each new match starts its term's shortest span.
The selector removes matches by end position. A tie favours a smaller span, then more matches, then the earliest start.
The window starts near the first match and prefers a line boundary. Search keeps the previous fallback if NFKC changes the text or case folding changes its length.

The selector limits the number of terms, their length, the matches per term and the failed stem checks.
Checks for literal matches use the same phrase parser as search and build no excerpt.
A transcript hit keeps its timed line. A quoted phrase that fits takes precedence over word scores.
A short or heading-only chunk still yields to the keyword excerpt. A page with an origin carrier uses cleaned page text.
The selector skips text above 262144 characters. This bounds repeated scans without cutting a carrier or reference in half. Search applies its usual release checks to all excerpts.

## Recall

Recall uses the focus for leads it reached and the turn for other leads. It skips any lead whose release changed the text.
The selector removes origin carriers and wikilinks before choosing a window.
A cut through a link could otherwise expose part of a withheld name.
The separate link list still gives the reader the routes they can follow.

Recall holds eligible released bodies until the map, slice, methods, leads, links and recurrence pointers have their space.
It scans at most 262144 characters across the call and starts a scan only with a stage reserve beyond the final guard.
It pins the completed block for the existing authorization check.
It charges each quoted excerpt against the same character allowance as the lead.
It skips an excerpt that does not fit and tries the next lead.
The hook declares its existing initiator field so that the server skips text the hook cannot display.
The declaration grants no access. The service records only the presence of the excerpt in its private route metadata.

## Date bounds

The filter compiler checks the raw size before it extracts the top-level date bounds.
It compiles a shared set of bounds and retains them for uncertainty reports.
Page, unit and passage search use the same compiler. Internal working-set requests supply no filter expression.
Nested expressions still use the namespaced field grammar.

## Verification

Use the governed reference in `src/evermatter/request_latency_contract.json` for paired keyword and hybrid searches.
Use one runner and verify the same generated pages, turns and served leads on both revisions.
Search keeps its governed workload. For owner activation, import the generated pages into an empty-policy fixture.
Each activation probe asks for a distinct reference in the body of a generated page.
The default task lane needs unrestricted sources. A governed fixture would measure an unavailable lane.
Measure warm activation from command entry through the returned packet. Require a served excerpt for every candidate turn.
Report median and p95 against the subsecond objective. A missing lead, failed sample or changed workload invalidates the comparison.
Keep the on-demand timing report separate from the release checks.

First inspect the failed cases without a model. Select the cases that reach an affected result.
Price a single draw per affected case on both revisions with the same actor and settings before starting.
State the funding source and apply the agreed cumulative budget and approval terms. A date-filter recovery counts separately from an excerpt effect.
Compare required facts, page opens and unopened leads. Diagnose remaining misses or regressions before expanding the run.
For acceptance, require every required fact in three draws on both shipped and bare tool surfaces, without regression on the wider set.
Keep the independent fresh cases separate from the sealed decision set.
