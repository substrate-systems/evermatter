## Projection

Use the collection's declared item presentation to identify its long-text columns. On an unfiltered query without a sort or explicit columns, omit those columns. The reply reports the browse projection and the number of released columns it omitted. The collection manifest names the columns. Collections without that declaration use their existing projection.

An explicit column list requests exact values. `options.detail="full"` requests all released columns. Filters and sorts keep their existing default projection. Match and sort rows on their governed values before applying the presentation. Retain row identity and version, value types and released source versions.

## Page budget

Limit the complete MCP tool result to 32 KiB of UTF-8. Count text and structured content, JSON escaping, the continuation and any notices the MCP wrapper adds. Use the final serializer as the check.

An unfiltered query over a synthetic collection with long text fields can return a page larger than this budget, for both Markdown and store collections. A local MCP client writes such a page to a file and shows only a preview, while it keeps a page below the budget inline. A hosted client may use another threshold, so the budget leaves headroom rather than matching one client.

Use the flat query's governed selection, ordering and snapshot checks before the legacy response caps. Bind the continuation to a fixed-length fingerprint of the complete normalized query, including its projection and resolved collection. The caller resends the same query. Keep the fingerprint in the reply in place of the raw query echo. The transport projection can then fit even when the caller supplies a long valid predicate.

Select the bounded page from one admitted read. On the store selection path, use one ordered cursor for the selected row payloads. Decode completed rows and at most one lookahead row. Read default column inference rows in their existing batch. When the result includes links, read just those fields from the candidate window and resolve their targets together before sizing the released rows. A short byte page advances by the rows it delivers. Keep the existing fallback for query shapes that require the whole read.

## A row larger than a page

Pass the MCP row budget and projection into the flat query path. Reuse its canonical row selection and release checks. Make one canonical row available to the MCP path before the legacy response-size checks in the evaluator, rendering and terminal validator. Use the canonical row size and shape bounds on this internal value. Keep the legacy response-size checks on the routes that still return a legacy rendering.

Return a whole row when it fits. If the next row cannot fit on an empty page, return consecutive fragments of its governed JSON. Include its provenance and unresolved link fields in the fragment payload when they cannot fit with the whole row. Tag the fragment with its row identity and position. Move to the next row when the current row is complete. Keep fragment progress distinct from the count of complete objects in `rows`.

Run the whole row through the dispatcher's terminal release and secret-scrubbing checks. Then serialize it once and cut each fragment from that released text. The MCP wrapper preserves the text and counts its JSON escaping against the page budget. On each fragment request, release the row again and verify the digest before applying the stored offset. A change to a released link or field invalidates that continuation even when the source snapshot is unchanged.

## Verification and release

Use the Records load target of 100,000 rows. Filtered queries with a limit up to 100 have a p95 budget of 300 ms at 5,000 rows and 1 s at 100,000 rows. Compare the same generated data and client on both revisions. Count rows hydrated as well as rows returned.

Run the proof over the installed wheel's MCP interface before release. Confirm the connector path on an admitted synthetic collection when available. Roll back the package to restore the previous reply shape if clients cannot follow the continuation.
