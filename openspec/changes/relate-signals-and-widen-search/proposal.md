# Proposal

## Why

A unit carries one or more open categories: `goal`, `requirement`, a vault's own `aim` or `menu_direction`. A search can ask for several categories exactly, and it lists every match with a total and further pages. Categories do not know that they are related. A bakery owner who asks for "all goals for the new shop" gets the `goal` lines and misses the lines filed under `aim` or `menu_direction`.

An alias would fix the miss and break exact search, which must stay. What could help is a tie between categories that a search follows only when asked, saying why it brought each extra line. Whether such ties add more right lines than wrong ones is not known. The two wide lists tried so far did not. So this change measures first and builds only if the measurement passes.

## What Changes

- **The proof comes first.** About 50 questions with their right lines marked run read-only against a real vault. Each question gets exact, widened and plain search.
  - The widened run is today's union search over several categories. The harness computes the expansion and the tiers itself, with no new code.
  - A tie passes only if it adds more right lines than wrong ones. Shipped ties are judged on core keys only. Ties for the owner's overlay are judged on that vault's words.
- **Gate.** The rest is built only if the proof passes:
  - **Two tie kinds**, shipped as registry entries with closed `direction` and `reach`. `kind_of` is followed from narrower to broader, to any depth, safely through cycles. `related` is symmetric and followed one step. A vault defines no tie kinds of its own.
  - **Ties in their own registry**, `category-ties`: an empty shipped pack plus the overlay `_Schema/category-ties.yaml`, as domain ties have. A tie's identity is its kind and its two categories, so a duplicate or a mirrored `related` tie is refused.
  - **Ties are read at search time.** Nothing stored changes, and no category is registered.
  - **An opt-in `widen_categories` option.** The search stays one search. Exact hits come first, then related hits, each with its reason. The complete list, `total`, paging and `more` stay, and the reply counts each tier.
  - **Near categories.** When the near-categories change has shipped, a tie becomes the first source of near categories.

## Constraints

- Exact stays the default. `widen_categories: false` is the same request as leaving it out.
- Until 1 January reply shapes are frozen. This change merges after 1 January, in the programme's one pull request. Every reply it changes carries `widen_categories: true`, except the registry inventory and a short search with a tie entry (design D12).
- No new stored rows, schema numbers or parsers. No category word is registered in the vault.
- Code branches only on `direction` and `reach` (C4). No word lists in code (C6).
- Rust facts in `design.md` rest on the programme's brief and are unverified in this repository.
- The near categories of a short search and the category limit are separate changes: `name-near-categories-and-list-signals` and `raise-the-category-limit`.

## Capabilities

### Modified Capabilities

- `vocabulary-promotion`: the tie registries, tie identity, the closed tie attributes, and that a tie re-reads no page and registers no category.
- `semantic-unit-retrieval`: exact as the default, the widened search, its tiers, reasons and complete list, and ties as the first near source.

## Impact

- Proof: a private harness and private questions. The repository receives only the decision.
- Code, only after the gate: a `category_ties` module beside `vocabulary_topics.py`, two packs, `find.py`, `unit_listing.py`, `commands.py` and `public_tools.py`.
- Size: about one agent day for the proof. If the gate passes, about three more for groups 2 and 3.
