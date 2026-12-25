## ADDED Requirements

### Requirement: The owner hears that an entry misses its folder
An entry of `readonly` or `excluded` covers the folder or file with exactly its spelling. When an entry covers nothing and the vault has a folder or file whose name differs from it only in capital letters, the owner SHALL hear that in the way that the owner hears of a fault. The text SHALL give the tier and the place of the entry in the list, and SHALL quote neither the entry nor the folder. The rules that apply SHALL stay as they are.

#### Scenario: An entry in another letter case
- **WHEN** the file says `excluded: [journal]` and the vault has the folder `Journal`
- **THEN** the owner's next result has an `access_warning` that names the first entry under `excluded:`
- **AND** the pages of `Journal` stay open until the entry has the folder's spelling

#### Scenario: An entry for a folder that is not there
- **WHEN** an entry names a folder that the vault does not have in any letter case
- **THEN** no warning is given
