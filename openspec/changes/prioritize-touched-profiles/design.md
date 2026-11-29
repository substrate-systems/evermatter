# Design

## Context

Selection scores the caller's profile pages and returns the touched domains in rank order. The fitter can visit a parent before a later touched domain because it walks that same order with ancestors interleaved.

Use the context-quality guidance on keeping the most relevant material inside a finite budget. For this block, a profile's own selection is stronger evidence than inheritance from another selected domain. [Effective context engineering for AI agents](https://www.anthropic.com/research/effective-context-engineering-for-ai-agents)

## Goals

For callers with unrestricted source access, keep a directly touched profile in the turn when all direct profiles fit. Keep the same character budget, profile lines, selection scores and omission pointers.

## Decisions

When the existing unrestricted source check passes, give the profile fitter the touched domains first, in selection order. Append their ancestors in the existing order, excluding domains already listed. If selection touched an ancestor directly, keep it at its rank among the direct domains. Apply the existing fitter to that order.

Reuse the fitted block's order for emission. Keep ancestor interleaving when the unrestricted source check fails. Selection can score a whole readable page before release removes a line, so a withheld line must not gain a new way to change fitting order. Keep the separate catalogue order and its retrieval logic at the current contract.

Record the fitting decision in the private invocation when it changes the order for a nonempty block. Recheck full-source access at the packet guard and after the dispatcher filters the reply and rechecks collection ownership. If access narrows, withhold the reply, continuation and compiled generation. Record served context and one-time notices only after the final check passes. The caller can retry under the current scope and receive any notice still due. A vocabulary notice claims its delivery only if its starting cursor still matches the current cursor.

Keep the activation's elapsed time and budget measurement at the existing leaf boundary. Log the delivered fields from the released reply. For overlapping upkeep replies, a reply without a notice leaves an already prepared notice eligible for the same session opening. Check and record upkeep delivery under one lock.

## Cost and verification

The recall load target is 20,000 pages, about 100,000 units and 120,000 edges. The activation p95 allowance is 10%. Ordering runs on the existing domain list with at most eight direct domains. The fitter and terminal guard use the existing source-access check. The change adds no query over vault data and no model call.

Run the same activated turn with a budget that holds both sibling profiles but excludes the parent. Verify the emitted profiles and omission pointer. Repeat the bounded case for a restricted caller and verify the existing interleaved order. Withdraw full-source access at each release boundary. Verify the withheld reply carries neither the continuation nor the compiled generation. Verify a retry receives any notice still due and an empty profile block does not veto an unrelated reply. Run the existing profile checks.

## Risks

A parent can move later or return as a pointer in a multi-domain turn. Agents can use the pointer to read the parent when it bears on the answer.
