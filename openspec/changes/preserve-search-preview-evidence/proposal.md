## Why

A search preview is a window of the page, and its edge can fall inside a link. The reader then sees half a stored path or half an address. The reply that shows links by title already repairs a part of this: it removes an open `[[` and everything after it. That step knows neither the query nor code, so it also removes the words that explain why the result matched. A trim at the cut itself needs one rule for both, the same in Python and in the read engine.

## What Changes

- Compare a proposed trim with the ordinary preview window.
- Read the links of a row preview in the rows, before their white space is folded. The compact cut reads the excerpt that it receives, which is usually folded.
- Keep a half link that a preview still has after the search offered it a trim, in the reply that shows links by title. Every other caller's reply of that kind still loses it.
- Use the page to locate a chunk whose index-time whitespace was collapsed.
- Say what a recognised link is. A bare address is not one, and a cut inside it stays as it is.
- Require the plain cut for every caller except the unrestricted owner, in the worker and in the read engine.

## Impact

Search preview text can change for unrestricted owners. The release gate continues to receive the ordinary cut for restricted callers. A link without a label is left out whole, its page name included, unless the query matches in it.

Half links that remain in an owner's preview: every cut in text that is no recognised link, and every link whose trim was rejected to keep a match. A restricted caller's preview keeps all of them. Excerpts of a semantic unit and searches served from an authorization projection are not trimmed.

`add-compact-search-excerpts` said that a compact excerpt is a prefix of the full one. For the unrestricted owner it can now be a trim of that prefix, and this change amends that sentence.
