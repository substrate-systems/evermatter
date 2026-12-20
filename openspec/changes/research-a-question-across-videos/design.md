## Context

`ingest-media-links` saves a video link's captions, details and comments. `choose-video-text-parts` lets an agent ask for a caption track, more comments or replies, at the first save or later. Neither finds a video. yt-dlp can search YouTube with no login or key and returns title, channel, length, views, description and id. The Cloud supplier offers search per platform at a credit price per page.

## Goals / Non-Goals

**Goals:**
- An agent can answer a question from videos without the person pasting links.
- The person sees the cost of each step before it is spent, on Cloud.
- The answer cites each video and keeps commenters' reports apart from the video's claims.

**Non-Goals:**
- Saving search results as pages. A search is a step toward a choice, not memory.
- Ranking videos by the service. The agent chooses, with the question in hand.
- Search on a platform that the provider pack does not list for the deployment.
- Paid search on a personal server.

## Decisions

### D1. Search is its own read-only operation

`media.find_videos(query, platform?, limit?)` returns candidates and saves nothing. The agent then calls `save_source(url, parts=...)` for each chosen video.

Why not one call that searches and saves: the person's vault would fill with videos that did not fit the question, and the cost of saving would be spent before anyone chose. Two steps, each obvious, keep the choice with the agent and the question.

### D2. The search runs where the captions reader runs

On a personal server, the resolver child gains a `search` step beside `text`. It takes the checked query and limit, uses no login, cookie or token, and keeps the child's containment. On Cloud, the supplier adapter's search endpoint answers, behind the same reservation as every paid call.

The pack's provider rows gain a `search` part. A row without it refuses `find_videos` for that platform, with a reason that names what the deployment offers.

### D3. Every reply states the cost

On Cloud, the reply of `find_videos` and of each `save_source` with parts states the credits that this step spent, the credits left in the month, and the estimate for saving captions and the default comments of the listed videos. The estimate comes from the supplier row's prices in the pack, not from code. On a personal server, the reply says that the step cost nothing.

### D4. The skill holds the research order

The shipped media skill tells the agent: search; choose a few videos that fit; save captions; read; save comments only when the question needs other people's experience; answer with a citation per video, and keep what the video claims apart from what commenters report, with how many comments it read. This is skill text, so it rides with the other skill edits of the batch.

### D5. Search results are not cached on Cloud

A search answer changes from day to day and carries no saved text. The shared store of public link data keeps captions and comments, which `transcribe-youtube-links-on-cloud` already caches. A search is cheap enough to repeat.

## Risks / Trade-offs

- **Unofficial search.** yt-dlp's search breaks when YouTube changes its pages. The reply then names the failure and the person can paste links, as today.
- **Cost surprise on Cloud.** A question over many videos with replies can spend tens of credits. D3 states the cost before each step, and the allowance's cap still holds.
- **Comment bias.** Commenters are not a sample of owners. The skill tells the agent to say how many comments it read and that they are self-selected.

## Open Questions

- Whether TikTok and Reddit search join on Cloud in this change or a later one. The supplier offers both at one credit per page; the provider pack decides per deployment. The proposal leaves them as provider rows and builds YouTube first.
