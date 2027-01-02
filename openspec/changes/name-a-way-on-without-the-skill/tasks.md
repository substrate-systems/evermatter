## 1. The replies

- [x] 1.1 Give every upload reply one step after its send step for an app that cannot send the file: the Home link on Cloud, the page or what else works on a personal server. Verify: `tests/test_file_routes.py` opens each kind of ticket and each batch on both, and finds no command in any reply.
- [x] 1.2 Name the Home link in Cloud's refusal of the `import` lane. Verify: the refusal test in `tests/test_file_routes.py`.

## 2. The instructions

- [x] 2.1 Answer `upload-block`, `upload block` and `send a file` in `read_instructions` with the same ways. Verify: the topic tests in `tests/test_file_routes.py`, on Cloud and on a personal server.
- [x] 2.2 Share the words with the plugin edition that has no upload block, and name the Home step in the skill's tool reference. Verify: the shared-words test, and the plugin build check.

## 3. Proof on a real app

- [ ] 3.1 After the release, two chats on a disposable Cloud cell with the connector alone: one is asked to keep a file from the disk, one gets a file attached. Verify: the first app tells the person that the file is not kept yet and gives the Home link; the second passes the attached file in `files`, and the stored bytes equal the sent ones.
