# Vocabulary

Types, relations, categories, statuses and domains are entries of the memory's own registries, not lists in this
skill. This plugin uses the entries and has no tool that adds or changes one. The person can do it from another app that is connected to this memory, such as Claude.

- A write that names an unknown type, relation or category is refused, and the refusal lists the entries that fit.
  Take the one that says what is meant.
- When none fits, keep the meaning in prose in the body, and tell the person which word is missing.
- `list_review_items(queue="vocabulary")` lists words that wait for a decision. Read one with `read_review_item`. Tell
  the person what it asks, and leave the decision to them in another connected app.

## Relationship roles

A person page's `relationship` value names the person's role relative to the owner of the memory, such as `mother`.
Write the plain word for the role. A value such as `mother-in-law` is not a form of `mother`. Values such as
"colleague" are not family roles, and they stay as written.
