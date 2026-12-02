---
type: collection
exomem_id: ffb3f101-0b05-5c9e-9256-efdae32ba437
title: Concert Tickets
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: events
  format_version: 1
item_schema:
  natural_key:
  - event
  fields:
    event:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: f772a034b9b34bbcaccf906c}
---

