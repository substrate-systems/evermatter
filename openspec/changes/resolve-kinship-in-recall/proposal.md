# Resolve the owner's relatives in recall

## Why

A person entity can declare how it relates to the vault owner, for example `relationship: mother`. Recall never reads that field, and no registry knows that "mother", "mom" and "ema" name the same role. So a turn such as "my mother caught a cold on her trip" resolves nobody. With nothing resolved, recall falls back to a slow retrieval carry. That carry can spend most of the request budget before the answer-bearing context about the person arrives.

## What Changes

- **A `relationship-roles` registry.** A new vocabulary registry maps role keys to their labels, including inflected forms. A core pack ships common roles. A vault overlay adds or changes them.
- **Exact mapping.** An entity's `relationship` value maps to a role only when the whole value equals a role key or label. Audit reports each unmapped value once, as a dismissible attention item.
- **Owner markers.** The activation conventions gain a flat list of owner markers ("my", "minu", "mu"). The list ships as a seed, and a vault can extend it.
- **Owner-only role phrases.** For the owner principal only, recall treats "owner marker + role label" as a spelled name of each entity that holds the role. It uses the existing exact-alias path, so phrases, spans and every naming path work as they do for names. With exactly one holder, that entity resolves. Several holders stay partial on the role alone, so the turn's other subjects survive.
- **Roles are read on each request.** The index stores only each entity's folded relationship value, so overlay edits take effect without a rebuild.

## Capabilities

### New Capabilities

- `relationship-role-registry`: the registry of relationship roles and their labels.

### Modified Capabilities

- `context-activation`: owner-marked role phrases name the entity that holds the role.

## Impact

- **Recall.** Recall resolves turns about the owner's relatives. The activation index stores a relationship value per entity, so its version changes and it rebuilds once.
- **Audit.** Audit reports unmapped relationship values.
- **Reply.** The reply shape and the tool surface do not change.
- **Remote connectors.** On a remote connector, the rule needs the host's owner binding (`EXOMEM_OWNER_OAUTH_SUBJECT`).
