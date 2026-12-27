## Decision

Construct the ordinary preview with the existing window and ellipsis rules. A link trim is a proposal over that window. Serve it when it has a Unicode letter or number, preserves each matched literal word or phrase and query stem in the plain window, and leaves each recognised link it cuts as display text or whole syntax. An isolated match may be restored as words. A restoration that would reintroduce link punctuation rejects the proposal.

Use the actual query's literal needles and the lexical tokeniser to compare occurrences in whitespace-collapsed text. This comparison uses each excerpt's own text, so a position in the lowercased string cannot establish that the original word survived. The ordinary cut supplies the response bytes when the proposal is rejected. Test both start and end cuts with the same recognition reach and grammar.

Rows and compact previews map their collapsed prefix to source positions to inspect links. This preserves line breaks for the recogniser while keeping the plain preview's spaces and markers. A semantic chunk tries an exact placement in its source page, then searches a limited number of placements with folded gaps.

## Verification

A deterministic generator compares the six preview lanes in Python and Rust against the merge base. Shared fixtures pin the recognised grammar at every cut. Release tests exercise previews through the public search path.
