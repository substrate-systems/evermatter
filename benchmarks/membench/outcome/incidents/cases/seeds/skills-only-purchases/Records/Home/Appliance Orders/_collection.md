---
type: collection
exomem_id: 7d4e2a10-9b31-4f62-8c55-1a2b3c4d5e6f
title: Appliance Orders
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
  - item
  fields:
    item:
      type: string
      required: true
    status:
      type: enum
      enum:
      - ordered
      - owned
      required: true
    ordered_on:
      type: date
    price_paid:
      type: string
    retailer:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: b12dd39be0984db18cc47892}
---

Bigger household and equipment buys, owned or on order, so a sale audit never recommends something already bought.