"""The saves of a text as a file of its own. The names of the files are out of alphabetical order on purpose."""

from __future__ import annotations

from typing import Any

from .cases import SAVED, Case, Step, _episode

_CAPTION = "The tide table hung by the door. It was read each morning."
_LONG = "Each lamp was trimmed at dusk and its wick was measured \N{ANCHOR} " * 8


def _keep(name: str, text: str, *, scope: str = "Harbor watch", category: str = "Lamp logs", expect: str = SAVED,
          **more: Any) -> Step:
    return Step("save_evidence", {"scope": scope, "category": category, "name": name, "text": text, **more}, expect)


CASES = (
    Case("save_evidence/plain_text", (
        _keep("wick-count.txt", "Nine wicks were counted\r\n\r\nand two were wet \N{WAVING BLACK FLAG}\ufe0f\n\n\n"),
        _keep("bell-watch.log", "02:10 bell rung twice\n"),  # a second file of the folder
        _keep("Tide table.html", "<html><body><p>High water at six</p></body></html>\n", scope="Pier office"),
        _keep("anchor-notes.htm", "<p>No line ends this", category="Rope store"),
        _keep("keeper's rope.txt", "The second rope\n", category="Rope & tar"),
        _keep("Tide \N{EM DASH} \N{CJK UNIFIED IDEOGRAPH-6E2F}.TXT", "Low water at noon\n"),
        _keep("oar-hire.text", " \n", scope="harbor", category="logs"),
    )),
    Case("save_evidence/described", (
        _keep("tide-table.txt", "High water at six\n", description=_CAPTION),
        _keep("letter-copy.txt", "Dear keeper, the oil is late\n",
              description="The letter of Dr. Kelp on the 3. Mai asks for oil. It has two pages.\n\nIt was found in the rope store."),
        _keep("wick-order.log", "wicks: 40\n", title="  Order of   new wicks ", description=f"  {_LONG}\n"),
        _keep("fog-hours.txt", "Fog for nine hours\n", title="Hours: of \"fog\" # counted"),
        _keep("bell-rope.txt", "The rope is worn\n", description="Worn rope", title="   "),
        _keep("night-list.txt", "Two boats\n", detail="full", description="Boats at anchor!\nSeen by night? Yes."),
    )),
    Case("save_evidence/domain", (
        _keep("mast-check.txt", "The mast is sound\n", domain="equipment"),
        _keep("lamp-check.txt", "The lamp is sound\n", domain="unheard harbor craft"),
    )),
    Case("save_evidence/after_a_source", (  # the index pages now count a folder of sources, which this save leaves alone
        _episode("Mooring talk", "The moorings were counted twice.", worked_on=["Counted the moorings"]),
        _keep("mooring-count.txt", "Nineteen moorings\n", category="Mooring counts"),
        _keep("mooring-rope.log", "rope: 12\n", category="Mooring counts", description="Rope for the moorings, 3 coils."),
    )),
    # What the engine gives back, each for one reason. Python then saves, cleans or refuses. A file named like a page and
    # bytes that a page holds already stand in the tests of `source/evidence.rs`: the first makes Python note the database's
    # size, which is not the same after a save of the core, and the second makes no row that proves the answer.
    Case("save_evidence/given_back", (
        _keep("wind-log.csv", "hour,wind\n1,8\n"),
        _keep("mooring-list", "Nine buoys\n"),
        _keep("buoy:list.txt", "Ten buoys\n"),
        _keep("empty-page.txt", ""),
        _keep("private-hours.txt", "Told in trust\n", sensitivity=["health"]),
        _keep("first-count.txt", "Twelve buoys\n"),
        _keep("first-count.txt", "Thirteen buoys\n", expect="ARTIFACT_EXISTS"),  # taken
        _keep("First-Count.txt", "Fourteen buoys\n", expect="ARTIFACT_EXISTS"),  # taken but for the case
        _keep("late-count.txt", "Fifteen buoys\n", scope="harbor-watch"),  # the scope in another spelling
        _keep("bell #2.txt", "The second bell\n"),  # Python's page names the file unquoted, and YAML reads a comment there
        _keep("key-note.txt", "password: hunter2hunter2hunter2\n"),
        # The text of neither caption holds a key or a card number, and the title that Python makes of it does.
        _keep("cut-caption.txt", "Seven keys\n", description="pier-" * 20 + "AKIA" + "Z7Q2" * 4 + "WINCH"),
        _keep("lined-caption.txt", "Eight keys\n", description="Winch 4111\n1111\n1111\n1111 stands"),
        _keep("long-title.txt", "Sixteen buoys\n", title="buoy " * 30, expect="INVALID_ARGUMENT"),
        _keep("linked-note.txt", "Seventeen buoys\n", description="Counted for [[Tide log]] at dawn"),
    )),
)
