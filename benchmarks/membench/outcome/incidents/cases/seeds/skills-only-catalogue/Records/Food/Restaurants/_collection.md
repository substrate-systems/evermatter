---
type: collection
exomem_id: 0b870837-0e94-5f7f-9d69-abb0db0ba19a
title: Restaurants
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: visits
  format_version: 1
item_schema:
  natural_key:
  - visited_on
  fields:
    visited_on:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 1f96f9eacb3445a494de4f09}
---

