"""Frozen values of the search `more` tokens and the tie expansion digest, for a port to check itself against.

A change to a token's payload, its prefix, its base32 spelling, a request digest or the tie digest fails here
loudly. The same values stand as a table in `openspec/changes/page-through-search-results/design.md`.

A token's bytes also depend on the deflate build that compressed it (classic zlib and zlib-ng differ), so the
portable contract is the inflated payload: each frozen token must decode to its cursor and inflate to its payload,
and a token minted now must inflate to the same payload. The frozen tokens were minted by classic zlib 1.3.
"""

from __future__ import annotations

import base64
from types import MappingProxyType
from types import SimpleNamespace as Hit
from typing import Any

import pytest

from evermatter import category_ties
from evermatter import ranked_paging as rp
from evermatter import unit_listing as ul

UNICODE_PATH = "Insights/Naïve café — 港口 notes.md"
LIST_REQUEST = {"query": "", "categories": ["finding"], "limit": 2}
RANKED_REQUEST = {"query": "harbor", "limit": 2}
LIST_DIGEST = "a056bd2a4534e6c6"
RANKED_DIGEST = "a54ceca71187fdb8"
UNIT, PAGE, VALUE = "01966628f369", "627929219ab3", "79d47aaf857e"


def _payload(token: str, prefix: str) -> str:
    body = token.removeprefix(prefix).upper()
    return ul.inflate(base64.b32decode(body + "=" * (-len(body) % 8))).decode("ascii")


@pytest.mark.parametrize(("fields", "digest"), [
    (LIST_REQUEST, LIST_DIGEST),
    ({"query": "café 港口", "limit": 15}, "33b692fd1c1df588"),
    ({"categories": ["finding"], "widen_categories": True, "limit": 100}, "0dfc43348e4bfa91"),
])
def test_a_list_request_digest_is_frozen(fields: dict[str, Any], digest: str) -> None:
    assert ul.request_digest(fields) == digest


def test_a_ranked_request_digest_adds_its_switches_and_is_frozen() -> None:
    digest = rp.request_digest(RANKED_REQUEST, pack=False, graph=True, rerank=None, rerank_max_candidates=None,
                               explain=False)
    assert digest == RANKED_DIGEST


