---
type: collection
exomem_id: 1be0e406-0a74-5c75-ae37-26df9498c82c
title: Vet Visits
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
  - visit_on
  fields:
    visit_on:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 188682b214734903a9d2b9dc}
---

