# Tasks

## 1. The rule for the agent

- [ ] 1.1 Add the second rule of D8 to the media skill, rebuild the generated files and add the user note. Proof: a fresh agent session that is asked what viewers think names agreement, dispute and additions apart from the video's claims, with the number of comments it read.

## 2. The request

- [ ] 2.1 Take `options.comments` on a link save, for the tool, the grouped command and the REST route. Proof: `"all"` passes; a number, another word and an empty text are refused before any read, and the refusal names `"all"`; the option with content, files or an upload is refused; a link that names no readable video is saved, and the reply says that no comments are read for it.
- [ ] 2.2 Refuse the option on a Cloud cell before the permit is looked at. Proof: nothing is filed, the reply names the call without the option, and that call then saves the link; a link that is already saved gets the same refusal.

## 3. The read

- [ ] 3.1 Carry the kind of read in the job's record, and read all comments in two passes. Proof: a first save with the option reads the site's order first and then the newest, keeps a comment that both bring once and stops at 10,000; a pass that fails leaves no page; one real read of a video with more than 10,000 comments ends within the time limit on the service's own resolver; a call before the read starts turns the open job into one for all comments; a call during a plain read leaves it and says so; a call during a read of all comments reports `pending` and opens nothing; a restart after the read files the kept bytes with their own limit and reads nothing again.
- [ ] 3.2 Read a saved video again on an explicit call. Proof: a video whose count rose after its first save gets the new comments and the new count; a count of none from the first day does not stop the read; a second call within the hour reads nothing; a plain repeat save reads nothing.
- [ ] 3.3 File the read as a page of its own and place it by D4. Proof: the earlier page keeps its bytes; a link that the owner set stays; a pointer that changes during the job keeps the change; a read with far fewer comments files nothing and says what the site gave; a first page without a readable number goes behind the new one.
- [ ] 3.4 Say in the file that it holds a read of all comments, and report `more` and `other_pages`. Proof: one test for each row of the table in D6; a file from before this change gets the offer by its two numbers; a caller with a restricted view sees neither part.
- [ ] 3.5 Give `discussion` the shape of a list in `page-fields.yaml`, read one value as a list of one, and compare a resent `discussion` with every link of it in `add.py`. Proof: a repeat save with the earlier page reports no difference.

## 4. Delivery

- [ ] 4.1 Lead the next step with the filter by word after a read of all comments, update the skill and the tool text, rebuild the generated files and add the user note. Proof: a fresh agent session asks for all comments only where the question needs it, and finds one that stands below the earlier limit.
- [ ] 4.2 After release, ask for all comments of one saved video on a live service, and read one from below the earlier limit.
