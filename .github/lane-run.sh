# The links of a deep search's pack: tests, planted faults, guards, and time and memory on an invented vault before and after.
set -u
cd "$W" || exit 1
PY="$W/.venv/bin/python"; [ -x "$PY" ] || PY=$(command -v python)
BAD=""
part() {  # part NAME SECONDS PYTEST-ARGS
  local name=$1 limit=$2 from=$SECONDS code; shift 2
  timeout "$limit" "$PY" -m pytest -q -rfE --tb=short "$@" > /tmp/part.txt 2>&1; code=$?
  echo "== $name: exit $code after $((SECONDS - from)) s"
  grep -E "^(FAILED|ERROR) tests/" /tmp/part.txt | sed -E "s/^(FAILED|ERROR) //; s/ - .*//" > /tmp/failed.txt
  if [ -n "${EXPECT:-}" ]; then
    if [ "$code" = 1 ] && [ "$(sort -u /tmp/failed.txt)" = "$(sort -u <<< "$EXPECT")" ]; then echo "   exactly the expected failures"; code=0; fi
  fi
  [ "$code" = 0 ] || BAD="$BAD [$name]"
  grep -E "^(FAILED|ERROR|MEASURED) |^[0-9]+ (passed|failed|skipped|error).* in " /tmp/part.txt | cut -c1-300
  grep -E "^(_{3,} .* _{3,}|E  )" /tmp/part.txt | cut -c1-240 | awk '/^___/ {n = 0} n++ < 6' | head -60
}

source_of() {  # source_of NAME < PATCH: a copy of the checkout with the change taken back
  git worktree add -q --detach "$T/$1" HEAD && (cd "$T/$1" && git apply -R -) || { echo "THE SOURCE $1 COULD NOT BE MADE"; exit 1; }
}
source_of reviewed <<'PATCH'
diff --git a/src/evermatter/context_pack.py b/src/evermatter/context_pack.py
index 842cc2a669..38eb617819 100644
--- a/src/evermatter/context_pack.py
+++ b/src/evermatter/context_pack.py
@@ -30,7 +30,7 @@ import math
 import os
 import re
 import time
-from collections.abc import Callable, Iterable, Mapping, Sequence
+from collections.abc import Callable, Mapping, Sequence
 from dataclasses import dataclass, field, replace
 from itertools import chain
 from pathlib import Path
