## 1. Index

- [x] 1.1 Add the key rule with a shared table of cases: case, accents, apostrophes, marks, leading stopwords, unspaced text, scripts without capitals, digits, signs, long titles, and a change of the stopwords.
- [x] 1.2 Add the index file with its own states, the count for each value, and a seek by row. Register it with the derived files and the reserved paths. Keep it current with a pass that only the lease holder runs.
- [x] 1.3 Test an upgrade, a downgrade, a changed manifest, the switch off and on again with changes between, a value that a sixth row takes, and a renamed, deleted and restored row.

## 2. Answers

- [x] 2.1 Serve rows found by name in `records`, with the order, the bounds, the check of the current value and the limits of the spec.
- [x] 2.2 Keep the collection's title and its call in a reply without room for the rows, and name the call as the next step.
- [x] 2.3 Answer the unrestricted owner's titles from the index, with order, continuation and recheck, and never word a partial check as an absence.
- [x] 2.4 Let the Rust engine form the same keys and hand over as design 6 says. Test each case through both engines.
- [x] 2.5 Test that a restricted caller's replies do not change.
- [x] 2.6 Let the Rust engine answer a title lookup of the unrestricted owner as design 6 says. Compare both engines in every state of the index.
- [ ] 2.7 Decide by 7 January what a name in a language without capital letters needs, from a count on real messages of that kind. Two cases are known. A short name such as "京都" is found inside "東京都", because text without spaces has no word boundary and no capital to test. "東京都" and "東京 京都" share a key, because the key joins character pairs with the same space as words. Recall tells them apart by their spelling, and the title lookup lists both. A mark for the end of such a run changes stored keys, so it needs a new version of the key rule.
- [x] 2.8 Skip the search for other spellings when exact matches fill the page, checking for at most one other match if needed to decide whether to issue a continuation.
- [x] 2.9 Give the written spelling first claim on the five recall rows even when the turn adds a leading stopword.
- [x] 2.10 Keep the answers from other collections when a matching row or shared-value filter cannot be read or fitted.
- [x] 2.11 Include fully admitted natural-key values in title matches, including lists and objects.
- [x] 2.12 List the rows without the article after those with the whole title, in both engines, and name a collection that could not give its matches with the search that can.

## 3. Proof

- [ ] 3.1 Count the 120 ordinary messages of the word lookup with the finished code. At most 2 may get a row by name. These messages helped to choose the rule, so this proves the finished code and not the rule. Count a second set of 120 messages too, written by someone who does not know the rule, with the same mark. Count apart how often a message gets only the count and the call for a shared title.
- [ ] 3.2 Count stored names in plain questions without a model, on names that were not used to choose the rule: at least 85 of 100 strong names bring their row, and every title lookup of 100 stored titles returns it. Report the share of weak names beside it. Then ask 12 such questions, blind, in a client that has only the public tools, three times each, before and after the change. After it, at least 33 of the 36 must get the row. The clients run on a subscription and cost no metered money.
- [ ] 3.3 Count the hand-overs of the Rust engine and time them over MCP and REST. Measure the first pass, one save and the file size at 200,000 rows. A save may not become slower.

## 4. Delivery

- [ ] 4.1 Add the user note, synchronise the requirements and archive the change.
- [ ] 4.2 Remove the open change `fold-record-title-lookup`. The code of its first release stays for now, because a store reads its index plans with it. It leaves in a pull request of its own, after a check that no stored plan names a fold key. A manifest with `title_lookup` and no index stays valid.
