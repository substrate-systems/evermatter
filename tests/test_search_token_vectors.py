"""Frozen values of the search `more` tokens and the tie expansion digest, for a port to check itself against.

A change to a token's payload, its prefix, its base32 spelling, a request digest or the tie digest fails here
loudly. The same values stand as a table in `openspec/changes/page-through-search-results/design.md`, D7.

A token is not compressed, so its bytes are the contract: each cursor encodes to its exact token, the token decodes
back to the cursor, and its base32 body decodes to the exact payload.
"""

from __future__ import annotations

import base64
import json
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
    return base64.b32decode(body + "=" * (-len(body) % 8)).decode("ascii")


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
     '{"a": [0, "2026-03-01", "Insights/Harbor tide log.md", 0], "g": "0123456789abcdef", "p": 2, "r": "a056bd2a45'
     '34e6c6", "v": 1}',
     'ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2imfzge33seb2gszdfebwg6zzonvscelbagbosyibcm4rduibc'
     'gaytemzugu3doobzmfrggzdfmyrcyibcoarduibsfqqce4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5rchiqdc7i'),
    (ul.Cursor(4, "0123456789abcdef", (0, "2026-03-01", UNICODE_PATH, 3)),
     '{"a": [0, "2026-03-01", "Insights/Na\\u00efve caf\\u00e9 \\u2014 \\u6e2f\\u53e3 notes.md", 3], "g": "0123456789ab'
     'cdef", "p": 4, "r": "a056bd2a4534e6c6", "v": 1}',
     'ul1.pmrgcir2ebntalbaeizdamrwfuydgljqgercyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembrgqqfy5jw'
     'muzgmxdvguzwkmzanzxxizltfzwwiirmeazv2lbaejtseoraeiydcmrtgq2tmnzyhfqwey3emvtcelbaejyceoragqwcaitsei5caitbga2t'
     'mytegjqtinjtgrstmyzweiwcaitwei5caml5'),
    (ul.Cursor(100, "fedcba9876543210", (1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12), changed=True),
     '{"a": [1, "0000-00-00", "Patterns/Dockside mooring checklist.md", 12], "c": 1, "g": "fedcba9876543210", "p":'
     ' 100, "r": "a056bd2a4534e6c6", "v": 1}',
     'ul1.pmrgcir2ebntclbaeiydambqfuydaljqgarcyibckbqxi5dfojxhgl2en5rww43jmrssa3lpn5zgs3thebrwqzldnnwgs43ufzwwiirm'
     'eaytexjmearggir2eaysyibcm4rduibcmzswiy3cme4tqnzwgu2dgmrrgarcyibcoarduibrgaycyibcoirduibcmeydkntcmqzgcnbvgm2g'
     'kntdgyrcyibcoyrduibrpu'),
    (ul.Cursor(3, "0123456789abcdef", (0, "2026-02-11", "Insights/Quay sighting notes.md", 1), tier=1),
     '{"a": [0, "2026-02-11", "Insights/Quay sighting notes.md", 1], "g": "0123456789abcdef", "p": 3, "r": "a056bd'
     '2a4534e6c6", "t": 1, "v": 1}',
     'ul1.pmrgcir2ebntalbaeizdamrwfuydeljrgercyibcjfxhg2lhnb2hgl2rovqxsidtnftwq5djnztsa3tporsxgltnmqrcyibrluwcaith'
     'ei5cairqgezdgnbvgy3tqolbmjrwizlgeiwcaitqei5camzmearheir2eargcmbvgzrgimtbgq2tgndfgzrtmirmearhiir2eaysyibcoyrd'
     'uibrpu'),
    (ul.Cursor(7, "0123456789abcdef", (0, "2026-01-04", UNICODE_PATH, 42), changed=True, tier=0),
     '{"a": [0, "2026-01-04", "Insights/Na\\u00efve caf\\u00e9 \\u2014 \\u6e2f\\u53e3 notes.md", 42], "c": 1, "g": "012'
     '3456789abcdef", "p": 7, "r": "a056bd2a4534e6c6", "t": 0, "v": 1}',
     'ul1.pmrgcir2ebntalbaeizdamrwfuydcljqgqrcyibcjfxhg2lhnb2hgl2omfohkmbqmvthmzjamnqwmxdvgaygkojalr2tembrgqqfy5jw'
     'muzgmxdvguzwkmzanzxxizltfzwwiirmea2dexjmearggir2eaysyibcm4rduibcgaytemzugu3doobzmfrggzdfmyrcyibcoarduibxfqqc'
     'e4rchiqceyjqgu3gezbsme2dkmzumu3ggnrcfqqce5bchiqdalbaej3ceoragf6q'),
]


