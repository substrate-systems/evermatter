## Why

A stored item can consist of an original file and the page that describes it. A person sets rules for the item, so the item needs one answer.

## What Changes

- The scopes that restrict the page of an original also restrict the original. A read view admits an original only with its page. A picture of a scene also takes those of its video.
- A stored Markdown original is decided as an original and as a page, and the narrower answer holds.
- A local read of video or audio decides and opens the stored path.
- An original leaves only with a release that strips nothing.

## Capabilities

### New Capabilities

None.

### Modified Capabilities

- `governance-kernel`: the decision that releases a stored original also uses its page. The scope set of the original itself stays as it is.

## Impact

`membership.py`, `egress.py` and the video and audio reads. No stored data, setting or policy format changes. To share a file, a rule or a grant opens each scope that names the file or its page.

A dataset card, which can lie in another folder, counts as the page of its data file when a scope selects by project, tag, type or class.