UL_VECTORS = [
    (ul.Cursor(2, "0123456789abcdef", (0, "2026-03-01", "Insights/Harbor tide log.md", 0)),
     '{"v":1,"r":"a056bd2a4534e6c6","p":2,"g":"0123456789abcdef","a":[0,"2026-03-01","Insights/Harbor tide log.md",0]}',
     "ul1.pdna3sknb2bdaeag2cvza3z55d2fp3ij4qgmnrmu2zfceyqkmfr3zo65x334ldvabakqdqwoy6smkotdwmpt2ca7argsqlkznfrz2p45f4jmpfa"
     "7fuc6drqezxnpo3d2k3gyn5z2sxt3mhvpklrvfo3njk4xwlpfgatrbx37p4u4yhpo"),
    (ul.Cursor(4, "0123456789abcdef", (0, "2026-03-01", UNICODE_PATH, 3)),
     '{"v":1,"r":"a056bd2a4534e6c6","p":4,"g":"0123456789abcdef",'
     '"a":[0,"2026-03-01","Insights/Na\\u00efve caf\\u00e9 \\u2014 \\u6e2f\\u53e3 notes.md",3]}',
     "ul1.pdnb3cjrclbcaeaax7bfytpu4dqdj7gayyhrqcyci62daousury7zo4m2xxoy7taqnqdjpbbibcm6y5w2f4xfqujihbqxawtgc2ytrus6n6dr5"
     "trjrmuvgyryictkwfu3qqxk2c2hpg7kpw5s25d7r3biwklfckkwh6l2v6dnli3qbqw3oncoijvh4l2to2hazg5p3ypjfxsoaq"),
    (ul.Cursor(100, "fedcba9876543210", (1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12), changed=True),
     '{"v":1,"r":"a056bd2a4534e6c6","p":100,"g":"fedcba9876543210",'
     '"a":[1,"0000-00-00","Patterns/Dockside mooring checklist.md",12],"c":1}',
     "ul1.pdnb3df3bybccfcep5stgnjkzmbcvni7mbxszwalvzsb6gbag3dh756gzgu6mzhgqm3vyl2q4dqklmldkbpjwqkhjmlael4wkifezla7ghiort"
     "5hum2xuuf5mtw6c3r4s2on2h7ov27lkwfwpk4gjgtlbkyvw4zongntu6sgtklvjw36buil3oqlcd7x676puase4"),
    (ul.Cursor(3, "0123456789abcdef", (0, "2026-02-11", "Insights/Quay sighting notes.md", 1), tier=1),
     '{"v":1,"r":"a056bd2a4534e6c6","p":3,"g":"0123456789abcdef",'
     '"a":[0,"2026-02-11","Insights/Quay sighting notes.md",1],"t":1}',
     "ul1.pdnb3dj3b3bdaeafv4jl26qdl37qbx4asinfc3dcmnjgaebwjaehc5zmxliuymi7xqijr4caqauopj5iyu5ghe47huehobcdza6svvwghk75t"
     "3tetjrtv5zibbduluck7ni6tenzxn62ss56ws5d4phfhx6hsklzfc3zn2xkdjaxyivux36p4adp4qqr6"),
    (ul.Cursor(7, "0123456789abcdef", (0, "2026-01-04", UNICODE_PATH, 42), changed=True, tier=0),
     '{"v":1,"r":"a056bd2a4534e6c6","p":7,"g":"0123456789abcdef",'
     '"a":[0,"2026-01-04","Insights/Na\\u00efve caf\\u00e9 \\u2014 \\u6e2f\\u53e3 notes.md",42],"c":1,"t":0}',
     "ul1.pdnb3dr3ckbdafcfw7bnyoxizpfqpsiontoiawee6baaxumridr3q5ztkt34yoon7vrehuakd4cei4v6d44fuz5m7dskd4cgnakkmesjwoy44n"
     "5hg33gtefrysehajife33dl2m2nry6o6lzjt33yhbpwfnyszg4urfhdxfzvw5jkso3gjplqodhyrkpgk6loj4a4uewn4fgtp4tchupob2vpqu4k"),
]


@pytest.mark.parametrize(("cursor", "payload", "token"), UL_VECTORS)
def test_a_list_token_has_a_frozen_payload_and_a_frozen_token_decodes_to_its_cursor(
    cursor: ul.Cursor, payload: str, token: str,
) -> None:
    assert _payload(ul.encode(cursor, LIST_DIGEST), "ul1.") == payload
    assert _payload(token, "ul1.") == payload
    assert ul.decode(token, LIST_DIGEST) == cursor


@pytest.mark.parametrize(("hit", "digest"), [
    (Hit(unit_ref="u-harbor-1", path="Insights/Harbor tide log.md"), UNIT),
    (Hit(unit_ref=None, path=UNICODE_PATH, dataset_value=False), PAGE),
    (Hit(unit_ref=None, path="Records/Harbor deliveries/rope.md", dataset_value=True), VALUE),
])
def test_a_ranked_hit_digest_is_frozen(hit: Hit, digest: str) -> None:
    assert rp._hit_digest(hit) == digest  # noqa: SLF001 - the frozen value is the private digest itself


