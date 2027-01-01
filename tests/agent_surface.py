"""The surface of an agent that holds the MCP tools, for a module that imports the fixture.

Nothing binds a surface in a direct Python call, so a recall there names the grouped calls of REST and the CLI.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from evermatter import capabilities, server_rest


@pytest.fixture(autouse=True)
def read_by_an_agent() -> Iterator[None]:
    with capabilities.active_surface(capabilities.for_agent(server_rest.surface())):
        yield
