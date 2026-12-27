"""Judge a save by a candidate core against Python's save, on everything that it stores and answers.

`cases` names the saves, `child` runs one twin of a fixture vault, `image` reads what a twin stored,
`compare` says how two twins differ and in which class, `doctored` proves that each kind of wrong core
is caught, `change_capture` finds the changed rows on a copy of a real store, and `report` writes the
result. The parts of `read_conformance` that serve a vault are used as they are.
"""
