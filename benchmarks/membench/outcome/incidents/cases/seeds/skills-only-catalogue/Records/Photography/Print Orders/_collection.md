---
type: collection
exomem_id: 7a0e947a-5a70-5219-9140-722fc3a56ba2
title: Print Orders
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: orders
  format_version: 1
item_schema:
  natural_key:
  - order
  fields:
    order:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: ff0b1444a8514a2a9cb01941}
---

