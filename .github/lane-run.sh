cd "$W"
cat > "$T/compare.py" <<'END_OF_COMPARE'
"""One line for each page: its cut and its calls to the encoder, or the refusal. Run on two sources and compare."""
import hashlib, os, sys, tempfile
from pathlib import Path
import numpy as np
os.environ["EVERMATTER_SEMANTIC_SEGMENTS"] = "1"
from evermatter import embeddings, find_corpus, runtime_resources as rr
root = Path(tempfile.mkdtemp())
REL = "Knowledge Base/Notes/talk.md"
calls = []
def embed(texts, *, is_query=False):
    calls.append(hashlib.sha256("\0".join(texts).encode()).hexdigest()[:8])
    return np.stack([np.random.default_rng(int(hashlib.sha256(t.encode()).hexdigest()[:12], 16)).standard_normal(1024, dtype=np.float32) for t in texts])
embeddings.embed_texts = embed
SAID = {"short": "yes {n}", "spoken": "[Ann]: the pilot reads mark {n} of the harbour chart aloud",
        "wide": "слово " * 8 + "{n}", "long": "word " * 60 + "{n}", "emoji": "\U0001F600 we meet {n}"}
HEADS = {"plain": "", "headings": "## Notes\n\nA summary.\n\n### Part\n\nText.\n\n", "origin": "<!-- exomem-origin:v2 -->\n\n",
         "statements": "- [decision] we [[meet]] again #plan\n" * 40}
for head, intro in HEADS.items():
    for kind, said in SAID.items():
        for count in (7, 8, 9, 40, 300, 1000, 1500, 2000, 2500, 3000, 3300, 3500, 3700, 3900, 4200, 5000, 9000):
            body = "".join(f"[{s // 3600}:{s // 60 % 60:02}:{s % 60:02}] {said.format(n=s)}\n" for s in range(0, 5 * count, 5))
            source = (f"---\ntype: note\ntitle: Talk\nmedia_type: audio\n---\n\n{intro}## Extracted text\n\n{body}").encode()
            calls.clear()
            try:
                with rr.model_work("bulk"), rr.parser_preparation(len(source)) as p:
                    p.reserve_source(len(source)); p.hold(source, vectors=True)
                    page = find_corpus.parse_page(root / REL, 1.0, root, content=source, resolved_relative=REL)
                    p.check_page(page, vector_dim=0)
                    if hasattr(embeddings, "_chunks_within_reservation"):
                        chunks = embeddings._chunks_within_reservation(root, page, p, vector_dim=1024)
                    else:
                        chunks = embeddings._chunks_for_page(root, page, allow_encode=False)
                        if chunks is None:
                            p.check_page(page, vector_dim=1024)
                            chunks = embeddings._chunks_for_page(root, page)
                    held = p.reserved
                got = f"{len(chunks)} {hashlib.sha256(chr(0).join(chunks).encode()).hexdigest()[:12]} encodes {len(calls)} {hashlib.sha256(''.join(calls).encode()).hexdigest()[:8]} charge {held}"
            except rr.PreparationBudgetExceeded:
                got = "refused"
            print(head, kind, count, got, flush=True)
