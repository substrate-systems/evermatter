import sys, pathlib, random, uuid
v = pathlib.Path(sys.argv[1]); n = int(sys.argv[2]); r = random.Random(7)
words = "kettle lamp ladder rug oven fridge pump valve hinge drill fence gutter boiler radiator window shutter carpet drawer".split()
d = v / "Knowledge Base/Notes/Insights"; d.mkdir(parents=True, exist_ok=True)
for i in range(n):
    a, b = r.choice(words), r.choice(words); t = f"{a.title()} and {b} note {i}"; k = r.randrange(n)
    body = "\n".join(f"- [finding] The {r.choice(words)} needs care in week {r.randrange(52)} because of the {r.choice(words)}." for _ in range(6))
    dup = "Status: open\n" if i % 9 == 0 else ""
    (d / f"note-{i}.md").write_text(f"---\ntitle: {t if i % 50 else 'Spring care list'}\ntype: insight\nstatus: active\nexomem_id: {uuid.UUID(int=r.getrandbits(128), version=4)}\ncreated: 2026-0{1 + i % 9}-11\nupdated: 2026-0{1 + i % 9}-11\n---\n\n# {t}\n\n{dup}See [[note-{k}]] and [[Missing {a} page {i % 40}]].\n\n## Observations\n{body}\n")
print("pages", n)
