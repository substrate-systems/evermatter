## Why

A note or a source that names a domain was refused while two folders of that domain existed, also when one of them was empty. Every such save failed until the owner removed the empty folder, and the preview that the refusal pointed to lists no empty folder.

## What Changes

- A domain with several folders takes the write. Where the vault store holds the pages, its rows name the folders, and the disk does not decide. A folder that holds pages comes before one that holds none, then the registry's label, then the folder with the most entries.
- A split there follows the rule that every other write follows, and that rule's own warning is unchanged.
- The refusal `AMBIGUOUS_DOMAIN_DESTINATION` no longer exists.

## Capabilities

### Modified Capabilities

- `hosted-vault-portability`: where a write lands when a domain has more than one folder.

## Impact

`vocabulary_resolution.py`. No stored data changes, and no folder is moved or removed.
