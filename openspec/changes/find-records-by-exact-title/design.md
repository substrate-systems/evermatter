# Design

## Context

The public Records tool lists collections when the caller supplies no collection. A filtered query reads one collection. A generated MCP fixture confirms both behaviours with two collections that hold the same work title.

The existing typed query compiler supports an indexed seek for equality on a declared string field. The missing pieces are a title declaration, bounded collection selection, and a result that carries provenance and describes coverage.

The tool design follows the guidance to give an agent one operation and the context it needs to use the result. [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents)

## Decisions

1. Extend `query_records` with `title`. Allow `collection`, `limit`, and `more` in this mode. Reject other query arguments with a repair that names the conflicting inputs. The ordinary Records read action handles the lookup.
2. Declare a top-level string title and optional identifying fields in `title_lookup`. Require a single-field index on the title and compare the stored string exactly when that index is ready. Use the existing field release plan for the title and non-link scalar details. Require a released natural key for row provenance, including keys whose public identity derives from the natural key.
3. Native Records collections with stored rows can opt in through `title_lookup`. For a native summary whose rows share the manifest's policy path, use a canonical row subject and the current content floor, connector restrictions, scope rules and lifecycle markers to prove whole-row admission. Cover possible rows even in an empty collection. Keep this proof independent of held candidates. A visible declaration with unproved row admission or an index build pending contributes to incomplete coverage.
4. Route this read directly to the admitted store. Sweep only the visible file manifests that canonical ownership does not select, so a visible file collection counts as not checked without reading any store collection twice. At intake and release, check for catalogue overflow using an indexed `LIMIT` on identifiers before fetching manifest bodies. Validate the canonical ownership namespace with the existing manifest size and candidate limits. Batch manifest and field admission inputs, index layouts, and revisions. Check the shared deadline between declarations and ownership comparisons. Return unavailable when the store cannot establish the bounded proof. Resolve a supplied selector in the visible store catalogue, answer a selector that names a visible file collection as unsupported, and refuse a title that a store and a file collection share as ambiguous.
5. Use the typed index compiler for each admitted collection and batch the page-bounded seeks within the database's statement limits. Batch the selected rows and their scalar reconstruction metadata for the page. Bound the selected bytes so a large unselected field cannot withhold a small result. Return the prefix that fits the shared page and byte budget, in collection and row identity order. Bind the existing opaque cursor to the title, scope and read proof.
6. Bind catalogue membership and coverage, current admission and the maintained revisions of the title and returned fields to the existing terminal release check. Include zero-hit collections and the page lookahead. A mismatch discards the page and continuation and returns a retryable unavailable result. The same proof governs the first page and later pages.

## Coverage

Complete means the lookup checked every visible Records collection in the requested scope. A collection without a declaration, with a withheld declaration, or stored as files counts as not checked, and the summary gives each count. A complete page can have zero matches or a continuation. Partial means the lookup checked some of that scope and could not check the remainder. Unavailable means the lookup could not certify any searched scope. The reply leads with a plain outcome and puts internal failures in diagnostics. A withheld declaration behaves like an absent declaration.

## Release and proof

The [Records load target](../../specs/records/spec.md#requirement-records-records-its-load-target) covers store collections of up to 100,000 rows and filtered pages of up to 100 results. Use one Records profile for the whole lookup, with the published filtered-page budget as the response target. Measure sparse and dense matches across several generated collections at both published sizes. Exercise catalogue exhaustion at the existing bound. Measure the ordinary named-collection query before and after on the same instrument.

Exercise the public MCP tool on generated collections. Check two exact namesakes, a longer title, visible mixed access, a withheld title, continuation and a changing read decision. Check a zero-hit collection whose contents change during release. Reuse the same workflow on the published wheel. Check tool selection on the affected neutral request with an approved subscription model and keep the evidence private.

Ordinary release delivers the read operation. Collection authors opt in through their existing manifest and index workflow. Reverting the release withdraws the lookup and preserves existing read permissions.
