## Why

Removing link fragments from a search preview can also remove words that explain why the result matched. Python and the read engine need the same condition for serving a trim.

## What Changes

- Compare a proposed trim with the ordinary preview window.
- Read row and compact link syntax at its original positions before collapsing whitespace.
- Use the page to locate a chunk whose index-time whitespace was collapsed.

## Impact

Search preview text can change for unrestricted owners. The release gate continues to receive the ordinary cut for restricted callers.
