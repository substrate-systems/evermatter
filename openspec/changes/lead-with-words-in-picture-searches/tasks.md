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

- [x] 3.1 Put the change behind `EVERMATTER_SEARCH_PICTURE_WORDS`, off by default, and show that every reply with the setting off is the one without this change.
- [ ] 3.2 Pass the independent review and merge the switched-off Python side.

## 4. Switching on, a later delivery

- [ ] 4.1 Port the rule to the native engine and run the same cases there, where that engine serves searches.
- [ ] 4.2 Until then, make every engine that serves searches read the setting and hand a search restricted to pictures to Python while it is on. Prove it with a test that sends one search through each engine. Do this before the setting is on in any service where such an engine serves searches.
- [ ] 4.3 Add to the guidance for agents: to find a picture by the words written on it, search with only those words. Every word of the query must stand on the picture, so an added word such as "sign" or "photo" leaves the order as it was.
- [ ] 4.4 Check with the queries that agents really send, with that guidance and without it, how often the picture with the words comes first. The pass mark is set here, before any measurement: over at least 20 queries, the picture comes first in at least nine of ten with the guidance, and without it in no fewer than with the setting off.
- [ ] 4.5 Measure the time that the rule adds to a picture search on a large library. Set the limit before the measurement.
- [ ] 4.6 Change the default of `EVERMATTER_SEARCH_PICTURE_WORDS` to `on` and remove the earlier sort of the picture lane. Then release and check the installed service.
- [ ] 4.7 Add the user note, titled "Words in your pictures come first": "When you search only your pictures or videos for a word written in one of them, that one now comes first, and photos that show what you describe stay close behind."
- [ ] 4.8 Synchronise the requirements and archive the change.
