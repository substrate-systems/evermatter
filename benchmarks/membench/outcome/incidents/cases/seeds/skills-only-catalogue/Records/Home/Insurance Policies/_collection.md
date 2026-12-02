---
type: collection
exomem_id: 57cfeb8f-8644-5720-aac8-cd6df537c52b
title: Insurance Policies
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: policies
  format_version: 1
item_schema:
  natural_key:
  - policy
  fields:
    policy:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 9dc553b4010a47b6bdc50ff5}
---

