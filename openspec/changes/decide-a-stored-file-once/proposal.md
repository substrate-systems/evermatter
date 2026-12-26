## Why

A stored item can consist of an original file and the page that describes it. A caller reaches the item by either one. Two decisions about one item are hard to understand and to rely on, so the item needs one answer.

## What Changes

- The scopes that name the page of an original also name the original.
- A stored Markdown original is decided as an original and as a page, and the narrower answer holds.
- Rules name an item by its stored path. A restricted caller gets no answer for another spelling of it.
- A download needs a release that strips nothing.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `governance-kernel`: one release decision for a stored original and its page.

## Impact

`membership.py`, `egress.py` and the video and audio reads. No stored data, setting or policy format changes. A file whose page a rule withholds is now withheld too; to share it, the rule or a grant must open that scope.

The page of a dataset is its card, which can lie in another folder. The card counts when a scope selects by project, tag, type or class. A policy that selects by path or reference alone decides the data file and its card each by its own place, as before.

A stored Markdown original can also be read as a page. That read is decided by its own text, not by the page beside it. A later change can add the second page there.
