---
type: collection
exomem_id: ed60ccd5-88ba-567f-bc7a-efe96b65fe3e
title: Dentist Visits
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
record_audit: {version: 1, head: 988a12f1da6a4151a9271e1a}
---

