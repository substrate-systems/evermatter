## MODIFIED Requirements

### Requirement: Recall Injection Defaults Off

The `UserPromptSubmit` retrieve hook SHALL add its reminder only, and beside it the text on a pasted picture, unless `EVERMATTER_RETRIEVE_INJECT` or one of its older names, `EXOMEM_RETRIEVE_INJECT` and `KB_RETRIEVE_INJECT`, is truthy. An unset value, `""`, `0`, `false`, `no` and `off`, in any case, are not truthy. In this default mode the hook SHALL reach no inject-mode code path and SHALL attempt no network or subprocess call.

#### Scenario: Default install is untouched

- **WHEN** no name of the variable is set in the hook's environment, and a prompt without a pasted picture passes the length and cooldown gates
- **THEN** the hook adds the exact reminder of this mode and nothing else
- **AND** no REST request or CLI subprocess is attempted

#### Scenario: A pasted picture in the default mode

- **WHEN** no name of the variable is set, and the prompt carries a pasted picture
- **THEN** the hook adds the text on the picture, also when no reminder is due
- **AND** no REST request or CLI subprocess is attempted
