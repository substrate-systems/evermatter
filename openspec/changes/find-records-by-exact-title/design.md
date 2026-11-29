# Design

## Context

The public Records tool lists collections when the caller supplies no collection. A filtered query reads one collection. A generated MCP fixture confirms both behaviours with two collections that hold the same work title.

The existing typed query compiler supports an indexed seek for equality on a declared string field. The missing pieces are a title declaration, bounded collection selection, and a result that carries provenance and describes coverage.

The tool design follows the guidance to give an agent one operation and the context it needs to use the result. [Writing effective tools for agents](https://www.anthropic.com/research/writing-tools-for-agents)

## Decisions

1. Extend `query_records` with `title`. Allow `collection`, `limit`, and `more` in this mode. Reject other query arguments with a repair that names the conflicting inputs. The ordinary Records read action handles the lookup.
2. Declare a top-level string title and optional identifying fields in `title_lookup`. Compare the stored string exactly using a ready typed equality index. Identifying fields are fully released non-link scalars. Apply the existing field release plan to the title and details. Require a released natural key for row provenance, including keys whose public identity derives from the natural key.
3. Native Records collections can opt in through `title_lookup`. The lookup never walks file collections or legacy views. For a native summary whose rows share the manifest's policy path, use a canonical row subject and the current content floor, connector restrictions, scope rules and lifecycle markers to prove whole-row admission. Cover possible rows even in an empty collection. Keep this proof independent of held candidates. A visible declaration whose storage cannot supply that proof contributes to incomplete coverage.
4. Route this read directly to the admitted store. Skip the ordinary collection-title resolver and its file walk. At both intake and release, the canonical ownership reader checks for catalogue overflow using an indexed `LIMIT` on collection identifiers before fetching any manifest bodies. If it fits, validate the same ownership namespace as an ordinary read, with the existing manifest size and candidate limits. Check the shared Records deadline between declarations and ownership comparisons. Return unavailable if the store is missing, a transition prevents a bounded proof, or the deadline or catalogue limit is reached. Resolve a supplied collection selector within the resulting visible store catalogue.
5. Use the typed index compiler for each admitted collection and require a page-bounded seek. Batch identities and fully released scalar fields through the native selected-column decoder. Apply the shared page and byte budget, then order by collection and row identity. Reuse the existing opaque cursor and bind it to the title, scope and read proof.
6. Bind catalogue membership and coverage, current admission and the maintained revisions of the title and returned fields to the existing terminal release check. Include zero-hit collections and the page lookahead. A mismatch discards the page and continuation and returns a retryable unavailable result. The same proof governs the first page and later pages.

## Coverage

Complete means the lookup checked every visible title declaration in the requested scope. A complete page can have zero matches or a continuation. Partial means the lookup checked some of that scope and could not check the remainder. Unavailable means the lookup could not certify any searched scope. The reply leads with a plain outcome and puts internal failures in diagnostics. A withheld declaration behaves like an absent declaration.

## Release and proof

The [Records load target](../../specs/records/spec.md#requirement-records-records-its-load-target) covers store collections of up to 100,000 rows and filtered pages of up to 100 results. Use one Records profile for the whole lookup, with the published filtered-page budget as the response target. Measure sparse and dense matches across several generated collections at both published sizes. Exercise catalogue exhaustion at the existing bound. Measure the ordinary named-collection query before and after on the same instrument.

Exercise the public MCP tool on generated collections. Check two exact namesakes, a longer title, visible mixed access, a withheld title, continuation and a changing read decision. Check a zero-hit collection whose contents change during release. Reuse the same workflow on the published wheel. Check tool selection on the affected neutral request with an approved subscription model and keep the evidence private.

Ordinary release delivers the read operation. Collection authors opt in through their existing manifest and index workflow. Reverting the release withdraws the lookup and preserves existing read permissions.