END_OF_COMPARE
export EVERMATTER_DISABLE_WARMUP=1 EVERMATTER_DISABLE_EMBEDDINGS=1 EVERMATTER_DISABLE_MEDIA_EXTRACTION=1 EVERMATTER_DISABLE_CLIP=1
export RUNNER_TEMP=${RUNNER_TEMP:-$T}; export GITHUB_PATH=${GITHUB_PATH:-$T/path}; bash scripts/ci-install-age.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/age:$PATH"
bash scripts/ci-install-restic.sh >/dev/null 2>&1; export PATH="$RUNNER_TEMP/restic:$PATH"
F="tests/test_semantic_segments.py tests/test_embedding_vector_reuse.py tests/test_vault_store_embeddings.py tests/test_semantic_drain.py tests/test_long_pages_get_vectors.py"
N="tests/test_linear_link_scan.py tests/test_embedding_migration.py tests/test_deferred_work_drain.py tests/test_embedding_streaming_builds.py tests/test_fast_ack_visibility.py tests/test_deferred_write_advisory.py tests/test_live_embedding_bounds.py tests/test_index_sync.py tests/test_media_allowance.py tests/test_records_recall_embeddings.py tests/test_write_overlap_vectors.py tests/test_semantic_unit_embeddings.py tests/test_semantic_unit_reconcile.py tests/test_vault_store_sidecar_registry.py"
G='^(FAILED|ERROR)|^E  |passed|failed'
echo "== the wide run, new code"
python -m pytest -q -n 4 --dist worksteal --timeout 600 -p no:cacheprovider $F $N $(grep -v '^#' tests/pr_guard_modules.txt | tr '\n' ' ') 2>&1 | grep -E "$G" | cut -c1-260 | tail -40
K="long_timed or parked or admits_more or short_timed or free_capacity or short_lines or topic_scores or one_encode or busy_model or over_the_budget or cut_in_batches or stop_during_a_transcript or stop_between or save_during"
R="busy_model or topic_scores_holds or cut_in_batches or stop_during_a_transcript or stop_between or save_during or parked or keep_failing"
named() { python -m pytest -q -rA -p no:cacheprovider $F -k "$K" 2>&1 | grep -E "^(PASSED|FAILED|ERROR)|passed|failed" | grep -v "PASSED.*how_many_gaps" | cut -c1-240; }
failing() { K="$R" named | grep -v ^PASSED; }
echo "== the named tests, new code"
named
broken() { echo "== $1"; sed -i "$2" "$3"; git diff --stat | tail -1; failing; git checkout -q -- src/evermatter; }
V=src/evermatter/vault_store/vectors.py
I=src/evermatter/embedding_index.py
broken "a stop publishes nothing" 's/        flush()  # The pages finished/        pass  # The pages finished/' $V
broken "a long page waits for its batch" 's/if long_page or len(batch) >= publication/if len(batch) >= publication/' $V
broken "no end of the turn for a save" 's/save_first = (long_page or rel in renewing)/save_first = (rel in renewing)/' $V
broken "the first page saved goes first" '/plan.work.reverse()/d' $V
broken "a page saved again keeps its first place" '/named.pop(path, None)/d' $V
broken "a stop is not seen inside an encode" '/foreground_priority.check_cancelled()/d' src/evermatter/embeddings.py
broken "the charge looks at the first batch alone" 's/for end in range(span, len(sizes))/for end in range(0)/' src/evermatter/semantic_segments.py
broken "a page scored at once takes no admission" '/batch = preparation.reserve_topics/,/return _chunks/s/with runtime_resources.model_admission():/with contextlib.nullcontext() if batch is None else runtime_resources.model_admission():/' src/evermatter/embeddings.py
broken "only the count before this one takes its turn" 's/CASE WHEN attempts >= ? THEN 0 ELSE attempts END/CASE WHEN attempts > ? THEN 0 ELSE attempts END/' $I
broken "a parked page whose retry fails counts on" 's/PARKED_ATTEMPTS, _FIRST_PARKED_ATTEMPTS,$/PARKED_ATTEMPTS, PARKED_ATTEMPTS,/' $I
broken "the parked count did not go up" 's/^PARKED_ATTEMPTS = (1 << 30) + 2/PARKED_ATTEMPTS = (1 << 30) + 1/' $I
echo "== every page's cut, new source and the source of the branch below"
(cd "$T" && PYTHONPATH="$W/src" python compare.py) > "$T/new.txt" 2> "$T/new.err"; tail -3 "$T/new.err"
git checkout -q HEAD~1 -- src/evermatter && git diff --cached --stat | tail -1
(cd "$T" && PYTHONPATH="$W/src" python compare.py) > "$T/old.txt" 2> "$T/old.err"; tail -3 "$T/old.err"
python - "$T/old.txt" "$T/new.txt" <<'END_OF_COUNT'
import sys
old, new = ([line.split(" ", 3) for line in open(name)] for name in sys.argv[1:])
assert [row[:3] for row in old] == [row[:3] for row in new] and old
indexed = [(a, b) for a, b in zip(old, new) if a[3] != "refused\n"]
print(len(old), "pages;", len(indexed), "indexed below;", sum(a != b for a, b in indexed), "of those differ in cut, encodes or charge")
gained = [b for a, b in zip(old, new) if a[3] == "refused\n" and b[3] != "refused\n"]
print(len(gained), "refused below and indexed now;", sum(b[3] == "refused\n" for b in new), "refused in both")
for a, b in indexed:
    if a != b: print("DIFFERS", a, b)
for a, b in zip(old, new):
    if a[3] == "refused\n": print(*b[:3], b[3].strip())
END_OF_COUNT
echo "== the source of the branch below, tests of now"
named
