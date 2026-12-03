# Design

## Context

The public Planning query's flat path validates the authorised snapshot before it filters rows. A typed saved view can seek a fixed date, but its projection omits the canonical item version. The shared store engine can seek the active-lifecycle and date interval when it chooses a compatible ready index.

## Goals / Non-Goals

Read one current page before answering a plan question. Preserve the authorised body because an item's title may give none of its useful detail. Keep scope explicit so a single collection cannot imply a complete calendar.

This change covers one stored Planning collection at a time. A vault-wide calendar and a client that buffers all model output need separate contracts.

## Decisions

1. Add an explicit bounded option to the Planning query. The option takes absolute date bounds or a stable plan ID. The client resolves relative dates using trusted local clock context. The answering agent decides whether a turn requires the read. [Anthropic's workflow and agent guidance](https://www.anthropic.com/engineering/building-effective-agents)
2. Reuse the store's admitted query and ready projection. Prove the date window's uniform row admission and field scope before seeking. Choose a ready index that proves the page bound when another candidate only supplies the order. The stable identity route admits the named row by collection and plan key.
3. Return the effective scope, current row versions, UTC generation time and derived marker on a compact page without a total or cursor. Obtain versions, lifecycle and authorised body from the same snapshot as the items. Fetch the page metadata in one batch. Use the existing field and body admission rules. Refuse an unavailable field or bounded route before a row scan.
4. Keep Planning status and order as authored. A date-only row can be due on a day. A qualified client uses the current detail before giving the first substantive reply and preserves tentative stops. Treat any later correction as a first-answer failure.
5. Native MCP hooks deliver session context. Direct hooks can also deliver leads from the turn. Hosted clients receive the tool and skill instructions that their surfaces support. Qualify each mode independently. These modes depend on model follow-through.

## Risks / Trade-offs

A file collection or row-varying disclosure may lack a bounded path. The bounded read reports that condition. The ordinary query remains the explicit path when the caller needs a count or another page.

A stored Planning collection can declare a date field before it has a query index. Start with the interval. If it is unavailable, probe the partial collection index that contains only current row keys. Stop at a fixed cap and one sentinel, then refuse before reading any values if the sentinel exists. Otherwise use the admitted date and lifecycle fields to select the page from that complete set.

Use the 100,000-row Records load reference to test the Planning access pattern on synthetic data. Keep the existing warm activation p95 limit of 1,000 ms and the paired Planning query targets in their own measurement scopes. Measure client time to the first substantive reply separately.
