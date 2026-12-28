## Why

Removing link fragments from a search preview can also remove words that explain why the result matched. Python and the read engine need the same condition for serving a trim.

## What Changes

- Compare a proposed trim with the ordinary preview window.
- Read row and compact link syntax at its original positions before collapsing whitespace.
- Use the page to locate a chunk whose index-time whitespace was collapsed.
- Say what a recognised link is. A bare address is not one, and a cut inside it stays as it is.
- Require the plain cut for every caller except the unrestricted owner, in the worker and in the read engine.

## Impact

Search preview text can change for unrestricted owners. The release gate continues to receive the ordinary cut for restricted callers. Half links that remain in a preview: a link that never closes, a link in code, a reference-style link and a bare address.