@pytest.mark.parametrize(("cursor", "payload", "token"), UL_VECTORS)
def test_a_list_token_is_frozen_byte_for_byte_and_decodes_to_its_cursor(
    cursor: ul.Cursor, payload: str, token: str,
) -> None:
    assert ul.encode(cursor, LIST_DIGEST) == token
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
     '{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab3", "v": 1}',
     'rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembrhe3dmnrs'
     'hbtdgnrzgyzdoojshezdcolbmizselbaej3ceoragf6q'),
    (rp.Cursor(seen=(UNIT,), position=2, fingerprint="9cf5c8d43636feac", after=VALUE),
     '{"a": "79d47aaf857e", "f": "9cf5c8d43636feac", "p": 2, "r": "a54ceca71187fdb8", "s": "01966628f369", "v": 1}',
     'rp1.pmrgcir2eardoolegq3wcylgha2tozjcfqqcezrchiqceoldmy2wgodegqztmmzwmzswcyzcfqqce4bchiqdelbaejzceoraejqtkndd'
     'mvrwcnzrge4doztemi4celbaejzseoraeiydcojwgy3deodggm3dsirmearhmir2eayx2'),
    (rp.Cursor(seen=(PAGE, VALUE), position=1, fingerprint="105653023726b6cc", after=UNIT, changed=True),
     '{"a": "01966628f369", "c": 1, "f": "105653023726b6cc", "p": 1, "r": "a54ceca71187fdb8", "s": "627929219ab379'
     'd47aaf857e", "v": 1}',
     'rp1.pmrgcir2eardamjzgy3dmmrymyztmojcfqqceyzchiqdclbaejtceoraeiytanjwguztamrtg4zdmyrwmnrselbaejyceoragewcaits'
     'ei5caitbgu2ggzldme3tcmjyg5tgiyryeiwcaittei5cairwgi3tsmrzgiytsylcgm3tszbug5qwczrygu3wkirmearhmir2eayx2'),
    (rp.Cursor(seen=(UNIT, PAGE, VALUE)),
     '{"a": "", "f": "", "p": 0, "r": "a54ceca71187fdb8", "s": "01966628f369627929219ab379d47aaf857e", "v": 1}',
     'rp1.pmrgcir2earcelbaejtceoraeircyibcoarduibqfqqce4rchiqceyjvgrrwky3bg4ytcobxmzsgeobcfqqce4zchiqcembrhe3dmnrs'
     'hbtdgnrzgyzdoojshezdcolbmiztoolegq3wcylgha2tozjcfqqce5rchiqdc7i'),
    (rp.Cursor(seen=(VALUE,), position=42, fingerprint="a354cb8bbd634f18", after=PAGE),
     '{"a": "627929219ab3", "f": "a354cb8bbd634f18", "p": 42, "r": "a54ceca71187fdb8", "s": "79d47aaf857e", "v": 1'
     '}',
     'rp1.pmrgcir2eardmmrxhezdsmrrhfqwemzcfqqcezrchiqceyjtgu2ggyrymjrginrtgrtdcobcfqqce4bchiqdimrmearheir2eargcnju'
     'mnswgyjxgeytqn3gmrrdqirmearhgir2eardoolegq3wcylgha2tozjcfqqce5rchiqdc7i'),
]


def test_a_ranking_fingerprint_is_frozen() -> None:
    assert rp._fingerprint([UNIT, PAGE, VALUE]) == "a354cb8bbd634f18"  # noqa: SLF001
    assert rp._fingerprint([PAGE, VALUE]) == "9cf5c8d43636feac"  # noqa: SLF001
    assert rp._fingerprint([UNIT]) == "105653023726b6cc"  # noqa: SLF001


@pytest.mark.parametrize(("cursor", "payload", "token"), RP_VECTORS)
def test_a_ranked_token_is_frozen_byte_for_byte_and_decodes_to_its_cursor(
    cursor: rp.Cursor, payload: str, token: str,
) -> None:
    assert rp.encode(cursor, RANKED_DIGEST) == token
    assert _payload(token, "rp1.") == payload
    assert rp.decode(token, RANKED_DIGEST) == cursor


_BASE32 = "abcdefghijklmnopqrstuvwxyz234567"


def _respelled(token: str) -> dict[str, str]:
    """`token` spelled in ways that decode to the same bytes, none of which encode writes."""
    prefix, body = token[:4], token[4:]
    # The last character's lowest bit lies past the payload's last byte whenever the body's bits do not fill it.
    assert len(body) * 5 % 8 and not _BASE32.index(body[-1]) & 1
    return {
        "upper case": prefix + body.upper(),
        "one upper-case letter": prefix + body[:-1] + body[-1].upper(),
        "padding": prefix + body + "=" * (-len(body) % 8),
        "a set unused bit": prefix + body[:-1] + _BASE32[_BASE32.index(body[-1]) | 1],
    }


@pytest.mark.parametrize("spelling", ["upper case", "one upper-case letter", "padding", "a set unused bit"])
@pytest.mark.parametrize(("module", "token", "digest"), [
    pytest.param(ul, UL_VECTORS[0][2], LIST_DIGEST, id="ul1"),
    pytest.param(rp, RP_VECTORS[0][2], RANKED_DIGEST, id="rp1"),
])
def test_a_token_decodes_only_in_the_spelling_that_encode_writes(
    module: Any, token: str, digest: str, spelling: str,
) -> None:
    respelled = _respelled(token)[spelling]
    assert respelled != token and _payload(respelled, token[:4]) == _payload(token, token[:4])
    with pytest.raises(ul.cli_ops.OpError) as refused:
        module.decode(respelled, digest)
    assert refused.value.code == "INVALID_CONTINUATION"
    assert refused.value.message.startswith("more is not a value that search_memory returned")


