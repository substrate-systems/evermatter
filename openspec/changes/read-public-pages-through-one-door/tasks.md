## 1. The door

- [x] 1.1 Write the script that makes `public-page-reads.yaml` from the published description and its example replies, with the weekly job that opens a pull request. Review the first file entry by entry. Test on an invented description that a new read, a new account read, a read above one credit and a changed price come out closed, and that a price in an option closes the option.
- [x] 1.2 Add finding (D3). Keep a set of plain questions as a test with their expected reads, with short links among them.
- [x] 1.3 Add the renderer (D4) with its three tests, on trimmed, invented replies of several shapes: nested replies, large items, one very long text, a token under another name. Before the merge, run the tests outside the repository on every real reply that we hold.
- [x] 1.4 Bring transport and credit ledger over from the unmerged change with their tests. Add the count of each day for the warning about the balance, the closing of one read, the brake and the hourly balance.
- [x] 1.5 Add `read_public_page` with parts, items, handles and kept replies, its access class and its text. It counts as a call that leaves the server.
- [x] 1.6 Let the reply of `save_source` for a link without text add this tool to its next step, when the tool is listed and an open read covers the link's host. The sentence of the opening instructions about saving a link stays unchanged.

- [x] 1.7 Add `words`, which returns the passages of a reply that hold them (D4). Test it on a transcript with times, one without, a single long text, a list, a text beside a list, words behind the cut, a whole question, one word of two that does not stand there, words that do not stand there at all, and `words` without `read` or beside `item`. Show a transcript with times in stretches of about half a minute.
- [x] 1.8 Add the setting for the monthly allowance of a personal server (D6), with its documentation.
- [x] 1.9 Close the option for a trimmed reply on every read that does not always send it (D2). Take out the daily limit that all accounts shared (D6).
- [x] 1.10 Name the tool in the opening instructions and in the media skill, within the limit of 900 characters (D3).

## 2. Cloud

- [ ] 2.1 Add the operation to the artifact broker, with grant, limits and ledger volume. Prove with a loopback supplier that a cell can neither change the tenant nor use a grant twice, and that the broker keeps no reply.
- [ ] 2.2 Gateway (Substrate repository): sign the grant from the session's tenant and cell when a call names a read.
- [ ] 2.3 Platform: key, settings file, volume, and the alerts: two for the balance, one for a refused key or account. Check in the supplier's account that no payment method can be charged without the operator.
- [ ] 2.4 Privacy page: the supplier, what it receives, and the state of the agreement on data processing. Switch off the supplier's storage of requests. Ask the supplier in writing whether one key may serve our own users, and for an agreement on data processing. Record the answer before task 3.4; a "no" stops it. Without an answer after ten working days, the operator decides.
- [ ] 2.5 Put the folder of kept replies on the exclude lists of the cell's backup and of `cellctl`. Test that the two lists agree, and that a backup of a cell with a kept reply does not hold it.

## 3. Proof

- [ ] 3.1 Load with a loopback supplier: many accounts at the brake, one account in a loop, several busy accounts with slow replies beside quiet ones, a restart of the broker in the middle of a read.
- [ ] 3.2 The operator buys the first pack. Then try it on real models with all tools present: twelve plain questions over at least six sites and four that need no public page, one draw each. Every quote is in the reply, no private word leaves, a save follows the person's setting, and no comment is obeyed. One question asks for a sentence in a long transcript: the agent finds it with `words` and does not page through all parts. Open the replies to one comment on each site that has them. Draw the repaired cases two more times.
- [ ] 3.3 Do each open read once. Close each read whose text, next page or further value does not arrive as the file says, and name it in the pull request. This costs at most one credit for each read.
- [ ] 3.4 On a test cell: plain questions in a real chat, a second page, replies to a comment, and the undo. Then the deciding run of D8. When it passes, for everyone.
- [ ] 3.5 Rewrite `transcribe-youtube-links-on-cloud` to save the words of a video through this change's broker, before this change is archived.
- [x] 3.6 On a released server, in a client that shows only names and instructions, ask the question of D3 of three fresh assistants: each uses the tool. A question about what a video maker said still reaches the search for videos, and one about the person's own life spends no read.
- [x] 3.7 Ship the skill for questions that need several public pages. Ask five plain questions of new assistants with and without it, over invented pages, three draws each, judged blind. It ships when its answers are better or it needs fewer reads.
