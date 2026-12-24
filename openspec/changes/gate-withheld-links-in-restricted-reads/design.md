# Where an excluded page is judged

## Context

Two things hide a page from a restricted caller. A rule of the policy withholds it from that caller, and `_access.yaml` excludes it for every caller. This change promises that a restricted answer never tells whether a hidden page exists, so both must give the answer that an absent page gives.

The reviews of this change found the same fault more than once, each time in another place: a function asked the policy and forgot `_access.yaml`. Each repair added the question at the place that the review named. The next review then found the next place. The tests hid the pages with a rule only, so none of them could fail for an excluded page.

## Goals and non-goals

The goal is that for a restricted caller an excluded page is a withheld page, decided where withholding is decided, so that no reader or door has to remember it. The tests must hold for both ways to hide a page.

Two things are not part of it:

- **What the owner reads.** An owner's answer can still name an excluded page.
- **The owner's writes** in a protected folder.

## Decisions

### D1. The exclusion is judged where withholding is decided

| Decision | Function | Who builds on it |
| --- | --- | --- |
| Is this page withheld from the caller? | `release_walk_filter`, for a restricted caller only | `restricted_release_filter`, `visible_page_filter`, `write_target_withheld`, and so every listing, name, title, count of links, timeline and write door |
| Which stored pages does the caller see? | `page_cut` in `vault_store/read.py`, for a restricted caller only | each reader that takes a set of paths instead of a decision for each page |
| Does a visible page answer this reference in a text? | `_permits` of the reference gate | the marked text of every answer |
| May a hit name this successor? | `_refused_successors` | search results |

The first two are one rule in two forms, a decision for each path and a set, and must agree. The last two have their own check because they do not go through the filter in every case: the gate decides a collection's file from its path, and a search decides its hits before the filter exists.

An earlier draft put the check into the doors and readers one by one. Tests that hide a page by exclusion then found the next place without it, the history of a page, which follows a link with `restricted_release_filter`. About sixty places use that filter.

One check in the dispatcher, over the finished answer, was rejected. A title, a count and an error code no longer show which page they came from.

### D2. The answer is the one that a withheld page already gives

Every reader and door already answers for a withheld page like for an absent one, and this change tests that. An excluded page takes the same path, so it needs no answer of its own.

### D3. No verdict survives a change of `_access.yaml`

Verdicts are kept between requests under a key that names all that they depend on besides the page. The key now also names the state of `_access.yaml` when it excludes something. A verdict for an excluded path is never kept, because the page does not decide it. The digest of a page cut names its paths, so a cut without the excluded pages gets a key of its own.

### D4. The exclusion is asked early and costs nothing without a rule

It compares strings, from one read of `_access.yaml` for each filter, cut or gate, before the page is read. A vault that excludes nothing keeps its keys, its cuts and its cost.

### D5. Every test of this change runs for both ways to hide a page

The tests build the same vault with and without the hidden pages and compare the answers. A fixture now runs each of them twice: once with a rule that withholds the folder, and once with `_access.yaml` that excludes it. A new read, door or argument that is added to those lists is then tested for both, on a vault of files and on a vault with a store.

### D6. The gate asks only when it judges references

`judges_view()` says whether the gate marks references for this request, and the exclusion is asked under exactly that condition. Without it, a vault whose rules were removed but that remembers a deletion judged some references and not others.

## Risks

- **The filter and the cut disagree.** Both take the exclusion from `access.indexable_filter`, and the double tests on a vault with a store use both.
- **A place that decides about a page with neither of them.** D5 finds it only when a test asks that place.
- **A second engine answers some reads.** It serves the owner alone and hands every other caller to this code.
- **A caller that relied on seeing an excluded path** loses it. That is the purpose.

Undo: revert the change. Nothing is stored that an older version reads wrongly: the kept verdicts get other keys.