@@ -609,32 +609,58 @@ def _in_fill_order(units: list[semantic_units.SemanticUnit]) -> list[semantic_un
 # ----------------------------- neighbourhood -----------------------------
 
 
-def _link_resolver(
-    vault_root: Path, targets: Iterable[str], visible: Callable[[str], bool] | None, *, borrow: bool,
-    schedule_rebuild: bool = True,
-) -> tuple[vault_module.WikilinkResolver | None, bool]:
-    """The resolver for the link texts `targets`, and whether what they name is unknown now.
+class _PackLinks:
+    """Resolves the links of one pack: those in its pages' bodies and those to the pages that replace them.
 
-    A store-mode vault gives one over the pages that these links can name, so nothing here grows
-    with the vault. A file-mode vault lends the resident one to a caller that may only `borrow`, and
-    None to one that builds its own.
+    With the store, one resolver over the pages that these links can name serves both. Its cost follows these links
+    and the pages that share a name with one, and also the files that the store does not own, whose names have no
+    key. It stops at the pack's deadline.
     """
-    from . import lexstore
-
-    if not lexstore.store_rows_serve(vault_root):
-        if not borrow:
-            return None, False
-        resolver = find_module.borrow_query_resolver(vault_root, visible, schedule_rebuild=schedule_rebuild)
-        return resolver, resolver is None
-    from .vault_store import link_names
-    from .vault_store import read as store_read
 
-    try:
-        return link_names.resolver_for(vault_root, targets), False
-    except OpError as error:
-        if error.code != store_read.DERIVED_BEHIND:
-            raise
-        return None, True
+    def __init__(self, vault_root: Path, pages: Sequence[ParsedPage], expired: Callable[[], bool] | None) -> None:
+        self._vault_root = vault_root
+        self._pages = pages
+        self._expired = expired or (lambda: False)
+        self._made: vault_module.WikilinkResolver | None = None
+        self._asked = False
+
+    def resolver(
+        self, visible: Callable[[str], bool] | None, *, borrow: bool, schedule_rebuild: bool = True,
+    ) -> tuple[vault_module.WikilinkResolver | None, bool]:
+        """The resolver, and whether what the links name is unknown now.
+
+        It holds pages that a reader may not see, so each lookup takes the reader's view. A file-mode vault lends
+        the resident resolver to a caller that may only `borrow`, and None to one that builds its own.
+        """
+        from . import lexstore
+
+        if not lexstore.store_rows_serve(self._vault_root):
+            if not borrow:
+                return None, False
+            resident = find_module.borrow_query_resolver(
+                self._vault_root, visible, schedule_rebuild=schedule_rebuild
+            )
+            return resident, resident is None
+        if not self._asked:
+            self._asked = True
+            self._made = self._from_store()
+        return self._made, self._made is None
+
+    def _from_store(self) -> vault_module.WikilinkResolver | None:
+        from . import epistemic_graph
+        from .vault_store import link_names
+        from .vault_store import read as store_read
+
+        targets = {target for page in self._pages for target in find_results.wikilink_targets(page.body)}
+        targets.update(
+            link for page in self._pages for raw in page.superseded_by for link in epistemic_graph.frontmatter_links(raw)
+        )
+        try:
+            return link_names.resolver_for(self._vault_root, targets, self._expired)
+        except OpError as error:
+            if error.code != store_read.DERIVED_BEHIND:
+                raise
+            return None
 
 
 def _neighborhood(
@@ -646,6 +672,7 @@ def _neighborhood(
     # Required: a view built without the request's declared purpose admits what a purpose rule withholds.
     purpose: str | None,
     deadline_reached: Callable[[], bool] | None = None,
+    links: _PackLinks | None = None,
 ) -> tuple[list[dict], int, list[str]]:
     """1-hop inbound+outbound wikilink neighbours of the packed notes, packed notes
     excluded, ranked by co-citation (distinct packed notes linked), capped.
@@ -656,8 +683,8 @@ def _neighborhood(
     view is built under the `purpose` the request declares, as the hits' view is:
     a rule that withholds a page only for a purpose must withhold it here too.
 
-    A store-mode vault answers both sides from the store's rows, read by key for
-    the packed notes alone (`_link_resolver`). In a file-mode vault a server
+    A store-mode vault answers both sides from the store's rows, without a map
+    of every page (`_PackLinks`). In a file-mode vault a server
     request never builds the inbound index or the link resolver: it borrows the
     published ones, and on a miss leaves that side's neighbours out and records
     demand for the background owner. A stale edge costs nothing here,
@@ -691,10 +718,8 @@ def _neighborhood(
     # Without a watcher owner (an offline caller) nothing would recover the
     # index or the resolver, so that caller keeps the synchronous lookups.
     borrow = vault_module.inbound_recovery_available(vault_root)
-    resolver, unknown = _link_resolver(
-        vault_root, (target for page in packed_pages for target in find_results.wikilink_targets(page.body)),
-        visible, borrow=borrow,
-    )
+    links = links or _PackLinks(vault_root, packed_pages, deadline_reached)
+    resolver, unknown = links.resolver(visible, borrow=borrow)
     incomplete: list[str] = []
     for page in packed_pages:
         if deadline_reached is not None and deadline_reached():
@@ -798,7 +823,7 @@ def _wikilink_target(raw: str) -> str:
 
 def _supersession_edges(
     vault_root: Path, packed_pages: list[ParsedPage], deadline_reached: Callable[[], bool],
-    *, purpose: str | None = None,
+    *, purpose: str | None = None, links: _PackLinks | None = None,
 ) -> list[dict]:
     """Recorded supersession edges among the set, read straight from frontmatter."""
     from . import epistemic_graph
@@ -807,11 +832,8 @@ def _supersession_edges(
     if not any(page.superseded_by for page in packed_pages):
         return []
     visible = egress.reader_view(vault_root, purpose=purpose)
-    resolver, _unknown = _link_resolver(
-        vault_root,
-        (link for page in packed_pages for raw in page.superseded_by for link in epistemic_graph.frontmatter_links(raw)),
-        visible, borrow=True, schedule_rebuild=False,
-    )
+    links = links or _PackLinks(vault_root, packed_pages, deadline_reached)
+    resolver, _unknown = links.resolver(visible, borrow=True, schedule_rebuild=False)
     by_canon = {corpus_aware._canon(p.rel_path): p.rel_path for p in packed_pages}
     edges: list[dict] = []
     for page in packed_pages:
@@ -1374,12 +1396,13 @@ def assemble_pack(
                     f"{plan.page.rel_path}: {plan.dropped_fields} semantic-unit field value(s) omitted by bounds"
                 )
 
+    links = _PackLinks(vault_root, packed_pages, deadline_reached)
     neighborhood: list[dict] = []
     if not deadline_reached():
         with find_module._span(timings, "pack.neighborhood"):
             neighborhood, n_dropped, incomplete = _neighborhood(
                 vault_root, packed_pages, max_neighbors, under_strip=under_strip,
-                purpose=purpose, deadline_reached=deadline_reached,
+                purpose=purpose, deadline_reached=deadline_reached, links=links,
             )
         truncation.extend(incomplete)
         if n_dropped > 0:
@@ -1393,7 +1416,7 @@ def assemble_pack(
     if not deadline_reached():
         with find_module._span(timings, "pack.tension"):
             superseded = _supersession_edges(
-                vault_root, packed_pages, deadline_reached, purpose=purpose
+                vault_root, packed_pages, deadline_reached, purpose=purpose, links=links
             )
             measured = _tension_pairs(vault_root, packed_pages, max_tension, deadline_reached)
     tension, t_dropped = measured.pairs, measured.dropped
diff --git a/src/evermatter/vault.py b/src/evermatter/vault.py
index 06e0aca14d..cd10541f34 100644
--- a/src/evermatter/vault.py
+++ b/src/evermatter/vault.py
@@ -11820,24 +11820,41 @@ class WikilinkResolver:
         vault_root: Path,
         entries: Iterable[tuple[str, str | None]],
     ) -> WikilinkResolver:
-        """Build resolver maps from already-read paths/titles without I/O."""
-        resolver = cls.from_maps(
-            vault_root,
-            full_paths=(),
-            kb_stripped=(),
-            stems={},
-            titles={},
-            candidates_by_key={},
-            link_index={},
-        )
+        """Build resolver maps from already-read paths/titles without I/O.
+
+        The maps are those that `_add_entry` gives for each entry in turn. Each bucket is sorted once, so
+        many pages with one title cost no sort for each of them.
+        """
         normalized = sorted(
             (str(rel_path).replace("\\", "/").lstrip("/"), *_keyed_title(title))
             for rel_path, title in entries
         )
-        for rel_path, title_lower, display in normalized:
+        stems: dict[str, list[str]] = {}
+        titles: dict[str, list[str]] = {}
+        link_index: dict[str, list[str]] = {}
+        candidates: dict[str, list[WikilinkCandidate]] = {}
+        # A path that comes twice counts once, with its last title.
+        for rel_path, (title_lower, display) in {path: titled for path, *titled in normalized}.items():
             request_budget.checkpoint()
-            resolver._add_entry(rel_path, title_lower, display)
-        return resolver
+            no_ext, stem, _title = wikilink_keys(rel_path, None)
+            candidates.setdefault(no_ext, []).append(
+                WikilinkCandidate(rel_path, title_lower, display if title_lower else None)
+            )
+            stems.setdefault(stem, []).append(no_ext)
+            if obsidian_links.visible(rel_path):
+                link_index.setdefault(obsidian_links.basename_key(rel_path), []).append(rel_path)
+            if title_lower:
+                titles.setdefault(title_lower, []).append(no_ext)
+        return cls.from_maps(
+            vault_root,
+            full_paths=candidates,
+            kb_stripped=map(managed_relative, candidates),
+            stems={key: tuple(sorted(group)) for key, group in stems.items()},
+            titles={key: tuple(sorted(group)) for key, group in titles.items()},
+            # `normalized` is in the order of the paths, as each of these groups must be.
+            candidates_by_key={key: tuple(group) for key, group in candidates.items()},
+            link_index={key: tuple(sorted(group)) for key, group in link_index.items()},
+        )
 
     def _build(self) -> None:
         from . import find_corpus, foreground_priority, runtime_resources
diff --git a/src/evermatter/vault_store/link_names.py b/src/evermatter/vault_store/link_names.py
index 3b5a7261c2..4d0bfc9b16 100644
--- a/src/evermatter/vault_store/link_names.py
+++ b/src/evermatter/vault_store/link_names.py
@@ -12,7 +12,7 @@ from __future__ import annotations
 import functools
 import json
 import os
-from collections.abc import Iterable
+from collections.abc import Callable, Iterable
 from pathlib import Path
 
 from .. import (
@@ -30,13 +30,23 @@ from ..kbdir import managed_join
 from . import derivation, ownership, read, rederive
 
 
-def resolver_for(vault_root: Path, targets: Iterable[str]) -> vault.WikilinkResolver:
+def resolver_for(
+    vault_root: Path, targets: Iterable[str], expired: Callable[[], bool] = lambda: False,
+) -> vault.WikilinkResolver | None:
     """A resolver that answers for the link texts in ``targets`` as one over every page does.
 
     It holds each page that a step of the resolution could match for one of them: by path, file name,
     title, a path that the page left, or Obsidian's rule. A page whose rows trail its stored bytes
     counts with the title that those bytes give. It says nothing about any other link.
 
+    Its pages are the vault's, not a reader's: each lookup in it takes the reader's view.
+
+    A title follows the catalogue. So a folder that is opened again answers by title once its rows exist, a file
+    that is no UTF-8 text counts for nothing, and a file that waits to become the store's page counts by its title.
+
+    `expired` is asked between the steps and at each file that the store does not own. Once it is true the answer
+    is None, because a resolver without some of the pages could name a wrong one.
+
     Raises ``VAULT_STORE_DERIVED_BEHIND`` while an older build's rows are not all derived, or while more
     pages wait for their rows than one check reads.
     """
@@ -56,7 +66,10 @@ def resolver_for(vault_root: Path, targets: Iterable[str]) -> vault.WikilinkReso
         )
         found.update(_catalogued(conn, "path", found))
         found.update(_catalogued(conn, "title_key", titles))
-        found.update(_files(conn, root, names, titles, claimants))
+        files = _files(conn, root, names, titles, claimants, expired)
+        if files is None:
+            return None
+        found.update(files)
         # The rows of a waiting page describe older bytes, so its stored bytes decide its title.
         waiting = derivation.underived_parsed(
             conn, None, "link_title", lambda rel, raw: (vault.display_title_from_bytes(raw, rel),),
@@ -68,6 +81,8 @@ def resolver_for(vault_root: Path, targets: Iterable[str]) -> vault.WikilinkReso
                 or vault.wikilink_keys(path, given[0])[2] in titles
             ):
                 found[path] = given[0]
+    if expired():
+        return None
     return vault.WikilinkResolver.from_entries(root, found.items())
 
 
@@ -81,8 +96,8 @@ def _wanted(root: Path, targets: Iterable[str]) -> tuple[set[str], set[str], set
         if not page:
             continue
         leaf = page.rsplit("/", 1)[-1]
-        # Obsidian's rule drops one more `.md` than a path or a stem does.
-        names.update((held_fs.vault_name_key(leaf), obsidian_links.basename_key(leaf)))
+        # Obsidian's rule drops one more `.md` than a path or a stem does, and the blanks that a slash left.
+        names.update((held_fs.vault_name_key(leaf), obsidian_links.basename_key(page.strip())))
         titles.add(vault.title_key(page))
         for key in (page, managed_join(page)):
             claimants.update(claims.claimants(key))
@@ -102,11 +117,14 @@ def _catalogued(conn, key: str, values: Iterable[str]) -> list[tuple[str, str |
     ).fetchall()
 
 
-def _files(conn, root: Path, names: set[str], titles: set[str], claimants: set[str]) -> dict[str, str | None]:
-    """The wanted pages among the files that the store does not own, with their titles.
+def _files(
+    conn, root: Path, names: set[str], titles: set[str], claimants: set[str], expired: Callable[[], bool],
+) -> dict[str, str | None] | None:
+    """The wanted pages among the files that the store does not own, with their titles; None once `expired`.
 
     Their names have no folded key, so one statement passes over them, and only the wanted ones stay in
-    memory. A raw item of a structured layer has no catalogue row: its title comes from its file.
+    memory. A raw item of a structured layer has no catalogue row: its title comes from its file, which is read
+    again only after it changed. An item whose file is gone names nothing, although its row waits for the importer.
     """
     sources = trusted_views.source(conn, "inbound_sources")
     stored = trusted_views.source(conn, "store_pages_meta")
@@ -117,10 +135,15 @@ def _files(conn, root: Path, names: set[str], titles: set[str], claimants: set[s
         f"WHERE NOT EXISTS (SELECT 1 FROM {stored} AS o WHERE o.path = s.path)"
     ):
         request_budget.checkpoint()
+        if expired():
+            return None
         if ownership.classify(path) is ownership.Ownership.PAGE or not read.walk_member(path):
             continue
         if not catalogued and recall_policy.is_structured_only_path(root, path):
-            title = _file_title(root / path)
+            try:
+                title = _file_title(root / path)
+            except OSError:
+                continue
         if (
             obsidian_links.basename_key(path) in names or path in claimants
             or vault.wikilink_keys(path, title)[2] in titles
@@ -130,14 +153,12 @@ def _files(conn, root: Path, names: set[str], titles: set[str], claimants: set[s
 
 
 def _file_title(path: Path) -> str | None:
-    try:
-        info = os.stat(path)
-    except OSError:
-        return None
+    info = os.stat(path)
     return _title_at(str(path), info.st_mtime_ns, info.st_size)
 
 
-@functools.lru_cache(maxsize=8192)
+#: Each pass asks for every raw item in turn, so a memo with fewer places than items would keep none of them.
+@functools.lru_cache(maxsize=ownership._OWNERSHIP_MEMO_MAX)
 def _title_at(path: str, _mtime_ns: int, _size: int) -> str | None:
     """The title of a file as it stands, kept until the file changes."""
     return vault.WikilinkResolver.read_title(Path(path))
PATCH
source_of resident <<'PATCH'
diff --git a/src/evermatter/context_pack.py b/src/evermatter/context_pack.py
index aea2f7b8e2..38eb617819 100644
--- a/src/evermatter/context_pack.py
+++ b/src/evermatter/context_pack.py
@@ -609,6 +609,60 @@ def _in_fill_order(units: list[semantic_units.SemanticUnit]) -> list[semantic_un
 # ----------------------------- neighbourhood -----------------------------
 
 
+class _PackLinks:
+    """Resolves the links of one pack: those in its pages' bodies and those to the pages that replace them.
+
+    With the store, one resolver over the pages that these links can name serves both. Its cost follows these links
+    and the pages that share a name with one, and also the files that the store does not own, whose names have no
+    key. It stops at the pack's deadline.
+    """
+
+    def __init__(self, vault_root: Path, pages: Sequence[ParsedPage], expired: Callable[[], bool] | None) -> None:
+        self._vault_root = vault_root
+        self._pages = pages
+        self._expired = expired or (lambda: False)
+        self._made: vault_module.WikilinkResolver | None = None
+        self._asked = False
+
+    def resolver(
+        self, visible: Callable[[str], bool] | None, *, borrow: bool, schedule_rebuild: bool = True,
+    ) -> tuple[vault_module.WikilinkResolver | None, bool]:
+        """The resolver, and whether what the links name is unknown now.
+
+        It holds pages that a reader may not see, so each lookup takes the reader's view. A file-mode vault lends
+        the resident resolver to a caller that may only `borrow`, and None to one that builds its own.
+        """
+        from . import lexstore
+
+        if not lexstore.store_rows_serve(self._vault_root):
+            if not borrow:
+                return None, False
+            resident = find_module.borrow_query_resolver(
+                self._vault_root, visible, schedule_rebuild=schedule_rebuild
+            )
+            return resident, resident is None
+        if not self._asked:
+            self._asked = True
+            self._made = self._from_store()
+        return self._made, self._made is None
+
+    def _from_store(self) -> vault_module.WikilinkResolver | None:
+        from . import epistemic_graph
+        from .vault_store import link_names
+        from .vault_store import read as store_read
+
+        targets = {target for page in self._pages for target in find_results.wikilink_targets(page.body)}
+        targets.update(
+            link for page in self._pages for raw in page.superseded_by for link in epistemic_graph.frontmatter_links(raw)
+        )
+        try:
+            return link_names.resolver_for(self._vault_root, targets, self._expired)
+        except OpError as error:
+            if error.code != store_read.DERIVED_BEHIND:
+                raise
+            return None
+
+
 def _neighborhood(
     vault_root: Path,
     packed_pages: list[ParsedPage],
@@ -618,6 +672,7 @@ def _neighborhood(
     # Required: a view built without the request's declared purpose admits what a purpose rule withholds.
     purpose: str | None,
     deadline_reached: Callable[[], bool] | None = None,
+    links: _PackLinks | None = None,
 ) -> tuple[list[dict], int, list[str]]:
     """1-hop inbound+outbound wikilink neighbours of the packed notes, packed notes
     excluded, ranked by co-citation (distinct packed notes linked), capped.
@@ -628,9 +683,11 @@ def _neighborhood(
     view is built under the `purpose` the request declares, as the hits' view is:
     a rule that withholds a page only for a purpose must withhold it here too.
 
-    A server request never builds the inbound index or the link resolver: it
-    borrows the published ones, and on a miss leaves that side's neighbours out
-    and records demand for the background owner. A stale edge costs nothing here,
+    A store-mode vault answers both sides from the store's rows, without a map
+    of every page (`_PackLinks`). In a file-mode vault a server
+    request never builds the inbound index or the link resolver: it borrows the
+    published ones, and on a miss leaves that side's neighbours out and records
+    demand for the background owner. A stale edge costs nothing here,
     because every neighbour is re-checked live below and no link context leaves
     this function.
     """
@@ -661,12 +718,13 @@ def _neighborhood(
     # Without a watcher owner (an offline caller) nothing would recover the
     # index or the resolver, so that caller keeps the synchronous lookups.
     borrow = vault_module.inbound_recovery_available(vault_root)
-    resolver = find_module.borrow_query_resolver(vault_root, **view) if borrow else None
+    links = links or _PackLinks(vault_root, packed_pages, deadline_reached)
+    resolver, unknown = links.resolver(visible, borrow=borrow)
     incomplete: list[str] = []
     for page in packed_pages:
         if deadline_reached is not None and deadline_reached():
             return [], 0, incomplete
-        if borrow and resolver is None:
+        if unknown:
             if OUTBOUND_INCOMPLETE_TRUNCATION not in incomplete:
                 incomplete.append(OUTBOUND_INCOMPLETE_TRUNCATION)
         else:
@@ -765,7 +823,7 @@ def _wikilink_target(raw: str) -> str:
 
 def _supersession_edges(
     vault_root: Path, packed_pages: list[ParsedPage], deadline_reached: Callable[[], bool],
-    *, purpose: str | None = None,
+    *, purpose: str | None = None, links: _PackLinks | None = None,
 ) -> list[dict]:
     """Recorded supersession edges among the set, read straight from frontmatter."""
     from . import epistemic_graph
@@ -774,7 +832,8 @@ def _supersession_edges(
     if not any(page.superseded_by for page in packed_pages):
         return []
     visible = egress.reader_view(vault_root, purpose=purpose)
-    resolver = find_module.borrow_query_resolver(vault_root, visible, schedule_rebuild=False)
+    links = links or _PackLinks(vault_root, packed_pages, deadline_reached)
+    resolver, _unknown = links.resolver(visible, borrow=True, schedule_rebuild=False)
     by_canon = {corpus_aware._canon(p.rel_path): p.rel_path for p in packed_pages}
     edges: list[dict] = []
     for page in packed_pages:
@@ -1337,12 +1396,13 @@ def assemble_pack(
                     f"{plan.page.rel_path}: {plan.dropped_fields} semantic-unit field value(s) omitted by bounds"
                 )
 
+    links = _PackLinks(vault_root, packed_pages, deadline_reached)
     neighborhood: list[dict] = []
     if not deadline_reached():
         with find_module._span(timings, "pack.neighborhood"):
             neighborhood, n_dropped, incomplete = _neighborhood(
                 vault_root, packed_pages, max_neighbors, under_strip=under_strip,
-                purpose=purpose, deadline_reached=deadline_reached,
+                purpose=purpose, deadline_reached=deadline_reached, links=links,
             )
         truncation.extend(incomplete)
         if n_dropped > 0:
@@ -1356,7 +1416,7 @@ def assemble_pack(
     if not deadline_reached():
         with find_module._span(timings, "pack.tension"):
             superseded = _supersession_edges(
-                vault_root, packed_pages, deadline_reached, purpose=purpose
+                vault_root, packed_pages, deadline_reached, purpose=purpose, links=links
             )
             measured = _tension_pairs(vault_root, packed_pages, max_tension, deadline_reached)
     tension, t_dropped = measured.pairs, measured.dropped
diff --git a/src/evermatter/vault.py b/src/evermatter/vault.py
index 06e0aca14d..cd10541f34 100644
--- a/src/evermatter/vault.py
+++ b/src/evermatter/vault.py
@@ -11820,24 +11820,41 @@ class WikilinkResolver:
         vault_root: Path,
         entries: Iterable[tuple[str, str | None]],
     ) -> WikilinkResolver:
-        """Build resolver maps from already-read paths/titles without I/O."""
-        resolver = cls.from_maps(
-            vault_root,
-            full_paths=(),
-            kb_stripped=(),
-            stems={},
-            titles={},
-            candidates_by_key={},
-            link_index={},
-        )
+        """Build resolver maps from already-read paths/titles without I/O.
+
+        The maps are those that `_add_entry` gives for each entry in turn. Each bucket is sorted once, so
+        many pages with one title cost no sort for each of them.
+        """
         normalized = sorted(
             (str(rel_path).replace("\\", "/").lstrip("/"), *_keyed_title(title))
             for rel_path, title in entries
         )
-        for rel_path, title_lower, display in normalized:
+        stems: dict[str, list[str]] = {}
+        titles: dict[str, list[str]] = {}
+        link_index: dict[str, list[str]] = {}
+        candidates: dict[str, list[WikilinkCandidate]] = {}
+        # A path that comes twice counts once, with its last title.
+        for rel_path, (title_lower, display) in {path: titled for path, *titled in normalized}.items():
             request_budget.checkpoint()
-            resolver._add_entry(rel_path, title_lower, display)
-        return resolver
+            no_ext, stem, _title = wikilink_keys(rel_path, None)
+            candidates.setdefault(no_ext, []).append(
+                WikilinkCandidate(rel_path, title_lower, display if title_lower else None)
+            )
+            stems.setdefault(stem, []).append(no_ext)
+            if obsidian_links.visible(rel_path):
+                link_index.setdefault(obsidian_links.basename_key(rel_path), []).append(rel_path)
+            if title_lower:
+                titles.setdefault(title_lower, []).append(no_ext)
+        return cls.from_maps(
+            vault_root,
+            full_paths=candidates,
+            kb_stripped=map(managed_relative, candidates),
+            stems={key: tuple(sorted(group)) for key, group in stems.items()},
+            titles={key: tuple(sorted(group)) for key, group in titles.items()},
+            # `normalized` is in the order of the paths, as each of these groups must be.
+            candidates_by_key={key: tuple(group) for key, group in candidates.items()},
+            link_index={key: tuple(sorted(group)) for key, group in link_index.items()},
+        )
 
     def _build(self) -> None:
         from . import find_corpus, foreground_priority, runtime_resources
diff --git a/src/evermatter/vault_store/link_names.py b/src/evermatter/vault_store/link_names.py
new file mode 100644
index 0000000000..4d0bfc9b16
--- /dev/null
+++ b/src/evermatter/vault_store/link_names.py
@@ -0,0 +1,164 @@
+"""The pages that a few links can name, read by key from the store's own rows.
+
+A resolver over every page keeps the vault's path, title and stem maps in memory, and each commit makes
+it build again. A reader that resolves the links of a few pages needs only the pages that share a name
+with one of those links. This module reads those pages and gives them to the one resolver
+(`vault.WikilinkResolver`), so the links resolve by the same rule, and to the same pages, as over the
+maps of the whole vault.
+"""
+
+from __future__ import annotations
+
+import functools
+import json
+import os
+from collections.abc import Callable, Iterable
+from pathlib import Path
+
+from .. import (
+    find_corpus,
+    held_fs,
+    lexstore,
+    obsidian_links,
+    prior_claims,
+    recall_policy,
+    request_budget,
+    vault,
+)
+from ..governance import trusted_views
+from ..kbdir import managed_join
+from . import derivation, ownership, read, rederive
+
+
+def resolver_for(
+    vault_root: Path, targets: Iterable[str], expired: Callable[[], bool] = lambda: False,
+) -> vault.WikilinkResolver | None:
+    """A resolver that answers for the link texts in ``targets`` as one over every page does.
+
+    It holds each page that a step of the resolution could match for one of them: by path, file name,
+    title, a path that the page left, or Obsidian's rule. A page whose rows trail its stored bytes
+    counts with the title that those bytes give. It says nothing about any other link.
+
+    Its pages are the vault's, not a reader's: each lookup in it takes the reader's view.
+
+    A title follows the catalogue. So a folder that is opened again answers by title once its rows exist, a file
+    that is no UTF-8 text counts for nothing, and a file that waits to become the store's page counts by its title.
+
+    `expired` is asked between the steps and at each file that the store does not own. Once it is true the answer
+    is None, because a resolver without some of the pages could name a wrong one.
+
+    Raises ``VAULT_STORE_DERIVED_BEHIND`` while an older build's rows are not all derived, or while more
+    pages wait for their rows than one check reads.
+    """
+    root = Path(vault_root)
+    with read.snapshot(root) as view:
+        conn = view.connection
+        if (
+            rederive.owner_schema_behind(conn, required_version=rederive.TITLE_CONTACT_OWNER_VERSION)
+            or not lexstore.catalogue_schema_current(conn)
+        ):
+            raise read.derived_behind()
+        names, titles, claimants = _wanted(root, targets)
+        listed = find_corpus.stored_page_lister("vault")
+        paths = {path for name in names for path in read.page_name_paths(root, view, name)}
+        found: dict[str, str | None] = dict.fromkeys(
+            path for path in paths | view.held_pages(claimants) if listed(path)
+        )
+        found.update(_catalogued(conn, "path", found))
+        found.update(_catalogued(conn, "title_key", titles))
+        files = _files(conn, root, names, titles, claimants, expired)
+        if files is None:
+            return None
+        found.update(files)
+        # The rows of a waiting page describe older bytes, so its stored bytes decide its title.
+        waiting = derivation.underived_parsed(
+            conn, None, "link_title", lambda rel, raw: (vault.display_title_from_bytes(raw, rel),),
+        )
+        for path, given in waiting.items():
+            found.pop(path, None)
+            if given is not None and listed(path) and (
+                obsidian_links.basename_key(path) in names or path in claimants
+                or vault.wikilink_keys(path, given[0])[2] in titles
+            ):
+                found[path] = given[0]
+    if expired():
+        return None
+    return vault.WikilinkResolver.from_entries(root, found.items())
+
+
+def _wanted(root: Path, targets: Iterable[str]) -> tuple[set[str], set[str], set[str]]:
+    """The file name keys and the title keys that ``targets`` can match, and the pages that left a path they name."""
+    names: set[str] = set()
+    titles: set[str] = set()
+    claimants: set[str] = set()
+    claims = prior_claims.current(root)
+    for page in {vault.wikilink_page_key(vault.split_wikilink_target(target)[0]) for target in targets}:
+        if not page:
+            continue
+        leaf = page.rsplit("/", 1)[-1]
+        # Obsidian's rule drops one more `.md` than a path or a stem does, and the blanks that a slash left.
+        names.update((held_fs.vault_name_key(leaf), obsidian_links.basename_key(page.strip())))
+        titles.add(vault.title_key(page))
+        for key in (page, managed_join(page)):
+            claimants.update(claims.claimants(key))
+        if "/" not in page:
+            claimants.update(claims.stem_claimants(page))
+    return names, titles, claimants
+
+
+def _catalogued(conn, key: str, values: Iterable[str]) -> list[tuple[str, str | None]]:
+    """The path and title of each catalogued vault page whose name row holds one of ``values`` in ``key``."""
+    rows = lexstore.lexical_source(conn, "wikilink_keys")
+    pages = lexstore.lexical_source(conn, "pages")
+    return conn.execute(
+        f"SELECT p.path, p.title FROM json_each(?) AS v CROSS JOIN {rows} AS k ON k.{key} = v.value "  # noqa: S608
+        f"CROSS JOIN {pages} AS p ON p.path = k.path WHERE p.in_vault = 1",
+        (json.dumps(sorted(values)),),
+    ).fetchall()
+
+
+def _files(
+    conn, root: Path, names: set[str], titles: set[str], claimants: set[str], expired: Callable[[], bool],
+) -> dict[str, str | None] | None:
+    """The wanted pages among the files that the store does not own, with their titles; None once `expired`.
+
+    Their names have no folded key, so one statement passes over them, and only the wanted ones stay in
+    memory. A raw item of a structured layer has no catalogue row: its title comes from its file, which is read
+    again only after it changed. An item whose file is gone names nothing, although its row waits for the importer.
+    """
+    sources = trusted_views.source(conn, "inbound_sources")
+    stored = trusted_views.source(conn, "store_pages_meta")
+    pages = lexstore.lexical_source(conn, "pages")
+    found: dict[str, str | None] = {}
+    for path, catalogued, title in conn.execute(
+        f"SELECT s.path, p.path IS NOT NULL, p.title FROM {sources} AS s LEFT JOIN {pages} AS p ON p.path = s.path "  # noqa: S608
+        f"WHERE NOT EXISTS (SELECT 1 FROM {stored} AS o WHERE o.path = s.path)"
+    ):
+        request_budget.checkpoint()
+        if expired():
+            return None
+        if ownership.classify(path) is ownership.Ownership.PAGE or not read.walk_member(path):
+            continue
+        if not catalogued and recall_policy.is_structured_only_path(root, path):
+            try:
+                title = _file_title(root / path)
+            except OSError:
+                continue
+        if (
+            obsidian_links.basename_key(path) in names or path in claimants
+            or vault.wikilink_keys(path, title)[2] in titles
+        ):
+            found[path] = title
+    return found
+
+
+def _file_title(path: Path) -> str | None:
+    info = os.stat(path)
+    return _title_at(str(path), info.st_mtime_ns, info.st_size)
+
+
+#: Each pass asks for every raw item in turn, so a memo with fewer places than items would keep none of them.
+@functools.lru_cache(maxsize=ownership._OWNERSHIP_MEMO_MAX)
+def _title_at(path: str, _mtime_ns: int, _size: int) -> str | None:
+    """The title of a file as it stands, kept until the file changes."""
+    return vault.WikilinkResolver.read_title(Path(path))
PATCH
in_source() {  # in_source NAME PART-ARGS
  cd "$T/$1" && export PYTHONPATH="$T/$1/src:$T/$1/tests:$T/$1/benchmarks"; shift
  part "$@"
  cd "$W" && export PYTHONPATH="$W/src:$W/tests:$W/benchmarks"
}
again() {  # what failed in the last part, once more on this source and on the one without the links
  [ -s /tmp/failed.txt ] || return 0
  local tests kept=$BAD; mapfile -t tests < <(head -20 /tmp/failed.txt)
  part "$1, the failures alone" 600 "${tests[@]}"
  in_source resident "$1, the failures on the source before" 600 "${tests[@]}"
  BAD=$kept
}
export PYTHONPATH="$W/src:$W/tests:$W/benchmarks"
part "links of a pack" 900 -n 4 tests/test_pack_neighbours_by_key.py
part "neighbours" 2400 -n 4 --dist loadfile $(ls tests/test_context_pack.py tests/test_deep_pack_reads_its_pages.py tests/test_pack_*.py tests/test_frontmatter_link_targets.py \
  tests/test_coverage_flags_caller_view.py tests/test_records_recall_graph.py; grep -lE "WikilinkResolver|from_entries" tests/test_*.py | grep -v test_pack_neighbours | sort -u)
again neighbours
part "guards" 900 -n 4 --dist loadfile $(grep -vE '^(#|$)' tests/pr_guard_modules.txt | tr '\n' ' ')
again guards
command -v node > /dev/null || { echo "NO NODE: the strict gate did not run"; BAD="$BAD [no node]"; }
if command -v node > /dev/null; then
  . infra/tool-versions.env; node scripts/openspec_strict_gate.mjs -- npm exec --yes @fission-ai/openspec@$OPENSPEC_VERSION -- > /tmp/gate.txt 2>&1; code=$?; echo "== strict gate: exit $code"; tail -5 /tmp/gate.txt | cut -c1-300
  [ "$code" = 0 ] || BAD="$BAD [strict gate]"
  "$PY" scripts/check_openspec_archive_discipline.py > /tmp/gate.txt 2>&1; code=$?; echo "== archive discipline: exit $code"; tail -3 /tmp/gate.txt | cut -c1-300
  [ "$code" = 0 ] || BAD="$BAD [archive discipline]"
fi

"$PY" -m ruff check src/evermatter/context_pack.py src/evermatter/vault.py src/evermatter/vault_store/link_names.py tests/test_pack_neighbours_by_key.py 2>&1 | tail -4
cat > "$T/plant.py" <<'PY'
import subprocess
import sys
from pathlib import Path

LINKS, PACK = "src/evermatter/vault_store/link_names.py", "src/evermatter/context_pack.py"
FAULTS = {
    "a page in the trash counts by its name": (LINKS, "view.held_pages(claimants) if listed(path)", "view.held_pages(claimants)", "trash"),
    "a page in the trash counts by its title": (LINKS, " WHERE p.in_vault = 1", "", "trash"),
    "a waiting page keeps its old title": (LINKS, "found.pop(path, None)", "pass", "waiting"),
    "a replaced-by link counts hidden pages": (PACK, "raw, vault_root, resolver=resolver, visible=visible", "raw, vault_root, resolver=resolver, visible=None", "hidden"),
    "an item whose file is gone counts": (LINKS, "            except OSError:\n                continue", "            except OSError:\n                title = None", "gone"),
    "blanks beside a slash stay": (LINKS, "basename_key(page.strip())", "basename_key(leaf)", "blanks"),
    "the deadline is not asked at an item": (LINKS, "        if expired():\n            return None\n        if ownership", "        if ownership", "deadline"),
    "each side makes its resolver": (PACK, "purpose=purpose, links=links\n", "purpose=purpose\n", "deadline"),
    "the buckets are not sorted": ("src/evermatter/vault.py", "stems={key: tuple(sorted(group))", "stems={key: tuple(group)", "grew"),
}
missed = 0
for name, (file, old, new, pick) in FAULTS.items():
    path = Path(file)
    text = path.read_text()
    assert text.count(old) == 1, name
    path.write_text(text.replace(old, new))
    try:
        run = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--tb=line", "-rfE",
                              "tests/test_pack_neighbours_by_key.py", "-k", pick], capture_output=True, text=True, timeout=400).stdout
    finally:
        path.write_text(text)
    missed += " failed" not in run.splitlines()[-1]
    print("PLANTED", name, "->", run.splitlines()[-1])
    print("\n".join("   " + line[:220] for line in run.splitlines() if line.startswith(("FAILED", "ERROR"))))
sys.exit(missed)
PY
"$PY" "$T/plant.py" || BAD="$BAD [a planted fault was missed]"
git diff --stat -- src
cat > "$T/test_measure.py" <<'PY'
'''Time and memory of the links of one pack, with many raw items and many pages of one title.'''
import gc
import re
import time
from pathlib import Path

import pytest
from test_pack_neighbours_by_key import KB, RAW, _commit, _file, _prepare, _text, coordinator_url, store  # noqa: F401

import evermatter
from evermatter import commands, context_pack
from evermatter import vault as vault_module
from evermatter.governance.principal import library_scope
from evermatter.vault_store import read, write

ITEMS, SHARED = 9000, 6000


def status(name):
    return int(re.search(name + r":\s+(\d+)", Path("/proc/self/status").read_text())[1]) / 1024


@pytest.mark.timeout(2000)
def test_measure(store, monkeypatch):  # noqa: F811
    lines = []
    for at in range(ITEMS):
        _file(store, f"{RAW}/item-{at}.md", _text(f"Item {at}", "A raw item. " * 20))
    for at in range(SHARED):
        _file(store, f"{KB}/Notes/Shared/page-{at}.md", _text("Shared title", "Water."))
    paths = [f"{KB}/Notes/packed-{at}.md" for at in range(5)]
    for at, path in enumerate(paths):
        front = {"superseded_by": "'[[packed-1]]'"} if at == 0 else {}
        _file(store, path, _text(f"Packed {at}", f"See [[Shared title]], [[packed-{(at + 1) % 5}]] and [[linked-{at}]].", **front))
        _file(store, f"{KB}/Notes/linked-{at}.md", _text(f"Linked {at}", "Stone."))
    _prepare(store)
    spent = {}
    for name in ("_neighborhood", "_supersession_edges"):
        def timed(*args, _real=getattr(context_pack, name), _name=name, **kwargs):
            at = time.perf_counter()
            result = _real(*args, **kwargs)
            spent[_name] = (time.perf_counter() - at) * 1000
            return result
        monkeypatch.setattr(context_pack, name, timed)
    reads, real = [], vault_module.WikilinkResolver.read_title
    monkeypatch.setattr(vault_module.WikilinkResolver, "read_title", staticmethod(lambda path: reads.append(1) or real(path)))

    def reply(label):
        gc.collect()
        before = status("VmRSS")
        Path("/proc/self/clear_refs").write_text("5")
        reads.clear()
        with library_scope(), read.request_snapshot(store):
            pack = commands.deep_engine_reply(store, {"hits": []}, paths)["pack"]
        lines.append(f"{label}: links {spent['_neighborhood']:.0f} ms, replaced-by {spent['_supersession_edges']:.0f} ms, peak {status('VmHWM') - before:.1f} MiB, "
                     f"kept {status('VmRSS') - before:.1f} MiB, {len(reads)} title files read, {len(pack['neighborhood'])} neighbours, "
                     f"{len(pack['contradictions']['superseded'])} replaced-by, {[line for line in pack['truncation'] if 'neighbours' in line]}")
    try:
        for turn in ("first", "second", "third", "fourth"):
            reply(turn)
        _commit(store, puts=(write.PagePut(f"{KB}/Notes/linked-0.md", _text("Linked 0", "Sand.").encode()),))
        reply("after a save")
        reply("after a save, again")
    finally:
        print("\nMEASURED source " + str(Path(evermatter.__file__).parents[2].name))
        for line in lines:
            print("MEASURED " + line)
PY
for source in resident reviewed; do cp "$T/test_measure.py" "$T/$source/tests/test_measure_links.py"; cp tests/test_pack_neighbours_by_key.py "$T/$source/tests/"; done
# The resident source has no module for the names, and the measurement needs none.
sed -i 's/import derivation, link_names, read, write/import derivation, read, write/' "$T/resident/tests/test_pack_neighbours_by_key.py"
cp "$T/test_measure.py" tests/test_measure_links.py
part "measured after" 2000 -s tests/test_measure_links.py
in_source reviewed "measured as reviewed" 2000 -s tests/test_measure_links.py
in_source resident "measured with a resolver over every page" 2000 -s tests/test_measure_links.py
rm -f tests/test_measure_links.py
echo "NOT AS EXPECTED IN ALL:${BAD:- nothing}"
[ -z "$BAD" ]
