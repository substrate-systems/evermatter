set -e
uv sync --frozen -q --extra embeddings-onnx 2>&1 | tail -1
git show HEAD^:src/evermatter/semantic_segments.py > "$T/before.py"
cat > "$T/measure.py" <<'PY'
"""How long the cut of an invented timed transcript encodes, and what it holds meanwhile."""
import gc, importlib.util, os, random, resource, sys, time, tracemalloc
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from evermatter import embeddings, runtime_resources, semantic_segments as after

spec = importlib.util.spec_from_file_location("evermatter._before", sys.argv[1])
before = importlib.util.module_from_spec(spec)
spec.loader.exec_module(before)

THINGS = {
    "harbour": "lighthouse ferry pilot tide anchor jetty buoy captain chart cargo".split(),
    "garden": "tomato trellis compost seedling watering greenhouse shovel orchard pruning soil".split(),
    "kitchen": "saucepan recipe oven dough pepper simmer whisk plate butter kettle".split(),
}
VERBS = "checks moves describes measures repairs compares carries records opens explains".split()


def transcript(count, seed, distinct=None):
    draw = random.Random(seed)
    spoken = []
    for number in range(count):
        things = THINGS[list(THINGS)[(number // 80) % 3]]
        a, b, c = draw.sample(things, 3)
        spoken.append(f"then she {draw.choice(VERBS)} the {a} and the {b} beside the {c} number {draw.randrange(900)}")
    if distinct:
        pool = spoken[:distinct]
        spoken = [draw.choice(pool) for _ in spoken]
    return "\n".join(f"[{after.format_ts(5 * n)}] {text}" for n, text in enumerate(spoken))


model = embeddings.get_model()
print("model", embeddings.MODEL_NAME, type(model).__name__, model.profile.quantization, model.device, "cpus", os.cpu_count(), flush=True)
os.environ["EVERMATTER_CLOUD_CELL"] = "1"
os.environ["EVERMATTER_CLOUD_RESOURCE_POLICY"] = "service-v1"
os.environ["EVERMATTER_SEMANTIC_SEGMENTS"] = "1"
embeddings.embed_texts(["warm up"] * 3)
turns = []
real = model.encode


def timed(texts, **kwargs):
    began = time.perf_counter()
    try:
        return real(texts, **kwargs)
    finally:
        turns.append((time.perf_counter() - began, len(texts)))


model.encode = timed
known, moved, calls = {}, [], []


def encode(texts):
    calls.append(len(texts))
    out = embeddings.embed_texts(texts)
    for text, row in zip(texts, out):
        if known.setdefault(text, row.tobytes()) != row.tobytes():
            moved.append(text)
    return out


def run(name, work, lines):
    gc.collect(); turns.clear(); calls.clear()
    tracemalloc.start(); began = time.perf_counter()
    result = work()
    took = time.perf_counter() - began
    peak = tracemalloc.get_traced_memory()[1]; tracemalloc.stop()
    each = sorted(t for t, _ in turns)
    print(f"{name}: {took:.1f} s in all, {1000 * took / lines:.1f} ms a line; {sum(n for _, n in turns)} texts in {len(turns)} turns; "
          f"a turn median {1000 * each[len(each) // 2]:.0f} ms, longest {1000 * each[-1]:.0f} ms, sum {sum(each):.1f} s; "
          f"calls {len(calls)}; Python and numpy peak {peak / 2**20:.2f} MiB; process peak {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024:.0f} MiB", flush=True)
    return result


def scores(module, block, *batch):
    return module._topic_scores(module.parse_timed_lines(block), encode, *batch)


def same(name, old, new):
    print(f"SAME {name}: {old == new}, largest difference {max(abs(a - b) for a, b in zip(old, new)):.3g}, {len(old)} gaps", flush=True)


short = transcript(600, 1)


def remembered(texts):
    missing = [t for t in texts if t not in known]
    if missing:
        encode(missing)
    return np.stack([np.frombuffer(known[t], dtype=np.float32) for t in texts])


def page_of(block):
    body = f"## Extracted text\n\n{block}\n"
    return SimpleNamespace(title="Recording", body=body, search_body=body, media_type="audio", frontmatter={}, media_file=None, rel_path="a.md")


root = Path(sys.argv[1]).parent


def outcome(count):
    page = page_of(transcript(count, 2))
    with runtime_resources.model_work("bulk"), runtime_resources.parser_preparation(len(page.body)) as preparation:
        try:
            preparation.hold(page.body.encode())
            preparation.check_page(page, vector_dim=0)
        except runtime_resources.PreparationBudgetExceeded:
            return "refused without vectors"
        try:
            batch = preparation.reserve_topics(page, vector_dim=1024)
        except runtime_resources.PreparationBudgetExceeded:
            return "refused with a batch"
        return "whole" if batch is None else "batched"


seen = None
for count in range(100, 6000, 10):
    now = outcome(count)
    if now != seen:
        print("from", count, "lines of", round(len(transcript(count, 2)) / count), "characters:", now)
        if now == "refused without vectors":
            most = count - 10
        seen = now
warm = page_of(transcript(20, 5))
embeddings._chunks_for_page(root, warm)
for count, block in ((600, short), (most, transcript(most, 2))):
    page = page_of(block)

    def whole_page():
        with runtime_resources.model_work("bulk"), runtime_resources.parser_preparation(len(page.body)) as preparation:
            preparation.hold(page.body.encode())
            preparation.check_page(page, vector_dim=0)
            parsed = preparation.reserved
            chunks = embeddings._chunks_within_reservation(root, page, preparation, vector_dim=1024)
            print(count, "lines: reserved before the cut", parsed, "with the cut", preparation.reserved, "chunks", len(chunks))
            print(count, "lines: Python and numpy peak of parsing and cutting", round(tracemalloc.get_traced_memory()[1] / 2**20, 2), "MiB")
            began = time.perf_counter()
            embeddings.embed_texts(chunks)
            print(count, "lines: the vectors of its chunks took", round(time.perf_counter() - began, 1), "s")
            return chunks

    chunks = run(f"{count} page inside its reservation", whole_page, count)
    print("cut as before:", chunks == [f"Recording\n\n{s}" for s in before.segment_transcript(block, embed_fn=remembered)])


wrong = checked = 0
for count, distinct in [(n, None) for n in (*range(8, 14), *range(62, 72), 128, 129, 132, 133, 200)] + [(n, d) for n in (40, 65, 129, 260) for d in (1, 3, 9)]:
    block = transcript(count, count + 7, distinct)
    lines = after.parse_timed_lines(block)
    old = before._topic_scores(lines, remembered)
    for batch in (None, 1, 2, 3, 5, 64, 65):
        checked += 1
        wrong += old != after._topic_scores(lines, remembered, batch)
print("edges and repeated lines:", checked, "comparisons,", wrong, "differ")

chunk = " ".join(transcript(40, 9).split()[:320])
turns.clear(); began = time.perf_counter()
embeddings.embed_texts([f"{n} {chunk}" for n in range(32)])
print(f"32 chunks of 320 words: {time.perf_counter() - began:.1f} s, longest turn {1000 * max(t for t, _ in turns):.0f} ms")
PY
python "$T/measure.py" "$T/before.py"
