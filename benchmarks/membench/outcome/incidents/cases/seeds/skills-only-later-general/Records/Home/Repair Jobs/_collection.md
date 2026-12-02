---
type: collection
exomem_id: b0470a7c-0528-5a3f-8f99-19eb5e5caa30
title: Repair Jobs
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
    room:
      type: string
    status:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 141bafcaa4ad4559a051df41}
---

