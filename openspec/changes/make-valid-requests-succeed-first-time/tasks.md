## 1. Guidance

- [ ] 1.1 Add the section "A valid request succeeds the first time" to `AGENTS.md`, beside "Make correct agent behaviour the default".

## 2. Counting

- [ ] 2.1 Read the outcome of a call from its result in one function, before the reply is shortened, and use it on each surface that counts calls.
- [ ] 2.2 Show with tests that a failed, a partial, an accepted and an unconfirmed save, and a preview, are not counted as `done`.

## 3. Inputs that must succeed

- [ ] 3.1 Add one test that runs each label and column input with another case, a hyphen, a plural and one slip, and expects success and the named reading. An input that does not pass yet stands in the test with the change that repairs it.
- [ ] 3.2 Add to the same test an id, a number and a deletion with one slip, and expect a refusal without a change.
- [ ] 3.3 Add a test that queries each field that a reply shows.
