# Proposal

## Why

Two gaps leave an agent guessing which category words to use:

1. When a search by category finds little, the agent gets nothing back to go on. It has to guess the word the owner used. A search for `goal` finds nothing when the vault uses `aim` and `shop_goal`.
2. The save tools do not list the shipped categories or say when a line needs two. A real-model check of the several-categories change saw the model pick one category where the statement needed two. That text was written on another branch (`feat/units-subjects-and-time`, commit `6168c179b7`) and has not shipped.

## What Changes

- **A short category search names near categories.** When a search through `options.categories` finds fewer than three matches, the reply names up to five categories that statements in the vault carry, with a count and a reason for each.
  - A category is near by close spelling ("spelled like goal") or by use ("often used").
  - Each count falls within the request's own filters and scope, so a project-scoped search never promises lines it cannot return.
  - The rules are fixed and use no model, so the Rust port can match the reply byte for byte.
  - Ties between categories join as the first source if the tie change ships (`relate-signals-and-widen-search`).
- **The save tools list the categories.** `add_observation` and `edit_note` describe `category` with the text from commit `6168c179b7` (`_CATEGORY_HELP` in `public_tools.py`). The text lists the shipped categories and says when a statement needs two.
- **Real-model proof.** This change reruns the two-category capture cases on a real model. It also checks that an agent given `near_categories` searches again with one of them. Both runs start failure-first, against the base commit.

## Constraints

- Until 1 January the reply shapes are frozen. This change merges after 1 January, in the programme's one pull request. Two replies change on purpose, both served by Python today, each with a parity case: the short category search, and the tool surface through the save tool text (design D4).
- No new stored rows, schema numbers or parsers. No category word is registered in the vault.
- No vocabulary list in code (C6). The near rules branch on no category key (C4).
- Rust facts in `design.md` rest on the programme's brief and are unverified in this repository.

## Capabilities

### Modified Capabilities

- `semantic-unit-retrieval`: the near categories of a short category search.
- `portable-category-authoring`: the save tools list the shipped categories and when to use two.

## Impact

- Code:
  - `vocabulary/usage.py`: `categories()` gains a mode that keeps unregistered keys.
  - `find.py`, `unit_listing.py` and `commands.py`: the near step and its first-line text.
  - `public_tools.py`: the save tool text.
  - The tool surface contract and the plugin and skill packages, regenerated.
- Load: one read of the categories in use, cached per store revision. Then one scoped count over at most 64 candidate categories, on short category searches only and within the request's time budget.
- Size: about 2 agent days. The near step and its tests take about one. The real-model proof takes about half a day. The text takeover, parity fixtures and gates take the rest.
