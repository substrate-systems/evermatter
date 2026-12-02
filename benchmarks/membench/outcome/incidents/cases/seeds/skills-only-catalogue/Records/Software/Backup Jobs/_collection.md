---
type: collection
exomem_id: 6aecb62f-f33c-5c99-a27e-bb6bb5b50f96
title: Backup Jobs
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: jobs
  format_version: 1
item_schema:
  natural_key:
  - job
  fields:
    job:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 66a59225dcf94c8a8760ff08}
---

