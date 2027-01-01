## Why

A write receipt names the links that have no page, and lists a withheld page's name exactly like a name without a page. That holds for words that the writer sent itself. A curation plan keeps words that somebody wrote earlier, and it records no author. Its reply to a restricted caller must therefore show links as the saved page shows them to that caller.

## What Changes

- The receipt of a plan step that a restricted caller runs carries no `undeclared_referents` block and no `entity_candidate` block.
- A restricted caller's own plan, also one that its episode resumes, loses the two advisories as well, because the plan records no author. A warning about a link without a page no longer names it there.
- Direct writes, and every reply to an unrestricted caller, stay as they are.

## Impact

- Affected spec: `write-time-identity-candidates`
- Affected code: `curation.py`, `governance/egress.py`
