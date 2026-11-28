# Design

## Context

Selection scores the caller's profile pages and returns the touched domains in rank order. The fitter can visit a parent before a later touched domain because it walks that same order with ancestors interleaved.

Use the context-quality guidance on keeping the most relevant material inside a finite budget. For this block, a profile's own selection is stronger evidence than inheritance from another selected domain. [Effective context engineering for AI agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)

## Goals

For callers with unrestricted source access, keep a directly touched profile in the turn when all direct profiles fit. Keep the same character budget, profile lines, selection scores and omission pointers.

## Decisions

When the existing unrestricted source check passes, give the profile fitter the touched domains first, in selection order. Append their ancestors in the existing order, excluding domains already listed. If selection touched an ancestor directly, keep it at its rank among the direct domains. Apply the existing fitter to that order.

Reuse the fitted block's order for emission. Keep ancestor interleaving when the unrestricted source check fails. Selection can score a whole readable page before release removes a line, so a withheld line must not gain a new way to change fitting order. Keep the separate catalogue order and its retrieval logic at the current contract.

Keep the fitting decision in the private invocation record. The terminal release guard reuses its existing full-source recheck for this decision. If access narrows during the request, the guard declines the reply and its continuation. The caller can retry under the current scope instead of receiving an order influenced by material it just lost access to.

## Cost and verification

The recall load target is 20,000 pages, about 100,000 units and 120,000 edges. The activation p95 allowance is 10%. Ordering runs on the existing domain list with at most eight direct domains. The fitter and terminal guard use the existing source-access check. The change adds no query over vault data and no model call.

Run the same activated turn with a budget that holds both sibling profiles but excludes the parent. Verify the emitted profiles and omission pointer. Repeat the bounded case for a restricted caller and verify the existing interleaved order. Withdraw full-source access after fitting and verify that the terminal route refuses the reply and continuation. Run the existing tests for selection, inheritance, continuity and withheld pages.

## Risks

A parent can move later or return as a pointer in a multi-domain turn. Agents can use the pointer to read the parent when it bears on the answer.
