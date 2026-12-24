"""The cases of a binding: a repository or a folder that is listed on a project of the registry. `cases` adds them to its own.

Another writer gives the registry the form that a person could have written, so each case begins with an observation on
which that writer comes in. The sessions that recall are those of the repository and of the folder that were bound.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from .cases import GOVERNED, READ, TIDE, Case, Edit, Step, _observe

BIND, UNBIND = "schema.bind_project", "schema.unbind_project"
_PAGE = "_Schema/project-keys.yaml"
# A binding that changes nothing is no save: the engine says so and Python answers it, which `score` takes for a fault of
# the run. `native/test_schema_binding.py` compares those. The previews here show the state that such a call finds.
#: The entry of the fixture's own project, which ends the page.
_ENTRY = '  harbor:\n    folder: "Harbor"\n    category: uncategorized\n'
_LANTERN, _KITE = "example.org/tools/lantern", "example.org/tools/kite"
_URL = f"https://{_LANTERN}.git"
_USER = "keeper:" + "oar"
_FOLDER, _DRIVE = "/srv/work/my lantern", "D:\\example\\my lantern"
#: The key of `_FOLDER`, as a session in it sends it.
_KEY = "7427024b5b2cd2ef0575d2e8"
_GOALS = ("---\ntype: profile\nstatus: active\ntopics: [cooking]\n---\n\n# Harbor goals\n\n"
          "- [rule] Check the lamp oil before the evening round. ^oil\n")


def _say(operation: str, expect: str = READ, meanwhile: Sequence[Edit] = (), **arguments: Any) -> Step:
    # The reply names no row and no page, which `SAVED` asks for. The rows are compared as those of any step.
    return Step("manage_memory", {"operation": operation, "detail": "full", "arguments": arguments}, expect, meanwhile=meanwhile)


def _bind(target: str, project: str = "harbor", expect: str = READ, meanwhile: Sequence[Edit] = ()) -> Step:
    return _say(BIND, expect, meanwhile, project=project, target=target)


def _unbind(target: str, expect: str = READ, meanwhile: Sequence[Edit] = ()) -> Step:
    return _say(UNBIND, expect, meanwhile, target=target)


def _preview(target: str, project: str | None = None, expect: str = READ) -> Step:
    return Step("inspect_memory", {"operation": "schema.preview_binding", "arguments": {
        "target": target, **({} if project is None else {"project": project})}}, expect)


def _written(number: int, new: str, old: str = _ENTRY, *more: Edit) -> Step:
    """Another writer writes ``new`` in place of ``old``, or of the fixture's entry, in the registry."""
    return _observe(TIDE, f"The harbor's registry was put in order, round {number}.", meanwhile=(Edit(_PAGE, old, new), *more))


def _entry(fields: str = "", folder: str = "Harbor") -> str:
    return f'  harbor:\n    folder: "{folder}"\n{fields}'


def _sessions() -> tuple[Step, ...]:
    """What a session of the repository and one of the folder is told of the project's goals."""
    turn = {"turn": "Mend the gate of the shed"}
    return (Step("recall_context", {**turn, "repositories": [_URL]}, READ), Step("recall_context", {**turn, "workspace": _KEY}, READ))


_DOMAIN = "    domain: cooking\n"
_COMMENTS = _entry(f"    # what we build\n    repositories:\n      # first\n      - {_KITE}  # the kite\n\n      - {_URL}  # the lamp\n"
                   f"      # last\n    # behind\n{_DOMAIN}")

