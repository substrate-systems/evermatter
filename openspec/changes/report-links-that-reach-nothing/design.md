## Context

Collection inspection already resolves declared references by natural key. The link projector resolves page and row links, including links inside arrays and objects.

## Goals / Non-Goals

Give the owner one bounded audit call with confirmed failures and coverage. The audit excludes undeclared text, child table columns, Planning parent and area, and file and derived collection rows. It performs no repairs.

## Decisions

- Use one read session per stored collection, with one retry for busy collections at the end. Record each field as it completes, so a later refusal preserves earlier results.
- Reuse the reference checker, link walker and projector. Batch distinct row keys and borrow the published page index without a cold corpus walk.
- Use the existing query visit bound, aligned with the Records load target of 100,000 rows per collection. Leave time within the request for reporting incomplete coverage.

## Risks / Trade-offs

A capped report can leave work for a later call. A field with mixed coverage can still report confirmed failures. Its separate coverage entry gives a reason without counts.
