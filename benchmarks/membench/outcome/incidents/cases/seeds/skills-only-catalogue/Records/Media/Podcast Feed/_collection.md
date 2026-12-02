---
type: collection
exomem_id: e9d70cdc-98e0-57e8-82c9-da0f76a23a0f
title: Podcast Feed
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: shows
  format_version: 1
item_schema:
  natural_key:
  - show
  fields:
    show:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 2afcbac75eef4e51bc80725f}
---

