"""Meta-path aliases for the import names that this package used to have.

`install("exomem")` makes `exomem` and every `exomem.<submodule>` the SAME module objects as
`evermatter` and `evermatter.<submodule>`. A `__path__`-sharing shim would load each submodule a
second time under the old name: two module instances, subtly divergent state (caches, locks,
sqlite handles). `src/exomem` and `src/kb_mcp` call this one implementation.
"""

import importlib
import importlib.abc
import importlib.util
import sys

_REAL_PACKAGE = "evermatter"


class _AliasLoader(importlib.abc.Loader):
    """Hands back the already-imported evermatter module object under the old name."""

    def __init__(self, real_name: str) -> None:
        self._real_name = real_name
        self._real_spec = None

    def create_module(self, spec):
        module = importlib.import_module(self._real_name)
        self._real_spec = module.__spec__
        return module

    def exec_module(self, module) -> None:
        # The import system has just set `module.__spec__` to the alias's spec. The real spec goes back:
        # with the alias spec, `__spec__.parent` differs from `__package__`, so every relative import
        # that the module runs later raises a DeprecationWarning, and a reload looks up the old name.
        module.__spec__ = self._real_spec

    def _real(self):
        return importlib.util.find_spec(self._real_name)

    def get_code(self, fullname):
        # runpy (`python -m exomem.<module>`) needs the code object of the real module.
        return self._real().loader.get_code(self._real_name)

    def get_filename(self, fullname):
        # runpy copies the spec's origin into the program's `__file__`; with no origin it is None.
        return self._real().origin

    def is_package(self, fullname) -> bool:
        real = self._real()
        return bool(real and real.submodule_search_locations)


class _AliasFinder(importlib.abc.MetaPathFinder):
    """Routes `<old>[.X]` to the `evermatter[.X]` module object."""

    def __init__(self, old: str) -> None:
        self.old = old

    def find_spec(self, fullname, path=None, target=None):
        if fullname != self.old and not fullname.startswith(self.old + "."):
            return None
        real = _REAL_PACKAGE + fullname[len(self.old):]
        if importlib.util.find_spec(real) is None:
            return None
        return importlib.util.spec_from_loader(fullname, _AliasLoader(real))


def install(old: str) -> None:
    """Make `old` and each `old.<submodule>` resolve to the evermatter module objects."""
    if not any(isinstance(finder, _AliasFinder) and finder.old == old for finder in sys.meta_path):
        sys.meta_path.insert(0, _AliasFinder(old))
    sys.modules[old] = importlib.import_module(_REAL_PACKAGE)  # `old` itself is the evermatter package
