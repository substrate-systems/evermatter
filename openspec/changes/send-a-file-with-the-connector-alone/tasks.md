# Tasks

- [x] 1.1 Describe the request as `read_instructions(topic='uploads.request')`, and name the topic in the send step of each ticket for one file in one request. Verify: a test takes the topic's name, the method, the header and the form fields from the replies, and sends a file for each of the four kinds of ticket.
- [x] 1.2 Read the new topic in the walk that finds commands in server text. Verify: `tests/test_upload_send_line.py` passes with the topic in its list.
- [x] 1.3 Name `outcome` as the sentence for the person, and the answers that leave the result unknown. Verify: tests send a used ticket and a form without its boundary, and compare the answers with the description.
- [x] 1.4 Name the topic in the send step for several files. Verify: a test sends two files of one call as the topic describes, and in a call with a file that goes in parts only the ticket of the smaller file names it.
- [ ] 1.5 Run real models with and without this change. Verify, from the recorded runs: with the connector alone, a picture, a PDF and two files of one call are kept; an assistant with the skill still uses the block; an assistant that reaches no address says that the file is not kept. Not covered: a long file, ChatGPT and Codex.
