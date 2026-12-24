# Proposal

## Why

A pointer write admits a changed link only when its old and new forms name one page. The requirement does not say in whose view. A page that the caller may not see can hold the name too, and then the answer for the owner differs from the answer for the caller. A decision in the owner's view would tell the caller, by a refusal or a link left dead, that the withheld page exists.

## What Changes

- The requirement gains one scenario: the caller's view decides whether two links name one page.

The code already does this, so the change states the rule and alters no behaviour.

## Capabilities

### Modified Capabilities

- `command-surface`: the rule for the pointer spans of append-only pages names the view that decides.

## Impact

- The specification only. The tests are in `tests/test_move_follows_links_in_other_letter_case.py`.
