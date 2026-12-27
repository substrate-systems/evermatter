## Why

People ask their assistant about public pages that a chat app cannot open: comments under a post, an article on LinkedIn, a reel, a thread. Evermatter reads links to media today, and only on some sites. One supplier, ScrapeCreators, reads many kinds of public page over one plain interface. An agent can pick the right read from the supplier's own description.

## What Changes

- Add one tool, `read_public_page`. Without a read named, it finds the reads that fit the person's words, at no cost. With one named, it does that read and returns its text.
- The supplier's published description is the only list of reads. A new read or site works without a code change.
- On Cloud, Evermatter pays. Each user has one monthly allowance. The person sets up nothing.
- On a personal server, the tool is there when the owner has set a supplier key.
- Reads about our own supplier account are closed for good. Guessing age and gender from a photo and finding e-mail addresses stay closed until the privacy page describes them.

## Capabilities

### New Capabilities

- `public-page-reads`: find and do one read of a public page through a supplier, within an allowance.

### Modified Capabilities

None.

## Impact

One new tool in the tool list. On Cloud: one more operation for the artifact broker and its gateway grant, a supplier key, a settings file and a durable volume for the credit ledger. The privacy page names the supplier and what it receives, before Cloud users can use the tool. Cost: at most 500 credits for each account and month, at the supplier's price below one US dollar.

It replaces the plan of `transcribe-youtube-links-on-cloud` to wait for proof that a page is public: that proof guards a cache shared between users, and this change shares none.

## Out of scope

- Saving. `save_source` saves a page that the person wants to keep, as today.
- Posting, following, or anything that needs the person's own login.
- Pages behind a login or marked private.
- The free video search, which keeps its own tool.
