"""A served lead's links reach the pages a turn needs: a collection the lead names.

The vault is invented. A lead that links many plain pages used to lose its link to a collection manifest to the
five-link cap, so the collection's rows were never reachable from the lead.
"""

from pathlib import Path

import pytest
from test_context_catalogue import _page
from test_task_context_links import LEAD_BODY, _discover, _lead, _linked
from test_working_set_index import _seed_structure

from evermatter import working_set

DEPOT = "Knowledge Base/Records/Depot Stock/_collection.md"


def test_a_link_to_a_collection_survives_the_cap_ahead_of_plain_links(vault: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _seed_structure(vault)
    plain = [_linked(vault, f"site-note-{index}") for index in range(working_set.TASK_LINKS_PER_CANDIDATE + 1)]
    # Authored last, so authoring order alone would cut it.
    lead = _page(vault, "alignment-visit", body=LEAD_BODY + "\n" + "".join(
        f"- [[{rel.removesuffix('.md')}]]\n" for rel in [*plain, DEPOT]
    ))
    links = _lead(_discover(vault, monkeypatch), lead)["links"]
    assert len(links) == working_set.TASK_LINKS_PER_CANDIDATE
    assert links[0]["title"] == "Depot stock" and links[0]["tier"] == 2
    assert all(link["tier"] == 3 for link in links[1:])
