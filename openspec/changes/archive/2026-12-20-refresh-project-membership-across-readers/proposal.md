# Keep project membership current across readers

## Why

A project filter can miss a page whose ownership question names the project. A collection can still use the project names its manifest reader recorded before the rules changed.

## What Changes

- Use the existing item-by-item rule for project membership in filters, page metadata, routing and collection access.
- Trim surrounding whitespace once for every reader, as ownership review already does. Ignore names that are empty after trimming.
  Read a filter operand, a policy scope and a memory contract scope by the same rule as the page names they are compared with.
- Keep a page's `project` key as its home project for graph, activation and relation scoping, even when `projects` lists others.
- Keep the distinction between a missing project field and an empty declaration.
- Read the current manifest's projects for access decisions, including decisions on older records. Preserve the stored history.
- Record which version of the page admission rules the store has applied. A change to those rules starts a refresh independently of parser changes.

## Capabilities

### Modified Capabilities

- `attention-queue` keeps the ownership rule and refers only the membership rule to the governance kernel.
- `governance-kernel` defines the common membership rule and the evidence an access decision can use.
- `structured-retrieval-filters` applies that rule to both indexed filters and direct reads.

## Impact

A project restriction can now withhold material it missed before. A project grant can also release material it missed before.
A policy scope reads its project names by the same trim rule as pages and collections. A restriction written with a padded name keeps selecting a page whose name is padded the same way.
Search and derived page data need a refresh on upgrade. The store checks each page during its existing background pass.
On a store-mode vault, a project-filtered search refuses as warming while the membership refresh runs. It answers through an ordinary parser pass, with the existing `parser_pass` caveat.
Store status reports the stored and required admission version beside the parser versions.
The Records load target and the connector deadline during the membership refresh are unverified until task 3.4.
The change adds no external dependency and does not rewrite collection history.
