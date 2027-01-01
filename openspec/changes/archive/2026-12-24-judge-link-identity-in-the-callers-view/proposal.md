# Proposal

## Why

A pointer write admits a changed link only when its old and new forms name one page. The requirement does not say in whose view. A page that the caller may not see can hold the name too, and then the answer for the owner differs from the answer for the caller. The owner's view was rejected, because an answer to a caller must not depend on a page withheld from them.

## What Changes

- The requirement gains one scenario: the caller's view decides whether two links name one page.

## Capabilities

### Modified Capabilities

- `command-surface`: the rule for the pointer spans of append-only pages names the view that decides.

## Impact

- `pointer_write.py`, `move_file.py`, `repoint_links.py` and the specification. The tests are in `tests/test_move_follows_links_in_other_letter_case.py`.
