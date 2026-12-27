# Design

## Context

`retract_record` takes one row out of current state. Its transaction writes one `retract` effect, and the row's versions stay. The audit chain hashes the effect's key, retracted version and payload hash (`history._retract_material`). `audit_effects.source_ref` is empty for a retraction.

`restructure` moves a row by retracting it under the old key and inserting it under the new one, in one transaction.

## Decisions

### 1. The replacement belongs to the retraction, not to the row

`replaced_by` is stored on the `retract` effect, in `source_ref`, as the replacing row's id. It is a fact about one removal. A row that comes back into current state is no longer replaced, and its history still shows that it was.

A field on the row itself was rejected: each list would need the field, a query would have to know about it, and a removed row is in no query. A free-text reason is what exists today, and no program can follow it.

### 2. The chain covers it

When the effect names a replacement, the effect's hashed material gains `replaced_by`. Without one, the material is what it is today, so every existing chain verifies unchanged.

A release that does not know the key would report such a chain as damaged. The change therefore ships in the first release that carries store step 26. Earlier releases refuse a store at that step, so none of them reads such a chain. If `let-agents-manage-structure` ships first, this change needs its own store step instead.

### 3. What a removal checks

`replaced_by` SHALL be a current row of the same collection and not the removed row. A row of another collection is refused: moving rows between lists is what `merge_into` does, with its own checks. A retraction already requires that the caller can read the whole collection, so the refusal of an unknown id reveals nothing new.

The two rows are not compared, and unequal values do not refuse the removal. The reply lists the fields that only the removed row holds a value for, so the agent can carry one over with `edit_record`. The removed row keeps its values in history either way.

### 4. Following a removed id

A call by the id of a removed row is refused today as `RECORD_NOT_FOUND`. With a replacement, a caller who can read the whole collection gets the same code, and the details carry `replaced_by`: the id of the current row at the end of the chain. The caller repeats the call with it. An edit is not redirected by itself, because the caller has not seen the row it would change. Any other caller gets today's refusal unchanged.

The chain is followed for at most 16 steps. A loop, a longer chain, or an end that was itself removed without a replacement gives today's refusal. A loop can arise only when a removed row comes back and is then removed in favour of a row that it had replaced.

### 5. Moves record it themselves

A rekey, a split and a merge know the new row of each row they take out. They write it as the replacement. In a merge or a split the new row is in another collection, so the stored id is a full row id and the check of decision 3 applies only to a caller's own `replaced_by`. An undo brings the old rows back, which ends the replacement by decision 1.

A caller who cannot read the other collection gets today's refusal, without a word that a replacement exists.

### 6. Links to a removed row

The reply counts the current rows that link to the removed row and names up to ten, when the caller can read them. Links are not rewritten: a link by a key is the referring row's own value, and rewriting it changes what a user may have written. The report of links that lead nowhere names the replacement beside such a link, so an agent can repair it in one edit.

### 7. A removed duplicate that is saved again

A save with the removed row's natural key brings that row back, as today, and the reply says which row had replaced it. A refusal was rejected. It would block a real second thing that shares the key, and the agent would have to find a way around it while the user's fact waits.

## Risks

- **A wrong replacement.** An agent can name the wrong row. Saving the removed row again undoes the removal, and history keeps both facts.
- **An import repeats the duplicate.** The row comes back, and only the reply says so. This is today's behaviour with one more sentence. A list whose imports do this needs a key that both sources share.
- **Little use.** Duplicates are rare. The change is small, and its second use, a moved row found by its old id, serves every change of key.

## Migration

None. Existing retractions have no replacement and none is guessed.
