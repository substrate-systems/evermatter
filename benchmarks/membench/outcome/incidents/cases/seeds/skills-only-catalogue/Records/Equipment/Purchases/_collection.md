---
type: collection
exomem_id: 8198e575-a644-58e4-b4ae-65545fb9f7e5
title: Purchases
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: items
  format_version: 1
item_schema:
  natural_key:
  - item
  fields:
    item:
      type: string
      required: true
    bought_on:
      type: string
    price:
      type: string
    shop:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: bd5c1d09af40484f89ba2926}
---

