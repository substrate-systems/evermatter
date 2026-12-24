# Proposal

## Why

A page's header is YAML. A rename put the new name into a header link as it is, so a name with an apostrophe or a quote mark ended the quoted value early. A page of a compiled kind then refused the rename; every other linking page was saved with a header that no reader parses. The way back failed too: an old name that stands escaped in a header was not found as a link.

## What Changes

- A rewrite reads and writes a header link through the quoting of its value. An unquoted value that the new name would change is written in single quotes.
- The pointer write compares a header link as its value reads, and admits such added quotes as part of the link's span.

## Capabilities

### Modified Capabilities

- `command-surface`: the rule for the pointer spans of append-only pages says how a header link is compared.

## Impact

- `header_links.py` holds the one rule; the inbound-link scan, the move rewrite, the record filename migration, the relayout and the pointer-write proof use it.
- No new table or index. A stored link row of an earlier release answers under the name that it reads as.
