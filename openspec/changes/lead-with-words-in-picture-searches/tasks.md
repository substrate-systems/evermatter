## 1. Rule

- [x] 1.1 Split text into whole words as the BM25 lane does, before stemming.
- [x] 1.2 Read a picture's own text from its stored row, and its readings from a bounded number of pages.
- [x] 1.3 Take turns between the pictures that hold the words and the others, before hits are built and after a rerank.
- [x] 1.4 Name the pictures that hold the words in an explained search.
- [x] 1.5 Keep the pool of a rerank as it was and add the page that the turns alone would show.
- [x] 1.6 Rank equal similarities by path.
- [x] 1.7 Join a run that wraps in a script without spaces, and leave out readings that their reader doubted.
- [x] 1.8 Bound the pages that are checked, so that the walk ends at the last picture that holds the words.

- [x] 1.9 Give the second turn to the next picture of the input, whatever its kind.
- [x] 1.10 Decide release before the turns, so that a withheld page neither counts nor takes a turn.
- [x] 1.11 Leave the times and labels of a transcript out, and stop the look for the words at the deadline.
- [x] 1.12 Give the pictures that only the turns bring to a rerank first turns alone.

## 2. Proof

- [x] 2.1 Hold the cases as data that every engine can run, and show which of them fail without the rule.
- [x] 2.2 Test a failed BM25 lane, the bounds on scored, checked and opened pages, and the depth of the walk.
- [x] 2.3 Hold a rerank, equal similarities at two library sizes, a wrapped sign, readings on both sides of the floor, and the keyword and vector modes as shared cases.

- [x] 2.4 Test the bounds on both kinds over every short list, withheld pictures and frames in files and in a store, and the deadline.

## 3. Delivery

- [ ] 3.1 Port the rule to the native engine and run the same cases there, in the same pull request. This waits until the native code is on `main`.
- [ ] 3.2 Pass the independent review and merge.