CASES: tuple[Case, ...] = (
    Case("schema_memory/binding", (
        _written(1, _entry(_DOMAIN), _ENTRY, Edit("Harbor goals", None, _GOALS)), *_sessions(),
        _preview(_URL, "harbor"), _bind(_URL), *_sessions(),
        _preview("git@example.org:tools/lantern.git", "harbor"), _preview(_URL),
        _bind(_FOLDER), *_sessions(), _bind(_DRIVE), _bind(_KITE), _bind(f"ssh://keeper@{_KITE.replace('/', ':22/', 1)}2"),
        _unbind(f"https://{_USER}@{_KITE.replace('/', ':8443/', 1)}2"),
        _unbind(_URL), _unbind(f"{_FOLDER}/"), *_sessions(), _unbind(_DRIVE),
        _unbind(_KITE), _preview(_KITE), _written(2, _ENTRY, _entry(_DOMAIN)),
    )),
    Case("schema_memory/binding_no_domain", (
        _bind(_URL), _bind(_FOLDER, "work"), *_sessions(), _bind(_KITE, "personal"),
        _unbind(_URL), _unbind(_FOLDER), _unbind(_KITE),
    )),
    Case("schema_memory/binding_forms", (
        _written(1, _COMMENTS), _bind("example.org/tools/oar"), _unbind(_URL), _unbind(_KITE), _unbind("example.org/tools/oar"),
        _written(2, _entry(f"    repositories: [{_URL}, '{_KITE}']  # both\n    workspaces:  # none yet\n"), 
                 _entry(f"    # what we build\n      # last\n    # behind\n{_DOMAIN}")),
        _bind("example.org/tools/oar"), _bind(_FOLDER), _unbind(_LANTERN), _unbind(_FOLDER), _unbind(_KITE), _unbind("example.org/tools/oar"),
        _written(3, _entry(f"    repositories: {_LANTERN}\n    workspaces: []"), _entry()), _bind(_FOLDER), _bind(_KITE),
        _unbind(_LANTERN), _unbind(_KITE), _unbind(_FOLDER), _written(4, _ENTRY, _entry()),
    )),
    Case("schema_memory/binding_line_ends", (
        _written(1, _entry(f"    repositories:\n    - {_KITE}").replace("\n", "\r\n")), _bind(_URL), _unbind(_KITE), _bind(_FOLDER),
        _unbind(_URL), _unbind(_FOLDER), _written(2, _ENTRY, '  harbor:\r\n    folder: "Harbor"\r\n'),
    )),
    Case("schema_memory/binding_two_projects", (
        _written(1, f"  work:\n    folder: Work\n    repositories:\n      - {_URL}\n      - {_KITE}\n    category: domain\n",
                 "  work:\n    folder: Work\n    category: domain\n"),
        _written(2, _entry(f"    repositories: [{_LANTERN}]\n")),
        _bind(_URL, expect="REPOSITORY_LISTED_ELSEWHERE"), _preview(_URL), _unbind(_URL), _bind(_URL),
        _bind(_KITE, expect="REPOSITORY_LISTED_ELSEWHERE"), _unbind(_KITE), _unbind(_URL),
        _written(3, _ENTRY, _entry()),
    )),
    # Another writer changes the registry between the plan and the commit.
    Case("schema_memory/binding_meanwhile", (
        _bind(_URL, meanwhile=(Edit(_PAGE, _ENTRY, _entry(f"    repositories:\n      - {_KITE}\n")),)),
        _unbind(_URL, meanwhile=(Edit(_PAGE, f"      - {_KITE}\n", ""),)),
        _bind(_URL, meanwhile=(Edit(_PAGE, "  work:\n    folder: Work\n", f"  work:\n    repositories: [{_LANTERN}]\n    folder: Work\n"),),
              expect="REPOSITORY_LISTED_ELSEWHERE"),
        _bind(_FOLDER, meanwhile=(Edit(_PAGE, "  harbor:\n", "  haven:\n"),), expect="PROJECT_UNKNOWN"),
        _bind(_FOLDER, "haven", meanwhile=(Edit("log", "\n---\n", "\n---\n\n## [2026-03-01] another | ice\n\nAn invented entry.\n\n"),)),
        _unbind(_FOLDER), _written(4, _ENTRY, _entry().replace("harbor", "haven")), _written(5, "", f"    repositories: [{_LANTERN}]\n"),
    )),
    # What Python alone words, saves or answers.
    Case("schema_memory/binding_refused", (
        _bind("notes.d/atlas", expect="TARGET_UNRECOGNISED"), _unbind("lantern", expect="TARGET_UNRECOGNISED"),
        _bind(_URL, "kite", expect="PROJECT_UNKNOWN"), _bind("/srv/höhle"), _unbind("/srv/höhle"),
        _written(1, _entry("    about: >-\n      a harbor\n")), _bind(_URL), _unbind(_URL),
        _written(2, '  harbor: {folder: "Harbor"}\n', _entry("    about: >-\n      a harbor\n")), _bind(_URL, expect="PROJECT_ENTRY_SHAPE"),
        _written(3, "  harbor: [\n", '  harbor: {folder: "Harbor"}\n'), _unbind(_URL, expect="PROJECT_REGISTRY_UNREADABLE"),
        _written(4, _ENTRY, "  harbor: [\n"),
    ), python="Python refuses such a binding, or the engine does not read the page or the target for sure"),
    Case("schema_memory/binding_governed", (
        _bind(_URL), _unbind(_URL),
    ), GOVERNED, python="the engine gives a binding back in a vault with an access policy"),
)
