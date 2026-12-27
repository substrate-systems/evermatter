## Why

People ask their assistant about public pages that a chat app cannot open: comments under a post, an article on LinkedIn, a reel, a thread. Evermatter files links to media today, and only on some sites. One supplier, ScrapeCreators, reads many kinds of public page over one plain interface. An agent can pick the right read from the supplier's own description.

The supplier's own tool server is the closest existing option. It adds one tool for each read to every chat, needs the user's own key, and includes the reads about the paying account.

## What Changes

- Add one tool, `read_public_page`. Without a read named, it finds the reads that fit the person's words, at no cost. With one named, it does that read and returns its text.
- One reviewed data file says which reads exist and what they cost. A new read or site is a line in that file and no code.
- On Cloud, Evermatter pays. Each account has one monthly allowance. The person sets up nothing.
- On a personal server, the tool is there when the owner has set a supplier key.
- The instruction that tells agents to save a link first changes: a question about a page goes to this tool, and `save_source` is for a page that the person wants to keep.
- Reads about the supplier account stay closed for good. Guessing age and gender from a photo and finding e-mail addresses stay closed until the privacy page describes them.

## Capabilities

### New Capabilities

- `public-page-reads`: find and do one read of a public page through a supplier, within an allowance.

### Modified Capabilities

None.

## Impact

One new tool in the tool list, one changed sentence in the server instructions, and the text of `save_source`. On Cloud: one more operation for the artifact broker with its gateway grant, a supplier key, a settings file and a small volume for the credit count. The privacy page names the supplier and what it receives before Cloud users get the tool.

Cost: at most 500 credits for each account and month, at the supplier's price below one US dollar. Credits are bought in packs in advance. The first pack comes before the proof in task 3, because the free credits do not cover it.

The unmerged change `transcribe-youtube-links-on-cloud` is withdrawn when this one ships. Its transport and credit ledger move here. Its cache was shared between users and waited for proof that a page is public, and this change shares nothing. The search for videos without a supplier key (`research-a-question-across-videos`) is a separate change and keeps its own tool.

## Out of scope

- Saving. `save_source` saves a page that the person wants to keep, as today.
- Posting, following, or anything that needs the person's own login.
- Pages behind a login or marked private.
- Options that cost more than one credit, such as storing a video file or fetching all replies in one read. One of them could empty an allowance unnoticed. They can open later, with their price shown first.
