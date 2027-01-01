"""Compare complete multilingual search replies and recall packets.

Run with PYTHONPATH=tests uv run python -m pytest -p conftest -s native/test_equal_many_languages.py.
EVERMATTER_LANGUAGES_SEED changes the corpus and questions; EVERMATTER_LANGUAGES_ROUNDS adds requests (raise the pytest timeout with -o timeout=SECONDS).
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import unicodedata
from collections import Counter

import pytest
from _public_call import public_call
from test_read_page_parity import (
    built_engine,  # noqa: F401
    call,
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    store_vault,
)
from test_recall_parity import at_one_time, difference, engine_recall, indexed, seed, warmed
from test_search_parity import engine_search, python_search, serving, settled

from evermatter import commands, due_state, episode_nudge, init, kbdir, read_engine_client, readiness
from evermatter.collection_store import capability

# Each invented note has its own title, an observation and a question a reader might ask.
NOTES = (
    ("et", "Võõra mõisa küünal", "Õhtul viidi küünal põhjakambrisse.", "Kuhu viidi võõra mõisa küünal?"),
    ("fi", "Hämärän yön lyhty", "Lyhty siirrettiin yön ajaksi varastoon.", "Minne hämärän yön lyhty vietiin?"),
    ("de", "Prüfung der Gläser", "Die Gläser stehen draußen an der Straße.", "Wo stehen die Gläser für die Prüfung?"),
    ("fr", "Étiquettes du café", "L’équipe a déplacé les étiquettes près de l’entrée.", "Où sont les étiquettes du café ?"),
    ("ru", "Ёмкость для сирени", "Ёмкость поставили около синей двери.", "Где ёмкость для сирени?"),
    ("el", "Φάκελος με σφραγίδες", "Έβαλαν τον φάκελο δίπλα στη σκάλα.", "Πού είναι ο φάκελος με τις σφραγίδες;"),
    ("tr", "İğneli ışık ölçümü", "Ölçüm için ışık düzeyi düşürüldü.", "İğneli ışık ölçümü nasıl yapıldı?"),
    ("ar", "صندوق الألوان", "وُضِع صندوق الألوان بجانب النافذة.", "أين وُضِع صندوق الألوان؟"),
    ("he", "מַפַּת המחסן", "מַפַּת המחסן נשארה על הדלת.", "איפה נמצאת מַפַּת המחסן?"),
    ("hi", "नीले दीपक की जाँच", "नीले दीपक को खिड़की के पास रखा गया।", "नीले दीपक को कहाँ रखा गया?"),
    ("zh", "陶铃试验", "陶铃放在窗边，等晾干再试。", "陶铃试验什么时候开始？"),
    ("ja", "灯籠の組み立て", "ガラスの覆いは棚に置いた。", "灯籠のガラスはどこにある？"),
    ("ko", "나무 등잔 점검", "등잔은 창가 선반에 놓았다.", "나무 등잔은 어디에 있나요?"),
)


def corpus(rng: random.Random) -> tuple[dict[str, str], list[tuple[str, str, str, str]]]:
    first, second = rng.sample(NOTES, 2)
    mixed = ("mixed", f"{first[1]} · {second[1]}", f"{first[2]} {second[2]}", f"{first[3]} {second[3]}")
    pages, subjects = {}, []
    for number, (language, title, body, question) in enumerate(rng.sample([*NOTES, mixed], len(NOTES) + 1), 1):
        form = rng.choice(("NFC", "NFD"))
        title, body = (unicodedata.normalize(form, text) for text in (title, body))
        label = f"{rng.randint(100, 999)}".translate(str.maketrans("0123456789", "０１２３４５６７８９"))
        path = f"Knowledge Base/Notes/Insights/{number:02d}-{title}.md"
        pages[path] = (
            f"---\ntype: insight\nexomem_id: 00000000-0000-4000-8000-{number:012d}\n"
            f"title: {json.dumps(title, ensure_ascii=False)}\nstatus: active\nupdated: 2025-02-04\n---\n\n"
            f"# {title}\n\n{body} {label} 🪔\n\n## Observations\n- [finding] {body}\n"
        )
        subjects.append((language, title, question, label))
    return pages, subjects


def requests(rng: random.Random, subjects: list[tuple[str, str, str, str]], rounds: int):
    for round_number in range(rounds):
        for language, title, question, label in rng.sample(subjects, len(subjects)):
            text = (title, f"{question}\u00a0{label} 🪔", f"{title} {label}", question)[round_number % 4]
            form = ("NFC", "NFD")[(round_number + round_number // 4) % 2]
            text = unicodedata.normalize(form, rng.choice((text, text.upper(), text.lower())))
            if language in {"ar", "he", "mixed"} and round_number % 4 == 1:
                text = f"\u2067{text}\u2069"
            yield language, "search_memory", {
                "query": text, "options": rng.choice(({}, {"rerank": False}, {"categories": ["findings"]})),
                "detail": rng.choice(("compact", "full")), "limit": rng.choice((1, 3, 10)),
            }
            yield language, "recall_context", {"turn": text, "max_chars": rng.choice((500, 1400, 4000, 8000))}


@pytest.mark.parametrize("engine", [1 << 30], indirect=True)
def test_equal_many_languages(engine, tmp_path, monkeypatch, coordinator_url):  # noqa: F811
    start = int(os.environ.get("EVERMATTER_LANGUAGES_SEED", "1729"))
    rounds = int(os.environ.get("EVERMATTER_LANGUAGES_ROUNDS", "2"))
    rng = random.Random(start)
    pages, subjects = corpus(rng)
    monkeypatch.setattr(init, "NEW_VAULT_LAYOUT", kbdir.Layout.NESTED)
    monkeypatch.delenv("EVERMATTER_DISABLE_CORPUS_CACHE", raising=False)
    packets = []
    finish = commands._in_emitted_scheme

    def finished(packet):
        packet = finish(packet)
        packets.append(packet)
        return packet

    monkeypatch.setattr(commands, "_in_emitted_scheme", finished)
    counts, refused, failures = Counter(), Counter(), []
    with store_vault(tmp_path, monkeypatch, coordinator_url) as root:
        monkeypatch.setattr(capability, "RELEASED", capability.RELEASED | {capability.RECORDS_SUMMARY_V1})
        binary = read_engine_client.ReadEngineClient(engine[1])
        binary.reopen_store(1)

        async def compare():
            async with serving() as client:
                # One public save makes the queue the engine consults for pending writes.
                await call(client, "create_note", {
                    "title": "Kiln register", "type": "insight", "unlinked_reason": "standalone",
                    "content": "The glaze dried overnight.\n\n## Observations\n- [finding] The kiln stayed cool.",
                })
                await asyncio.to_thread(seed, root, pages)
                await settled(root, pages)
                await asyncio.to_thread(due_state.reconcile, root)
                await asyncio.to_thread(indexed, root)
                await asyncio.to_thread(warmed, root)
                for language, op, args in requests(rng, subjects, rounds):
                    if op == "search_memory":
                        oracle = await python_search(client, args)
                        result = await asyncio.to_thread(engine_search, binary, root, args)
                    else:
                        packets.clear()
                        episode_nudge.reset_state()
                        reply = await client.call_tool(*public_call(op, args), raise_on_error=False)
                        assert not reply.is_error and packets, (args, reply)
                        oracle = packets[-1]
                        result = await asyncio.to_thread(engine_recall, binary, root, args)

                    if result.served:
                        actual = at_one_time(oracle, result.reply) if op == "recall_context" else result.reply
                        if delta := difference(oracle, actual):
                            failures.append((language, op, args, delta))
                        else:
                            counts[op, "equal"] += 1
                            if op == "search_memory" and oracle.get("hits"):
                                counts[op, "equal_with_hits"] += 1
                    else:
                        assert result.status == "not_served" and result.reason, (op, args, result)
                        refused[op, result.reason] += 1
                    counts[op, "asked"] += 1

        readiness.reset()
        try:
            asyncio.run(compare())
        finally:
            readiness.reset()
            print(f"seed={start} counts={dict(counts)} handbacks={dict(refused)} differences={len(failures)}")
    assert not failures, "\n".join(f"{lang} {op} {args!r}\n{delta}" for lang, op, args, delta in failures[:12])
    assert counts["search_memory", "equal_with_hits"] and counts["recall_context", "equal"], (counts, refused)
