"""One reading of a page's project declaration: the home project that scoping uses, and the membership."""

from __future__ import annotations

import gc

import pytest

from evermatter import project_membership


@pytest.mark.parametrize(
    ("frontmatter", "home", "membership"),
    [
        # The `project` key is the home, whatever else `projects` lists.
        ({"project": "alpha", "projects": ["beta"]}, "alpha", {"alpha", "beta"}),
        ({"project": " alpha ", "projects": [" ", "alpha"]}, "alpha", {"alpha"}),
        ({"project": [["alpha"]], "projects": ["beta"]}, "alpha", {"alpha", "beta"}),
        ({"project": "alpha"}, "alpha", {"alpha"}),
        # Without a usable `project`, one project in `projects` is the home.
        ({"projects": ["beta"]}, "beta", {"beta"}),
        ({"project": " ", "projects": ["beta"]}, "beta", {"beta"}),
        ({"project": False, "projects": ("beta",)}, "beta", {"beta"}),
        # No unambiguous home.
        ({"projects": ["beta", "gamma"]}, None, {"beta", "gamma"}),
        ({"project": ["alpha", "beta"], "projects": ["gamma"]}, None, {"alpha", "beta", "gamma"}),
        ({"project": [], "projects": []}, None, set()),
        ({}, None, set()),
    ],
)
def test_a_pages_home_project_survives_a_projects_list(frontmatter, home, membership) -> None:
    assert project_membership.single_project(frontmatter) == home
    assert project_membership.all_projects(frontmatter) == membership


def test_reading_the_projects_of_a_page_leaves_nothing_for_the_collector() -> None:
    """Catches a reader that keeps itself alive: each page read would leave objects until a full collection."""
    page = {"project": "alpha", "projects": ["beta", ["gamma"], 7]}
    gc.collect()
    gc.disable()
    try:
        for _ in range(50):
            assert project_membership.all_projects(page) == {"alpha", "beta", "gamma", "7"}
        assert gc.collect() < 50
    finally:
        gc.enable()
