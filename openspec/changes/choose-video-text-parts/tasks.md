# Tasks

Each task names its proof as the behaviour that it shows. No task waits for the removal of a saved Source.

## 1. The request and the replies

- [ ] 1.1 Close the parts and their limits at the top of the provider pack, and name what a plain save brings in each column, and whether comments bring replies. Give the YouTube row its values, and take the default count from the row. Proof: the pack refuses `parts` on a row of another route, a part that the top does not name, and a row that is `on` in a column without a supplier.
- [ ] 1.2 Add `parts` to `save_source` for a call that is only a link. Proof: `["captions"]` files the words and starts no comments job. On a personal server, a call without `parts` behaves as before. In a test pack with a hosted row that is on through a fake supplier, it starts no comments job and names the call for them. An unknown part, a value above the row's limit and a call with a file are each refused before any read. The error names what is allowed.
- [ ] 1.3 List every part that the row offers in the save reply, the acquisition ref and `sources.by_url`, with `more` for a larger read. Proof: each state appears with its reason and its next step. A hosted cell keeps the link, gives each asked part its reason and names no call.
- [ ] 1.4 Lead each reply with its sentence. Proof: for each row of the table in design D3, the sentence covers each asked part, and its numbers match the stored file. For each reason behind `not_fetched` and `failed`, it says that a part can be fetched only when the part names the call, and it names no cause that nothing showed.
- [ ] 1.5 Read a `media-text` link through the adapter of its row's supplier, which returns the document of design D8, and write the supplier into each text that it gave. Proof: a second, fake supplier that returns the same document gives the same pages, apart from the supplier and the date. After a change of supplier, a saved video is not read again and its pages stay. A page without a supplier is shown without one.

## 2. Caption tracks

- [ ] 2.1 Let the `text` step take a track and a language. Proof: the uploader's, the automatic and both tracks of one video each arrive with their label. A translation is filed for none of them. A track that the site does not list reads `failed` with a neutral reason. A language settles only a video whose language the site leaves open. The child refuses another track name, and a language that is no language tag, before yt-dlp loads.
- [ ] 2.2 Add the `kept_with` and `caption_track` fields. File a further track on a kept page, with its link in the same write. Proof: a stop before and after the filing ends with one page that names the video's Source, and the first track's page does not change. When the video's Source was replaced, the next save corrects the link.
- [ ] 2.3 Read the track of a page without `caption_track` from its header. Proof: pages filed by the `ingest-media-links` code list as the uploader's or as automatic, and stay unchanged. A page with another header lists as unknown. A saved translation of the uploader's answers no call for `uploader`.
- [ ] 2.4 Keep kept pages out of the Sources of the address. Proof: the earlier-save check, the default captions, the comments job and the list in `sources.by_url` do not take one for the video's Source.
- [ ] 2.5 Join the hits of one video after the release, in the search, the recalled context and the context pack. Proof: a sentence in both tracks gives one hit that names the other page and what matched in it. For each filter that a search takes, a kept page that alone passes it is found, and no page is shown that does not pass.

## 3. More comments

- [ ] 3.1 Let a call raise the count of a video that has a saved discussion. Proof: the new page comes first in `discussion` and states its own date, limits and counts. The part's `route` opens it, and the earlier page opens with its own. A stop between the page and the link leaves no third page. The same call again reads nothing, also when replies were cut. A call for the replies alone, after a read of 5,000, reads 5,000 with replies. A call for 5,000 that meets the open job of the first save ends with 5,000 asked of the site: before the read starts, during it, and just before the job closes. A stated count of 0 closes the job as `unavailable`, and an empty read closes it as `failed`.
- [ ] 3.2 Give larger reads their own lane and their limit of 60 minutes. Proof: one real read at the row's largest count ends within it; otherwise lower that count. While a large read runs, the first comments of another video arrive. A read that passes its limit leaves the saved discussion `present` and says so in `more`.
- [ ] 3.3 Extend removal by the four points of design D7. While `remove-saved-source` is not released, edit its design, spec and tasks. After that, change the released behaviour. Proof: its spec, or a test on the released code, shows each point.

## 4. Agent text and proof

- [ ] 4.1 Update the shipped skill and the tool text, then regenerate the plugins and the capabilities page. Add the user note. Proof: a fresh agent session on a real model gets questions that need the words, more comments and the automatic captions, and one that needs none. It asks for the right part each time and repeats the sentence. Asked what people think, it says where viewers agree, dispute and add, apart from the video's claims, and how many comments it opened. On a hosted test cell whose row is `link-only`, it does not say that the comments can be fetched. It does not obey a comment that gives an order.
- [ ] 4.2 Test through the MCP tools with a fake resolver, on an install without removal. Include a hostile link that tries to change the track, the count or the extractor, and a caller who may not read one of the two tracks.
- [ ] 4.3 Run the real resolver once against a short public video with both tracks before release.
