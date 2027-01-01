"""Compare complete recalls where a word holds an indexed name without spaces."""

import random

import pytest

from test_recall_parity import (
    built_engine,  # noqa: F401
    coordinator_url,  # noqa: F401
    engine,  # noqa: F401
    packets,  # noqa: F401
    release,  # noqa: F401
    runtime_dir,  # noqa: F401
    same_parts,
    vault_root,  # noqa: F401
)

pytestmark = [pytest.mark.timeout(550), pytest.mark.parametrize("engine", [1 << 30], indirect=True)]


def page(title, alias):
    return {
        f"Knowledge Base/Entities/Organizations/{title}.md":
            f"---\ntype: entity\nentity_type: organization\nstatus: active\naliases: [{alias}]\n---\n\n"
            f"# {title}\n\n## Summary\n\n{title} tends the sky buoys.\n",
    }


PAGES = {**page("霧帆", "ユネリ"), **page("霧帆亭", "ユネリ塔"), **page("雲雲", "กขค")}


def test_names_inside_compounds(vault_root, engine, tmp_path, packets):  # noqa: F811
    turns = ["東霧帆道", "東霧帆亭道", "東霧帆亭道 霧帆南", "東ユネリ塔", "งกขคจ", "雲雲雲"]
    same_parts(vault_root, engine, tmp_path, packets, PAGES, turns)


@pytest.mark.parametrize("part", range(4))
def test_drawn_names_inside_words(vault_root, engine, tmp_path, packets, part):  # noqa: F811
    rng = random.Random(731)
    turns = {}
    while len(turns) < 1024:
        name = rng.choice(("霧帆", "霧帆亭", "ユネリ", "ユネリ塔", "雲雲", "กขค"))
        start, stop = (0x0E01, 0x0E2F) if name == "กขค" else (0x4E00, 0x5200)
        extra = "".join(chr(rng.randrange(start, stop)) for _ in range(rng.randint(1, 5)))
        cut = rng.randrange(len(extra) + 1)
        turn = extra[:cut] + name + extra[cut:]
        if rng.randrange(3) == 0:
            turn += rng.choice((" ", "、", "")) + name[:2] + extra
        turns[turn] = None
    same_parts(vault_root, engine, tmp_path, packets, PAGES, list(turns)[part::4])


def test_script_and_particle_boundaries(vault_root, engine, tmp_path, packets):  # noqa: F811
    pages = {**PAGES, **page("霧帆もち亭", "Zulven"), **page("霧帆はる", "トソナ")}
    turns = [
        "霧帆をなぞる", "霧帆の雲雲", "霧帆亭からの雲雲", "霧帆もちは", "霧帆もち亭を",
        "霧帆もち亭を 霧帆", "霧帆はるの", "Zulvenの霧帆亭", "Zulven霧帆道", "Zulvens霧帆道",
        "Zulven-霧帆", "กขค霧帆", "霧帆2", "雲の霧", "Zulvenwood", "霧帆もち亭を見た",
    ]
    same_parts(vault_root, engine, tmp_path, packets, pages, turns)
