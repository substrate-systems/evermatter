---
type: collection
exomem_id: e1db3076-8fb5-558b-91c6-70ba95584334
title: Appliance Warranties
semantic_profile: records
collection_version: 1
schema_version: 1
lifecycle: active
storage:
  strategy: markdown-items
  source: items
  format_version: 1
item_schema:
  natural_key:
  - appliance
  fields:
    appliance:
      type: string
      required: true
    bought_on:
      type: string
    warranty_until:
      type: string
    note:
      type: string
claims: {}
record_audit: {version: 1, head: 9760b4da668c4ab99762bbb2}
---

