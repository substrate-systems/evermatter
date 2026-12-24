## 1. Limits

- [x] 1.1 Run Tesseract within a limit in processor time and one on the clock, and end it with its children. Tests: a stand-in that works and one that sleeps, each with a child.
- [x] 1.2 Keep the Windows way to measure, lower and end a process apart, and test it with a stand-in.
- [x] 1.3 Give Tesseract one thread and a low priority, never lowered twice.
- [x] 1.4 Give the whole picture one limit over detection, all passes and the second reader.

## 2. What a stopped picture keeps

- [x] 2.1 Read with the models of the detected script after a stopped pass with all listed models, and keep what a finished pass read.
- [x] 2.2 Say on the page, in the engine label and in the search result that the text is incomplete.
- [x] 2.3 Treat a document page that reached a limit as a page that Tesseract refuses.

## 3. No endless new start

- [x] 3.1 Count a reading that began and never ended, and take the short way on the third start.
- [x] 3.2 Block a picture that two tries could not read, with its reason and the action that starts it again.
- [x] 3.3 Do not count a restart in the first seconds of a reading.

## 4. Delivery

- [x] 4.1 Describe the limits in the deployment guide and the media runbook, and add a user note.
- [ ] 4.2 Run the Windows part on a Windows machine with a real Tesseract.
- [ ] 4.3 Merge, then synchronize the delta and archive this change.
