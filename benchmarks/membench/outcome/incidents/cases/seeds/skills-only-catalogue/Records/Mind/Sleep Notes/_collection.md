---
type: collection
exomem_id: 33ad71c7-c666-5ebe-a43f-7f9bf1c484ca
title: Sleep Notes
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: nights
  format_version: 1
item_schema:
  natural_key:
  - night
  fields:
    night:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 163b5728fdb44e248a1e7b16}
---

