# Proposal

## Why

A unit carries one or more open categories: `goal`, `requirement`, a vault's own `aim` or `menu_direction`. A search can ask for several categories exactly, and it lists every match with a total and further pages. Categories do not know that they are related. A bakery owner who asks for "all goals for the new shop" gets the `goal` lines and misses the lines filed under `aim` or `menu_direction`.

An alias would fix the miss and break exact search, which must stay. What helps is a tie between categories that a search follows only when asked, saying why it brought each extra line. A tie can also add wrong lines. So every tie is proposed with the lines it would add, and counts only after review and a test.

## What Changes

- **Two tie kinds**, shipped as registry entries with closed `direction` and `reach`.
  - `kind_of` is followed from narrower to broader, to any depth, safely through cycles. `related` is symmetric and followed one step.
  - A vault defines no tie kinds of its own.
- **Ties come only from the vault.** The shipped tie pack is always empty. A vault keeps its ties in `_Schema/category-ties.yaml`.
  - A tie's identity is its kind and its two categories, so a duplicate or a mirrored `related` tie is refused.
  - Ties are read at search time. Nothing stored changes, and no category is registered.
- **An agent proposes a tie with the lines it would add.**
  - A proposed tie shows how many lines it would add, and the first ten of them. No search follows it.
  - It becomes accepted only through the owner's save, with its test-1 result as the reason.
  - It stays only if it adds more right lines than wrong ones.
- **An opt-in `widen_categories` option.**
  - The search stays one search. Exact hits come first, then related hits from accepted ties, each with its reason.
  - The complete list, `total`, paging and `more` stay, and the reply counts each tier.
  - Once the near-categories change has shipped, an accepted tie is the first source of near categories.
- **Test 1 decides each tie.** It runs in the day before the merge.
  - It uses a frozen copy of the vault, the hard cases and ten realistic tasks.
  - It has four arms: exact search, the complete list, the complete list plus ties, and file search with five searches allowed.
  - Its pass rules are: 90% of the right lines found, 80% of returned lines right, exact search with no miss and no extra, every total correct, and the list finding 15 points more than file search.
  - An agent marks about 20 questions and the owner checks 10.
  - Widened search is built whatever test 1 finds. If test 1 is late, the change merges with no accepted tie.

## Constraints

- Exact stays the default. `widen_categories: false` is the same request as leaving it out.
- Until 1 January reply shapes are frozen. This change merges after 1 January, in the programme's one pull request. Every reply it changes carries `widen_categories: true`, a tie save or inspect, or a short search with a tie entry. The one exception is the registry inventory (design D13).
- No new stored rows, schema numbers or parsers. No category word is registered in the vault.
- Code branches only on registry-declared closed attributes (C4). No word lists in code (C6).
- Any metered run of test 1 names its cost first. Agent runs and marking on the subscription are not metered.
- Rust facts in `design.md` rest on the programme's brief and are unverified in this repository.
- Separate changes: the near categories and the list of categories in use (`name-near-categories-and-list-signals`), the category limit (`raise-the-category-limit`), and the next page of a text search with no unit filter.

## Capabilities

### Modified Capabilities

- `vocabulary-promotion`: the tie registries, tie identity, the closed tie attributes, the proposal and acceptance of a tie, and that a tie re-reads no page and registers no category.
- `semantic-unit-retrieval`: exact as the default, the widened search over accepted ties, its tiers, reasons and complete list, and ties as the first near source.

## Impact

- Code: a `category_ties` module beside `vocabulary_topics.py`, two packs, `find.py`, `unit_listing.py`, `commands.py` and `public_tools.py`.
- Test 1: a private harness, questions and marks. The repository receives only the decision.
- Size: about four and a half agent days. That is three and a half for the build and one for test 1. The owner's ten checks are not counted.
