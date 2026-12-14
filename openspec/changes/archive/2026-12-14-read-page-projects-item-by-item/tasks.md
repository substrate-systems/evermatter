## 1. Read projects item by item

- [x] 1.1 Read containers item by item in `find_corpus.all_projects`; skip mappings, booleans, other false values and alias cycles.
- [x] 1.2 Bump `page_admission.FACTS_VERSION` to 3 and `semantic_index.PARSER_VERSION` to 13, each with a reason line.
- [x] 1.3 Verify the keep call for a projects list (projection current, missing, behind) and an unquoted wikilink, the false-value shapes, and the facts-version pin.
- [x] 1.4 Compare `all_projects` at base and head over parsed frontmatter shapes; only containers, booleans and mappings differ.
