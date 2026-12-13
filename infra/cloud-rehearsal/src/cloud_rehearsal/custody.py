"""The standalone custody root's location across the stored state-home rename."""

PRODUCT_STATE_NAMES = ("evermatter", "exomem")
CONTAINER_STATE_HOME = "/data/host/.local/state"


def custody_root_candidates(state_home: str = CONTAINER_STATE_HOME) -> tuple[str, ...]:
    """The only supported custody-root locations, new state-home spelling first."""
    return tuple(f"{state_home}/{name}/standalone-host-control-v1" for name in PRODUCT_STATE_NAMES)


def probe_source(state_home: str = CONTAINER_STATE_HOME) -> str:
    """Python source for a one-line probe run inside a cell container."""
    return (
        f"custody_roots={list(custody_root_candidates(state_home))!r};"
        "custody_root=next((p for p in custody_roots if os.path.exists(p)),custody_roots[0]);"
    )
