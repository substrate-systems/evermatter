## Decision

Construct the ordinary preview with the existing window and ellipsis rules. A link trim is a proposal over that window. Serve it when it has a Unicode letter or number, preserves each matched literal word or phrase and query stem in the plain window, and leaves each recognised link it cuts as display text or whole syntax. An isolated match may be restored as words. A restoration that would reintroduce link punctuation rejects the proposal.

A recognised link is bracketed: a wikilink or embed, or a Markdown link or image, that closes in its paragraph outside code. A bare address is text. Only white space ends an address, so in a table, in a row of comma-separated values or in writing without spaces a trim would take the words after it out of the preview. A cut inside a bare address therefore stays as it is, like a cut in a link that never closes, in a link in code and in a reference-style link.

Use the actual query's literal needles and the lexical tokeniser to compare occurrences in whitespace-collapsed text. This comparison uses each excerpt's own text, so a position in the lowercased string cannot establish that the original word survived. The ordinary cut supplies the response bytes when the proposal is rejected. Test both start and end cuts with the same recognition reach and grammar.

A row preview maps its collapsed prefix to positions in the rows or the passage, which still have their lines, so a paragraph break inside a label is seen. A compact preview maps its prefix to the excerpt that it receives. A search has usually folded that excerpt already, so the compact cut reads links in one line and cannot see a paragraph break that the page had. A semantic chunk tries an exact placement in its source page, then searches a limited number of placements with folded gaps.

Only the unrestricted owner gets a trim. The worker asks once for each search who reads, and every other caller keeps the plain cut that the release gate reads. The read engine admits only that owner, and its trim is also off unless the admission turned it on for the query. When the engine cannot weigh a trim, because the window holds words of a script that it does not read, every lane hands the page to the worker.

## Verification

Shared fixtures pin the recognised grammar at every cut for both readers. `native/check_preview_proposals.py` generates cases and compares the six preview lanes in Python and Rust with the plain cut, which it computes itself. Release tests exercise previews through the public search path.
