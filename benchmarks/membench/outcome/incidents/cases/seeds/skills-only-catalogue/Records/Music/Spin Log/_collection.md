---
type: collection
exomem_id: 998bab8b-4ffa-5d92-ab6a-9c6bacedda0a
title: Spin Log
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
  - ref
  fields:
    ref:
      type: string
      required: true
    class:
      type: enum
      enum:
      - artist
      - album
      - track
      - playlist
      required: true
    name:
      type: string
    performer:
      type: string
    verdict:
      type: enum
      enum:
      - adored
      - decent
      - middling
      - dire
    note:
      type: string
    heard_on:
      type: string
    setting:
      type: string
claims: {}
record_audit: {version: 1, head: 55a6dbbd15294ddcaf5b7600}
---

