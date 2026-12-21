"""Distractor pages for a continuity case, generated at run time from a seed.

The planted vault is an invented working mix: mostly coding-session recaps and screenshots of screens, each filed in
the last day or two, and none of them about the subject of a continuity case. The generator returns the steps that plant them (``continuity_arm.py``
runs the steps through the arm's own writers), so no fixture page is committed and the same seed always plants the
same vault.

The topics below are invented and sit far from every continuity case's subject (food, evenings, sleep, training, a
product's architecture). They are the generator's own material, not a reading of any user's words.
"""

from __future__ import annotations

import datetime as dt
import random

from membench.ids import child_seed

#: Hours back from the case's as-of moment that a distractor may be dated: two days of other work around the case's pages.
SPREAD_HOURS = 48
#: Share of the pages that are screenshots; the rest are coding-session recaps.
SCREENSHOT_SHARE = 0.3
#: Every generated step's id starts with this, so a reader can tell a distractor from a page the case planted.
ID_PREFIX = "distractor-"
#: Share of all the pages that carry a domain: a small minority, so grouping by domain cannot find a case's pages. An
#: Episode has no domain field in the product, so the screenshots carry every one: each screenshot's own chance is this
#: share over the screenshot share.
DOMAIN_SHARE = 1 / 14
#: Invented fixture weights over keys of the shipped domains pack (``vocabulary/packs/core/domains.yaml``): mostly
#: software. No code branches on them. Domains are open, so capture files a key the pack lacks under a folder of its
#: own; shipped keys keep each distractor filed where a working vault's own pages are.
_DOMAINS = {"software": 5, "business": 1, "equipment": 1}

_SERVICES = (
    "billing worker",
    "webhook relay",
    "export job",
    "search sidebar",
    "login form",
    "queue consumer",
    "report builder",
    "sync daemon",
    "cache layer",
    "audit trail",
)
_WORK = (
    "retry the failed batch",
    "split the long migration",
    "rename the config keys",
    "cut the cold-start time",
    "move the timeouts into settings",
    "replace the hand-written parser",
    "add a dry-run flag",
    "drop the unused endpoint",
    "pin the build image",
    "log the slow query",
)
_FINDINGS = (
    "the second attempt succeeded after the lock cleared",
    "two callers shared one connection",
    "the test passed only in a fixed order",
    "the fixture reused a stale token",
    "the default was never read",
    "the retry doubled the writes",
    "the schema allowed an empty value",
    "the handler returned before the write",
)
_DECISIONS = (
    "keep the old endpoint until the next release",
    "run the job nightly, not hourly",
    "return an error, never a partial result",
    "store the timestamps in UTC",
    "leave the cache off for now",
    "ship the flag off by default",
)
_SCREENS = (
    "terminal with a failing test run",
    "browser tab on an internal dashboard",
    "pull request diff in the review tool",
    "chat thread about a deploy window",
    "spreadsheet of build times",
    "calendar view of the release week",
    "log viewer filtered to errors",
    "settings page for an API key rotation",
)


def generate(seed: int, count: int, now: dt.datetime) -> list[dict]:
    """``count`` steps that plant coding-session recaps and screenshot Sources, dated over the two days before ``now``.

    ``now`` is the moment of the case's turn. A step's ``age_hours`` is its distance back from it, so a page's place in
    the vault's recency order is the same on every day the case runs, and a page's own stated time is always within the
    last two days of the run. Titles carry that time, so no two pages share one.
    """
    moment = now
    rng = random.Random(child_seed(seed, "continuity-distractors", count))
    steps = []
    for number in range(count):
        age = round(rng.uniform(0.0, SPREAD_HOURS), 2)
        stated = (moment - dt.timedelta(hours=age)).strftime("%Y-%m-%d %H:%M")
        service = rng.choice(_SERVICES)
        if rng.random() < SCREENSHOT_SHARE:
            screen = rng.choice(_SCREENS)
            domain = (
                rng.choices(list(_DOMAINS), weights=list(_DOMAINS.values()))[0]
                if rng.random() < DOMAIN_SHARE / SCREENSHOT_SHARE
                else None
            )
            steps.append(
                {
                    **({"domain": domain} if domain else {}),
                    "id": f"{ID_PREFIX}{number:03d}",
                    "op": "source",
                    "title": f"Screenshot {stated} ({number:03d}): {screen}",
                    "source_kind": "screenshot",
                    "content": f"Screenshot taken {stated}. {screen.capitalize()}, open on the {service}. "
                    f"Visible: {rng.choice(_FINDINGS)}.",
                    "age_hours": age,
                }
            )
        else:
            work = rng.sample(_WORK, 2)
            steps.append(
                {
                    "id": f"{ID_PREFIX}{number:03d}",
                    "op": "episode",
                    "subject": f"Coding session {stated} ({number:03d}): the {service}",
                    "summary": f"Worked on the {service}: {work[0]}.",
                    "worked_on": [f"{work[0]} in the {service}", f"{work[1]} in the {service}"],
                    "decided": [rng.choice(_DECISIONS)],
                    "open": [f"check that {rng.choice(_FINDINGS)}"],
                    "age_hours": age,
                }
            )
    return steps
