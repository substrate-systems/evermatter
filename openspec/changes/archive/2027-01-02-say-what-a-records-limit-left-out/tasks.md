# Tasks

## 1. Implementation

- [x] 1.1 Ask for the published corpus when a flat query's link walk stops at its cap, and refuse for a retry while it is built.
- [x] 1.2 Name the bound and the move into the store when a file collection is full, and let that move read up to the raw bound of the folder walk.
- [x] 1.3 Continue a cut list of drifted item pages from a place in its order.
- [x] 1.4 Say how many unresolved values a cut list left out, and name the row query that reads them.

## 2. Proof

- [x] 2.1 Test that a link filter refused after a capped walk answers after one build, for the owner and for a restricted caller that repeats it.
- [x] 2.2 Test that a collection past the file bound moves into the store and takes a new row, and that a larger folder is refused with its bound.
- [x] 2.3 Test that the `next` calls reach each drifted page once while one is repaired on the way, and that another continuation is refused.
- [x] 2.4 Test that the call in `rest` returns every unresolved value, for a single-valued and for a many-valued reference.