def _token_of(prefix: str, raw: bytes) -> str:
    """A token in the spelling encode writes, around any payload bytes."""
    return prefix + base64.b32encode(raw).decode("ascii").rstrip("=").lower()


#: Payloads that read as the same cursor, or one a decoder could take, but that encode never writes.
_UNWRITTEN: dict[str, Any] = {
    "compact separators": lambda text: json.dumps(json.loads(text), sort_keys=True, separators=(",", ":")).encode(),
    "keys out of order": lambda text: json.dumps(dict(reversed(json.loads(text).items()))).encode(),
    "an extra key": lambda text: json.dumps({**json.loads(text), "x": 1}, sort_keys=True).encode(),
    "a duplicate key": lambda text: text.replace("{", '{"v": 1, ', 1).encode(),
    "whitespace": lambda text: f" {text.replace('{', '{ ', 1)}\n".encode(),
    "a version of true": lambda text: text.replace('"v": 1', '"v": true').encode(),
    "a version of 1.0": lambda text: text.replace('"v": 1', '"v": 1.0').encode(),
    "a changed mark of 0": lambda text: json.dumps({**json.loads(text), "c": 0}, sort_keys=True).encode(),
    "a needless escape": lambda text: text.replace('"r": "a', '"r": "\\u0061', 1).encode(),
    "UTF-16": lambda text: text.encode("utf-16-le"),
    "a byte order mark": lambda text: b"\xef\xbb\xbf" + text.encode(),
}
#: A tier in another number form, which only a widened list's cursor carries.
_UNWRITTEN_TIER: dict[str, Any] = {
    "a tier of 0.0": lambda text: text.replace('"t": 0', '"t": 0.0', 1).encode(),
}
_TIERED = next(vector for vector in UL_VECTORS if '"t": 0' in vector[1])
#: The same for a payload with escaped characters, which only a list's key carries.
_UNWRITTEN_ESCAPES: dict[str, Any] = {
    "an escape in upper-case hex": lambda text: text.replace("\\u00ef", "\\u00EF", 1).encode(),
    "a character left unescaped": lambda text: json.dumps(json.loads(text), sort_keys=True, ensure_ascii=False).encode(),
}


@pytest.mark.parametrize(("module", "vector", "digest", "form"), [
    *(pytest.param(ul, UL_VECTORS[0], LIST_DIGEST, form, id=f"ul1-{form}") for form in _UNWRITTEN),
    *(pytest.param(ul, UL_VECTORS[1], LIST_DIGEST, form, id=f"ul1-{form}") for form in _UNWRITTEN_ESCAPES),
    *(pytest.param(ul, _TIERED, LIST_DIGEST, form, id=f"ul1-{form}") for form in _UNWRITTEN_TIER),
    *(pytest.param(rp, RP_VECTORS[0], RANKED_DIGEST, form, id=f"rp1-{form}") for form in _UNWRITTEN),
])
def test_a_token_decodes_only_from_the_payload_bytes_that_encode_writes(
    module: Any, vector: tuple[Any, str, str], digest: str, form: str,
) -> None:
    """Catches a decoder that takes any JSON once its base32 is right: each form here is one it took."""
    _, payload, token = vector
    raw = {**_UNWRITTEN, **_UNWRITTEN_ESCAPES, **_UNWRITTEN_TIER}[form](payload)
    assert raw != payload.encode("ascii") and json.loads(raw)["r"] == digest
    with pytest.raises(ul.cli_ops.OpError) as refused:
        module.decode(_token_of(token[:4], raw), digest)
    assert refused.value.code == "INVALID_CONTINUATION"
    assert refused.value.message.startswith("more is not a value that search_memory returned")


@pytest.mark.parametrize("module", [ul, rp], ids=["ul1", "rp1"])
def test_a_token_past_the_payload_bound_is_refused_before_it_is_decoded(
    module: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Catches a decoder without its size bound: a token that encode wrote, but longer than any page mints,
    must be refused without decoding its body."""
    if module is ul:
        cursor: Any = ul.Cursor(1, "0123456789abcdef", (0, "2026-03-01", "Notes/" + "a" * 18000 + ".md", 0))
    else:
        cursor = rp.Cursor(seen=tuple(f"{index:012x}" for index in range(1400)))
    token, digest = module.encode(cursor, "a" * 16), "a" * 16
    assert len(token) - 4 > ul._MAX_BODY_CHARS
    decoded: list[str] = []
    real = base64.b32decode
    monkeypatch.setattr(ul.base64, "b32decode", lambda text: decoded.append(text) or real(text))
    with pytest.raises(ul.cli_ops.OpError) as refused:
        module.decode(token, digest)
    assert refused.value.code == "INVALID_CONTINUATION" and decoded == []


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
