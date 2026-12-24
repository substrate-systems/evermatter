# Where an excluded page is judged

## Context

Two things hide a page from a restricted caller. A rule of the policy withholds it from that caller, and `_access.yaml` excludes it for every caller. This change promises that a restricted answer never tells whether a hidden page exists, so both must give the answer that an absent page gives.

The reviews of this change found the same fault more than once, each time in another place: a function asked the policy and forgot `_access.yaml`. Each repair added the question at the place that the review named. The next review then found the next place. The tests hid the pages with a rule only, so none of them could fail for an excluded page.

## Goals and non-goals

The goal is one place per kind of question, so that a caller of these functions cannot forget the exclusion, and tests that hold for both ways to hide a page.

Three things are not part of it:

- **What the owner reads.** An owner's answer can still name an excluded page.
- **The writes of the owner** in a protected folder.
- **`restricted_release_filter`**, which decides the candidates of a search, a listing and a context. A second engine builds the same decision in SQL, so both must change together. The catalogue holds no excluded page, so a search has none to offer.

## Decisions

### D1. The functions that decide about one page ask about the exclusion themselves

| Question | Function | Answer for an excluded path |
| --- | --- | --- |
| Does a visible page answer this reference in a text? | `_permits` of the reference gate | No, so the text shows the marker, as for an absent page |
| Must a door answer as if this existing file were absent? | `write_target_withheld` | Yes, for a restricted caller, if a file is there |
| May this path stand in a structured answer (a name, a title, a count of links, a timeline)? | `page_filter_over`, and so `visible_page_filter` | No, whether or not a page is there |
| May a hit name this successor? | `_refused_successors` | No |

The callers of these functions do not ask again. The media doors needed a check of their own in an earlier draft. With D1 they need none, because they already ask `write_target_withheld`.

Two alternatives were rejected. A check in each caller is what failed. One check in the dispatcher, over the finished answer, comes too late: a title, a count and an error code no longer show which page they came from.

### D2. The gate asks when it judges references, not when a policy exists

`judges_view()` says whether the gate marks references for this request. The exclusion is asked under exactly that condition. A vault without rules has no restricted reading, so its answers stay as they are, apart from the case in the risks below.

### D3. The exclusion is asked first

The exclusion is a comparison of strings, from one read of `_access.yaml` for each gate or filter. The gate therefore asks it before it reads the page. A vault that excludes nothing skips it.

### D4. Every test of this change runs for both ways to hide a page

The tests build the same vault with and without the hidden pages and compare the answers. A fixture now runs each of them twice: once with a rule that withholds the folder, and once with `_access.yaml` that excludes it. A new read, door or argument that is added to those lists is then tested for both.

## Risks

- **A vault whose rules were removed but that remembers a deletion.** The gate exists there and judges no reference. An excluded page and an absent one must still read the same, which a test of its own checks.
- **A place that decides about a page without these functions.** D4 finds it only when a test asks that place. The functions of D1 are the ones that the reads and doors in the tests go through.
- **A caller that relied on seeing an excluded path.** A restricted caller loses the name, the title and the count of links of such a page. That is the purpose.

Undo: revert the change. Nothing is stored.
