---
type: collection
exomem_id: 21261963-a7d9-5cc9-9796-2ec92fc1be76
title: Contractor Quotes
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: quotes
  format_version: 1
item_schema:
  natural_key:
  - job
  fields:
    job:
      type: string
      required: true
    firm:
      type: string
    quote:
      type: string
    got_on:
      type: string
claims: {}
record_audit: {version: 1, head: ba11262a9ff5404cb6e4c899}
---

