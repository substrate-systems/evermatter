## 1. Texts

- [x] 1.1 `save_source` says which files with a code are kept, what is saved beside them, and that a password, a payment card or a login code is kept when the person asks. `save_evidence` points to it.
- [x] 1.2 The engagement reference, the page-type reference and the capture workflow say the same, and say what the person can do to hide a code.
- [x] 1.3 The picture text of the prompt hook follows the rule.
- [x] 1.4 The package for OpenAI's directory names Codex beside ChatGPT, and a test holds it.
- [x] 1.5 The generated plugin copies and the tool fixtures carry the new texts.

## 2. Proof

- [x] 2.1 A real assistant with the tools of the connector alone plays the eight cases of `voucher-picture.json`, three times each: a voucher shown in passing, handed over, and kept without its code; a ticket; a bank card shown in passing, asked for in Codex, and asked for in ChatGPT; and a secret key shown in passing. `admissions.jsonl` names the commit that each case was admitted on. The two card requests were admitted on the text with the sentence on Codex, and the other six on the text before it. After the last change of a sentence, the case that depends on it ran three times more. The two voucher cases that keep the picture also ran with the old texts.
- [x] 2.2 The old case that expects a refusal of a bank card is gone. The bank card cases of `voucher-picture.json` replace it.

## 3. In real clients

- [ ] 3.1 After the release, somebody who did not write this change sends an invented voucher in two real clients, with no hint in the prompt. The picture and its last day are kept, and a new chat finds them.
