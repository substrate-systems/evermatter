# Proposal

## Why

A note named with full-width brackets could not take an edit or an observation, and one such file broke its folder's listing.
The fix for that makes a new title-derived file name NFKC-stable.
The free-name check still compared NFC keys, so a second save of a full-width title wrote `検索の失敗(再現).md` beside an older `検索の失敗（再現）.md`.
Two names with one NFKC form in a folder make every door answer `AMBIGUOUS_PATH` for both notes.

## What Changes

- The title-derived file name is normalised to NFKC, not NFC. The stored title is unchanged.
- The free-name check compares names by their NFKC fold, so a name that NFKC folds onto a taken one takes the collision number.
- The check on a live page's title keeps its NFC key: bare links resolve by that key, and a new stem is NFKC, so it cannot take a link that a differently spelled title already holds.

## Impact

`vault-file-naming`: the "Filesystem-Safe Title Names" and "Case-Insensitive Collision Detection" requirements.
Existing files are not renamed.
