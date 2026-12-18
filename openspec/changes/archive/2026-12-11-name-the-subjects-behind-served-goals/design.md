# Design

## Context

`domain_profiles` touches two sets of domains: those whose profile page clears a selection floor for the turn, and the working subject's domains (`vocabulary_topics.working_subjects`). The working subject comes from `repository` and `workspace`. When neither selection reading could run and profile pages existed, the block was `unavailable` whatever the request named. The block never said which project it served.

## Goals / Non-Goals

Goals: the reply says which subject it served and how; a known subject's goals are not lost to an unrun selection.

Non-goals: no change to the hook, the bindings, the selection floors or the resolver; no subject in the continuity token; no tool-text or server-instruction change.

## Decisions

### 1. Each profile entry names its project

`compile_block` receives the request's working subjects, each with its label, how it was found and its resolved domains. A served or omitted entry gets `subjects`, a list of `{label, how}`, when its domain is in `Reading.subjects`, the capped set of subject domains that the request touched. `how` is `repository`, `workspace` or `folder`. The label is the last segment of the project's registered folder, or its key.

An entry the turn picked on its own, or an ancestor, carries no key. A block-level list was rejected: it said "this project" for a block whose profiles the turn had selected on its own. Only an entry the caller sees exists, so a hidden profile leaves no trace that its project exists. The names are written before the block is pinned, so the released block keeps them.

### 2. A known subject survives an unrun selection

When profile pages exist, the turn is not empty, and neither reading could run, the block serves the working subject's domains with `selection: none`. It is `unavailable` only when no working subject's domain has a profile page the caller sees. A request that the budget gate stops before the profiles stage keeps that gate's `unavailable`.

### 3. The reply says the turn was not read

Serving the subject's goals hides that the turn's own topics were never checked. The recall summary adds a limit when the full block is `ready` with `selection: none` for a non-empty turn. It reads the block before compaction, so an `unchanged` profile, which compaction drops, still carries the limit. An empty turn selects nothing by design and adds none.

## Risks / Trade-offs

- A real-model evaluation found that naming a project by a word in the turn and reading MCP roots served false subjects or went unused, and that agents did not use an absolute folder path in `workspace`, so none of the three ships. The pre-existing match of a working-folder key that a project lists stays, and gives `how: folder`.
- Serving a subject's goals when no reading ran trades a clear `unavailable` for goals that may not fit the turn. The limit line in the reply is the mitigation: it says the topics were not checked.
- A local service reads no file for this change; the folder match is on the key the hook sends.
