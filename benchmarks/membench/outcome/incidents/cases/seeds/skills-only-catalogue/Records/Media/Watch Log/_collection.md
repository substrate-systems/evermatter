---
type: collection
exomem_id: 0182d8de-b1a2-54ba-abc8-2e3130391a99
title: Watch Log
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
  - entry
  fields:
    entry:
      type: string
      required: true
    kind:
      type: string
    rating:
      type: string
    watched_on:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: dec5a2c178a6428681566138}
---

