## 1. Texts

- [x] 1.1 `save_source` says which files with a code are kept, what is saved beside them, and that a password, a payment card or a login code is kept when the person asks. `save_evidence` points to it.
- [x] 1.2 The engagement reference, the page-type reference and the capture workflow say the same, and say what the person can do to hide a code.
- [x] 1.3 The picture text of the prompt hook follows the rule.
- [x] 1.4 The generated plugin copies and the tool fixtures carry the new texts.

## 2. Proof

- [x] 2.1 A real assistant with the tools of the connector alone plays the cases of `voucher-picture.json` with the new texts: a voucher shown in passing, a voucher handed over, a ticket, a bank card shown in passing, and a bank card that the person asks to keep. The two voucher cases also run with the old texts.
- [x] 2.2 The old case that expects a refusal of a bank card is gone. The bank card cases of `voucher-picture.json` replace it.
