---
type: collection
exomem_id: 2955336a-8e9e-591e-8ed6-f3374bd328fd
title: Subscriptions
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: entries
  format_version: 1
item_schema:
  natural_key:
  - service
  fields:
    service:
      type: string
      required: true
    plan:
      type: string
    renews_on:
      type: string
    cost:
      type: string
    notes:
      type: string
claims: {}
record_audit: {version: 1, head: 21c20abb3dd44253b9e3345b}
---

