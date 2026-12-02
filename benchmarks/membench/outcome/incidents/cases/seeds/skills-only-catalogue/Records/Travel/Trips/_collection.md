---
type: collection
exomem_id: c56238a0-4f61-530a-8bdb-e5bc49dc1f66
title: Trips
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: trips
  format_version: 1
item_schema:
  natural_key:
  - trip
  fields:
    trip:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: d790ca2c1a2c48c0b9ec5898}
---

