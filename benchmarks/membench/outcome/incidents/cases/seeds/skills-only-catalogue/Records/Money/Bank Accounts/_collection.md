---
type: collection
exomem_id: 85915301-84bf-5bf3-bf6a-de64ae0cb7a3
title: Bank Accounts
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: accounts
  format_version: 1
item_schema:
  natural_key:
  - account
  fields:
    account:
      type: string
      required: true
    detail:
      type: string
    when:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 55d823a53a884d31bb7f3f6f}
---

