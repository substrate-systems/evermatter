---
type: collection
exomem_id: f8b92118-4407-55df-a8e7-50eb2f3e9645
title: Game Log
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: games
  format_version: 1
item_schema:
  natural_key:
  - played_on
  fields:
    played_on:
      type: string
      required: true
    opponent:
      type: string
    result:
      type: string
    takeaways:
      type: string
claims: {}
record_audit: {version: 1, head: 16988299c00040caaa0633b6}
---

