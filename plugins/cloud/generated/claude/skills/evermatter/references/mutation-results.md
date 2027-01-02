# Mutation results and recovery

Read this when a write reply is anything other than a plain save, or when you must name a page that
several pages could match.

## Naming pages

Name a page by its title or by its short `id` wherever a tool takes a page; only `by` of
`supersede_note` refuses a title. A title resolves at
once, even for a page created a second ago. The first part of an `id` names the page and survives
edits and moves; the part after the dot names the version you read.

- When several pages share a title, the refusal lists candidates. Retry with the `id` of the page
  you mean. When the candidates are copies of one page, retry with the `path` of the copy you mean.
- The `id` that a write reply returns names the version that write left. Pass it to guard your next
  `replace_body` on that page. If the page changed since, the refusal carries the current `id`:
  read the page again before you retry. Other edits need no `id`.
- A committed observation write names the unit it wrote or removed. Pass that unit id as the
  `observation` of the next `edit_note` call on it.

## Report only what committed

Report a save when the result confirms it. If the server says the attempt saved nothing, report
that refusal. If a transport failure or a missing receipt hides the outcome, say it is unknown
and follow [Retries and identity](#retries-and-identity).

- Repeat the reply's `user_summary` to the user. It names each page by its title and names the
  store that took the write.
- Do the reply's `next_action` when it has one. Tell the user its `notice`: the change may be
  incomplete, for example because a background update failed.
- Ask for `detail="full"` only when you need the diagnostics. Detail changes the presentation, not
  the write, and a replay with another detail writes nothing.
- Do not read the page again only to confirm a commit. Make one bounded check of the whole outcome,
  and read more only when content, warnings or a missing guard requires it.
- A pending graph or derived update is background work, not a failed write. Continue with
  independent work and recall, and run no maintenance only to clear the label. A query that needs
  current edges may still refuse until they are fresh.
- When a note or Evidence write says that a Records collection should also hold the item, the note
  is saved and the Record is not. Do not report the item filed until the Record call commits.
- A warning that carries a review ref is a corpus advisory. When it does not apply, dismiss it with
  `decide_review_item(review_item="<review ref>", decision="dismiss", why="<why>")`. It returns
  only when its counterpart or the written page's signal changes.
- A compiled-note write may carry a `structure_suggestion`. Answer it as
  [writing](writing.md#answering-a-structure-suggestion) describes.

## Files

A file save reports each file as stored, already stored or failed. Tell the person a file is kept
only when its row says stored or already stored. Bytes the vault already holds are stored once, and
the row names the earlier copy. When a row cannot confirm the file's hash, say the file is kept and
its digest is unconfirmed; never say it matched.

A saved PDF Source carries an `identity` finding about the DOIs it shows. It never proves that the
document is the work its title names. Compare its opening text with the work the person asked for.
On a conflict or no DOI, follow `next_action`: it is the correction call when this connection may
record one, otherwise it asks you to tell the person which value is wrong. Read the Source's content
hash with `read_page` just before a correction, because processing may have rewritten the page. A
correction keeps the stored original and writes one successor Source.

A media process, retry or reprocess request can finish without changing any content. A settled
request is complete; it does not mean a new extraction exists. Read each item's state and remedy.
Retry only the failed items, in a new request.

## Retries and identity

While the server holds a completed receipt, the same identity and payload replay the first reply
with a top-level `replayed: true`. A reply that defines its own `replayed` field keeps that field.

For most note edits, the server derives the identity from the call. It keeps the completed receipt
for 10 minutes on the server replica that handled the call. Outside that window, or on another
replica, an identical append can write the same line again.

1. When a call-level warming or busy error says nothing committed, wait for its `retry` hint. Then
   retry with the same identity and the same payload.
2. When a batch stored some files and failed others, the batch is settled. Repeating it replays the
   same outcome. Retry only the failed files in a new call, under a new identity.
3. When the acknowledgement is pending, the commit is uncertain or the reply is lost, repeat the
   identical call only if it is still within its replay window and can reach the original receipt.
   Otherwise read the page, row or Source first. Wait if the original write is still pending.
   Once it has settled, write only what is missing.
4. When a stale-page refusal answers your retry, your own earlier write may have changed the page.
   Read the page before you edit it again.

A read refused because the collection store is busy committed nothing; retry it later.

### Queued writes

A save can come back queued and not committed, when memory was busy. The service holds it and
applies it in arrival order. Tell the user it is queued, never that it is saved, and do not resend
it. Read its outcome later with
`inspect_memory(operation="review.queued_write", arguments={"ref": "<queued write ref>"})`. It ends
applied, or failed with its refusal and the original arguments to correct and send again.

## Refusals

On MCP, an expected refusal arrives as normal tool content with an `error`, not as a transport
failure. Its `message` says what was refused and what happened to the data; `retry.after_s` says
when to try again. Report that outcome as the message states it.

Follow the steps in `message` before applying `retry`. For a stale-page refusal, read the page
and check whether the earlier edit already landed. If the change is present, skip the retry.
When you still need the retry, merge its `arguments` into the arguments you sent for the same tool.
`null` clears a value. Supply any value in angle brackets. For another tool, `retry` is the whole
call. Wait `after_s` seconds when provided. With no `retry`, follow the fix in `message`.

### Relations on a write

Name a specific relation on every new edge. A new generic edge is refused for every pair of pages,
and the write commits nothing. Choose one of the listed candidates, best first. When none fits,
propose one with `schema.propose_relation` and save it with `schema.save_relations`
([vocabulary](vocabulary.md)). When no relation fits, keep the link in prose in the body.
A prose link to a page counts for connectivity. A link to a Records collection needs a typed relation
to count. Between two entities, leave out the edge when nothing says how they relate and tell the user.
Naming an entity in prose with a wikilink stays fine. A new plain-link edge (`- links_to [[Page]]`
or a `related:` entry) is refused with `PLAIN_LINK_REFUSED` between any two pages, and between two
entities with `UNTYPED_ENTITY_RELATION_REFUSED`. Both refusals list the candidates and no plain link.
A weak relation (`knows`, or `mentions`: this page mentions that one) is refused with
`FALLBACK_RELATION_NEEDS_REVIEW` until you preview the same write and send the preview's
`review_token` as `review`. A token from another write is refused. A vault relation needs this
review when it declares `fallback`. `manage_memory` operations `files.create` (also
with `overwrite`) and `files.append`, and `supersede_note` take no review: add the weak
relation afterwards through `edit_note`.
`create_entity` saves the entity without each generic, plain or weak edge that this section refuses.
Its `user_summary` says which links it left out. Its `next_action` names the `edit_note` call that
adds each one, with the listed relations. Tell the user, and add the relation the evidence states.
An edge a page already carried is not judged again.

A page needs no link to save. A page that shares its subject with an existing page is related: name
the relation, or link that page in prose in the body, in the same call. A page without a link saves
with one warning and waits in the `unlinked` queue (`list_review_items(queue="unlinked")`), and the
reply holds `not_linked_yet`. Its next step is optional: when the text names a related page, edit the
saved page and add the link. Do not send the page again, and do not ask the person which pages
relate. `unlinked_reason` is optional too: it records why no link applies.

When a write lists `undeclared_referents`, each name is a link to nothing.

When `proactive_capture` is `silent`: Resolve each name before you create its Entity; create it when the identity is stable and central to this text or recurring, and otherwise leave the name open.
When it is `advisory`: Resolve each name first. If the identity is stable and central to this text or recurring, offer the save in one line and stop. Otherwise leave the name open.
When it is `off`, leave the name open unless the person asks. A subject that the person lowered takes the lower value.

An open name stays, so a later mention can still offer it; dismissing a name with
`decide_review_item` mutes it for every page, so dismiss only a name that is no identity.

### Held Record candidates

A refused Record append or update is held rather than lost. Fix the fields the message names and
resume with its `retry`, which carries the `held` reference, or discard it with `records.discard`.
Never loop on the same refusal, and never preserve diagnostic breadcrumbs as Evidence.
