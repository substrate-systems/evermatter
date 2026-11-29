---
type: collection
exomem_id: 3e77f980-9b83-59f6-8309-38b03da08499
title: Performance Reviews
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: reviews
  format_version: 1
item_schema:
  natural_key:
  - review_on
  fields:
    review_on:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 79d1fe480b2b4ea4996d904b}
---