RP_VECTORS = [
    (rp.Cursor(seen=(UNIT, PAGE)),
     '{"v":1,"r":"a54ceca71187fdb8","s":"01966628f369627929219ab3","p":0,"f":"","a":""}',
     "rp1.pdnblcvrbwadadaeo74turpmqbrwogzhsanicred3aovhppo5yp5y2euocrmdv3f5tbsxeowxf2ulqqvhkjyschlfrrmfvoytdghxcl4udsyig"
     "nhad76p7iagi6bgei"),
    (rp.Cursor(seen=(UNIT,), position=2, fingerprint="9cf5c8d43636feac", after=VALUE),
     '{"v":1,"r":"a54ceca71187fdb8","s":"01966628f369","p":2,"f":"9cf5c8d43636feac","a":"79d47aaf857e"}',
     "rp1.pdna3sjrb2acadaf2c57zgkbatnme3lkugz5drgfpb33xpxx4la4qcixa22fkw5gtsz3bt2dsbyao35zcpis4xvia6orq64ci52pgzrsnoqu"
     "fpwuei2zr65mvtvne6hb7ma2ajiype"),
    (rp.Cursor(seen=(PAGE, VALUE), position=1, fingerprint="105653023726b6cc", after=UNIT, changed=True),
     '{"v":1,"r":"a54ceca71187fdb8","s":"627929219ab379d47aaf857e","p":1,"f":"105653023726b6cc","a":"01966628f369","c":1}',
     "rp1.pdnb3cz3b2acadca57jntaiwnau3okkfm2rytc7r5y3k537tyagr2nzyugb5lyv3tmqdmwltgtmoacwmerfevkbwwlucyyvwlkkt35hrx4vse"
     "tevnnhjjblywb5uqc44kcmztwwkvsatz6xxanyosg4g"),
    (rp.Cursor(seen=(UNIT, PAGE, VALUE)),
     '{"v":1,"r":"a54ceca71187fdb8","s":"01966628f369627929219ab379d47aaf857e","p":0,"f":"","a":""}',
     "rp1.pdnblczzb2adadae76zhlcryq4o6on6okurza2aqp4tvjkyzzu7lquoj4fcilzoum43sckvsiyvxbofw62smyhgkrkwbyredazjgwulueqyvw"
     "jol3tuyd2q52y7gzmd73yhudxywqe"),
    (rp.Cursor(seen=(VALUE,), position=42, fingerprint="a354cb8bbd634f18", after=PAGE),
     '{"v":1,"r":"a54ceca71187fdb8","s":"79d47aaf857e","p":42,"f":"a354cb8bbd634f18","a":"627929219ab3"}',
     "rp1.pdnblsz5b2acadag2c5xym2lbnjmu3k2pztkhcml6hxmf6us67redjmabmkxnjbwtievdeozxuqoaxrm3kjzrtlszbmhjirgb2mdxrbvxs4poh"
     "gtuqowy4lgkflcmnmp7b7nodqys4"),
]


def test_a_ranking_fingerprint_is_frozen() -> None:
    assert rp._fingerprint([UNIT, PAGE, VALUE]) == "a354cb8bbd634f18"  # noqa: SLF001
    assert rp._fingerprint([PAGE, VALUE]) == "9cf5c8d43636feac"  # noqa: SLF001
    assert rp._fingerprint([UNIT]) == "105653023726b6cc"  # noqa: SLF001


@pytest.mark.parametrize(("cursor", "payload", "token"), RP_VECTORS)
def test_a_ranked_token_has_a_frozen_payload_and_a_frozen_token_decodes_to_its_cursor(
    cursor: rp.Cursor, payload: str, token: str,
) -> None:
    assert _payload(rp.encode(cursor, RANKED_DIGEST), "rp1.") == payload
    assert _payload(token, "rp1.") == payload
    assert rp.decode(token, RANKED_DIGEST) == cursor


@pytest.mark.parametrize(("expansion", "digest"), [
    (category_ties.Expansion(asked=("finding",)), "2cea6f8c38c55b35"),
    (category_ties.Expansion(asked=("finding",), added=("sighting",),
                             reasons=MappingProxyType({"sighting": "a kind of finding"})), "3d86387d96094d9c"),
    (category_ties.Expansion(asked=("goal",), added=("vision",),
                             reasons=MappingProxyType({"vision": "related to goal"})), "5dfd2da741854fac"),
    (category_ties.Expansion(asked=("café", "港口"), added=("naïve",),
                             reasons=MappingProxyType({"naïve": "a kind of café"})), "c3cf137da81cae0c"),
    # `left_out` is not part of the digest: the cut is said in the reply, and the tiers do not move with it.
    (category_ties.Expansion(asked=("direction", "level_2"), added=("menu_direction", "level_3"),
                             reasons=MappingProxyType({"menu_direction": "a kind of direction",
                                                       "level_3": "a kind of level_2"}), left_out=7),
     "d27591df19446d1b"),
])
def test_a_tie_expansion_digest_is_frozen(expansion: category_ties.Expansion, digest: str) -> None:
    assert expansion.digest() == digest
