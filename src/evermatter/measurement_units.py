"""Measurement units of Records number fields: a shipped pack that the vault overlay can extend.

A unit is vocabulary data (`measurement-units.yaml`): its exact `symbol`, the `quantity` it measures, and the
`factor` and `offset` that take a value to the quantity's reference unit. Code knows no unit and no quantity: it
compares quantities for equality and does exact rational arithmetic. A number or integer field declares one
canonical `unit`; a write names a value as `{value, unit}` in any unit of the same quantity, and `convert` gives
the number the field stores, rounded once by the one rule in `_round`.
"""

from __future__ import annotations

import difflib
import math
import sys
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation, localcontext
from fractions import Fraction
from pathlib import Path

from .vault import kb_root
from .vocabulary import registry

PACK = "measurement-units.yaml"
#: Digits kept below the source's last digit, converted: a conversion cannot know more than its source, but two more
#: keep a round trip through a coarser unit from losing what the source said.
EXTRA_DIGITS = 2
#: The most units an unknown unit's refusal offers as what the writer may have meant.
NEAR_MATCHES = 3
#: What a writer does with a unit that the vocabulary lacks; every refusal of an unknown unit ends with it.
ADD_UNIT = ("send the number alone in a field whose name says what it counts, or add the unit to the vault overlay "
            f"_Schema/{PACK} with its symbol, quantity, factor and offset")
#: What follows it for a unit with a slash or a "per", which may be an amount of money for each of something.
MONEY_FOR_EACH = ("; for an amount of money, send its three-letter code alone, such as USD, and put what it is for each "
                  "into the field's name, such as price_per_month")


class UnitError(ValueError):
    """A unit that cannot be used here: `code` names why, `candidates` the units a writer may have meant."""

    def __init__(self, code: str, reason: str, candidates: tuple[str, ...] = ()) -> None:
        super().__init__(reason)
        self.code, self.reason, self.candidates = code, reason, candidates


@dataclass(frozen=True, slots=True)
class Unit:
    key: str
    symbol: str
    quantity: str
    factor: Fraction
    offset: Fraction
    label: str
    aliases: tuple[str, ...]
    spellings: tuple[str, ...] = ()
    #: Whether the pack ships this unit, rather than the vault's overlay.
    shipped: bool = True

    @property
    def exact(self) -> tuple[str, ...]:
        """What names this unit only as written, case and all: its symbol and its other spellings."""
        return (self.symbol, *self.spellings)

    @property
    def names(self) -> set[str]:
        """What names this unit after folding: its key, its label and its aliases."""
        return _folded((self.key, self.label, *self.aliases))

    @property
    def written(self) -> set[str]:
        """The same names as they are written, in any case: a name such as `requests/s` keeps its sign."""
        return {name.casefold() for name in (self.key, self.label, *self.aliases)}

    @property
    def words(self) -> set[str]:
        """Each whole name and each whole word of a name, folded: `cup` is a word of `us-cup`."""
        named = (self.key, self.label, *self.aliases)
        return self.names | _folded(word for name in named for word in name.replace("-", " ").split())


def registry_path(root: Path) -> Path:
    return kb_root(root) / "_Schema" / "measurement-units.yaml"


def _rational(value: object, name: str) -> Fraction:
    if not isinstance(value, str):
        raise registry.RegistryError(f"INVALID_MEASUREMENT_UNIT: {name} is a rational written as text, such as \"1/1000\"")
    try:
        return Fraction(value.strip())
    except (ValueError, ZeroDivisionError):
        raise registry.RegistryError(
            f"INVALID_MEASUREMENT_UNIT: {name} {value!r} is not a rational such as \"1/1000\"") from None


def _short_text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip()) and value == value.strip() and len(value) <= 16


def _exact(entry: registry.Entry) -> tuple[str, ...]:
    spellings = entry.attributes.get("spellings") or ()
    return (entry.attributes.get("symbol"), *(spellings if isinstance(spellings, list) else ()))


def _named(text: str) -> str:
    """`text` folded as a name is, or "" when folding would drop more than case, spaces and the marks of a name.

    A dropped sign changes the meaning: `€/month` is a price for each month and no month, `metres²` is no length.
    """
    kept = all(mark.isascii() and mark.isalnum() or mark.isspace() or mark in "-_.,'’()" for mark in text)
    return registry.token(text) if kept else ""


def _folded(names) -> set[str]:
    return {token for token in map(_named, names) if token}


def _check(entry: registry.Entry, entries: Mapping[str, registry.Entry]) -> None:
    """One entry's own shape; `_Adapter` compares it with the others."""
    attributes = entry.attributes
    symbol, quantity, spellings = attributes.get("symbol"), attributes.get("quantity"), attributes.get("spellings", [])
    if not _short_text(symbol):
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: symbol is short text without surrounding spaces")
    if not isinstance(spellings, list) or not all(_short_text(spelling) for spelling in spellings):
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: spellings is a list of short texts, such as [mL]")
    if not isinstance(quantity, str) or not registry.token(quantity) or len(quantity) > 64:
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: quantity names what the unit measures, such as mass")
    if _rational(attributes.get("factor"), "factor") <= 0:
        raise registry.RegistryError("INVALID_MEASUREMENT_UNIT: factor is greater than zero")
    _rational(attributes.get("offset"), "offset")
    if _folded(entry.aliases) & set(map(_named, _exact(entry))):
        raise registry.RegistryError(
            f"INVALID_MEASUREMENT_UNIT: an alias of {entry.key} folds onto its own symbol or spelling, so every case "
            "variant of that symbol would match it; write the variant in spellings")


class _Answers:
    """What each unit answers to, folded once, so a load looks a unit's names up and never compares it with each other.

    A unit answers to its symbol and spellings only as written, so `mg` and `Mg` are two units, and to its key,
    label and aliases after folding. Two units overlap when one text could name both.
    """

    def __init__(self) -> None:
        self._exact: dict[str, str] = {}
        self._variants: dict[str, set[str]] = {}
        self._names: dict[str, set[str]] = {}

    @staticmethod
    def _of(entry: registry.Entry) -> tuple[tuple[str, ...], set[str]]:
        return _exact(entry), _folded((entry.key, entry.label, *entry.aliases))

    def add(self, entry: registry.Entry) -> None:
        exact, names = self._of(entry)
        for symbol in exact:
            self._exact[symbol] = entry.key
            self._variants.setdefault(_named(symbol), set()).add(entry.key)
        for name in names:
            self._names.setdefault(name, set()).add(entry.key)

    def symbols(self, entry: registry.Entry) -> set[tuple[str, str]]:
        """Each `(text, other unit)` whose exact symbol or spelling `entry` also has."""
        return {(symbol, self._exact[symbol]) for symbol in _exact(entry) if symbol in self._exact}

    def variants(self, entry: registry.Entry) -> set[tuple[str, str]]:
        """Each `(text, other unit)` where a name of one is a case variant of a symbol or spelling of the other."""
        exact, names = self._of(entry)
        return {(name, key) for name in names for key in self._variants.get(name, ())} | {
            (name, key) for name in map(_named, exact) if name for key in self._names.get(name, ())}

    def names(self, entry: registry.Entry) -> set[tuple[str, str]]:
        """Each `(text, other unit)` where both have the same folded name."""
        return {(name, key) for name in self._of(entry)[1] for key in self._names.get(name, ())}


#: The finding of a vault unit that answers to a text of a shipped unit, as the relation registry names it.
SHADOWED = "core_shadowed"


class _Adapter(registry.FixedPackAdapter):
    """The fixed-pack grammar, in which a newer pack never puts a vault's units out of force.

    A pack that grows can ship a unit that a saved overlay's unit overlaps. Both stay in force and readable by key,
    the vault's unit keeps the texts that both answer to (`resolve`), and the overlap is a `core_shadowed` warning. A
    vault row whose key the pack now ships stays in force under that key, because stored values were written with it.
    A new overlap in a save is the same finding as an error, which the generic gate refuses. A row that the rules
    refuse is a finding on its own key, and the other rows stay in force.
    """

    def _shipped(self) -> dict[str, registry.Entry]:
        entries = super()._shipped()
        answers = _Answers()
        for entry in entries.values():
            # A name may be a case variant of another shipped symbol: `resolve` refuses that symbol as ambiguous.
            if shared := answers.symbols(entry):
                raise RuntimeError(f"shipped pack {PACK} is invalid: {entry.key} shares {sorted(shared)}")
            answers.add(entry)
        return entries

    def parse(self, text: str | None, digest: str) -> registry.PackRegistry:
        typed = super().parse(text, digest)
        return registry.PackRegistry(typed.entries, tuple(
            {**finding, "severity": "warning"} if finding["code"] == SHADOWED else finding
            for finding in typed.findings))

    def parse_document(self, document: Mapping[str, object]) -> registry.PackRegistry:
        shipped = self._shipped()
        entries, findings = dict(shipped), []
        of_pack, of_vault = _Answers(), _Answers()
        for entry in shipped.values():
            of_pack.add(entry)

        def report(code: str, key: object, detail: str) -> None:
            findings.append({"code": code, "path": f"entries.{key}", "severity": "error", "detail": detail})

        for key, row in document["entries"].items():
            try:
                if not isinstance(key, str) or self.normalize_key(key) != key:
                    raise registry.RegistryError("INVALID_REGISTRY_KEY: overlay key is not canonical")
                entry = registry._patch(SPEC, key, row, None)  # noqa: SLF001
                _check(entry, entries)
                for text, other in sorted(of_vault.symbols(entry) | of_vault.variants(entry)):
                    raise registry.RegistryError(
                        f"INVALID_MEASUREMENT_UNIT: {key} answers to {text!r}, which is already a symbol, spelling or "
                        f"name of {other}; write a case variant of a symbol in spellings")
            except registry.RegistryError as error:
                report("invalid_registry_overlay", key, str(error))
                continue
            entries[key] = entry
            of_vault.add(entry)
            if key in shipped:
                report(SHADOWED, key, f"{key} is also a shipped unit; this vault's own row keeps the key, so stored "
                                      f"values keep their meaning; remove {key} to use the shipped unit")
            if entry.status != "active":
                continue
            overlaps = {(registry.token(text) or text, other) for text, other in
                        of_pack.symbols(entry) | of_pack.variants(entry) | of_pack.names(entry) if other != key}
            for text, other in sorted(overlaps):
                report(SHADOWED, key, f"{key} and the shipped unit {other} both answer to {text!r}, which names {key} "
                                      f"in this vault: use {other}, or give {key} names of its own; each stays "
                                      "readable by its key")
        try:
            registry.validate_replacements(SPEC, entries)
        except registry.RegistryError as error:
            findings.append({"code": "invalid_registry_overlay", "path": "entries", "severity": "error",
                             "detail": str(error)})
        return registry.PackRegistry(entries, tuple(findings))


SPEC = registry.RegistrySpec(
    name="measurement-units",
    stem="measurement-units",
    overlay=registry_path,
    adapter=_Adapter(PACK, lambda: SPEC, _check),
    fields=frozenset({"label", "description", "aliases", "status", "attributes"}),
    attributes=frozenset({"symbol", "quantity", "factor", "offset", "spellings"}),
    # Stored values were converted with these, so changing one would silently change what every stored value means.
    immutable=frozenset({"attributes.symbol", "attributes.quantity", "attributes.factor", "attributes.offset"}),
    # Agents meet units through a field's declaration and a refusal's candidates, not through the bootstrap.
    summarize_keys=False,
)


def _unit(entry: registry.Entry) -> Unit:
    attributes = entry.attributes
    return Unit(entry.key, attributes["symbol"], attributes["quantity"], _rational(attributes["factor"], "factor"),
                _rational(attributes["offset"], "offset"), entry.label or entry.key, tuple(entry.aliases),
                tuple(attributes.get("spellings") or ()), entry.origin == "pack")


def _in_scale(entries: Iterable[registry.Entry]) -> dict[str, Unit]:
    """Every unit by key, with a quantity that a vault measures on a scale of its own set apart from the shipped one.

    A vault may have made `mmHg` the reference unit of `pressure` before the pack shipped mmHg against the pascal.
    Its factors then say nothing about the shipped units, so the two never convert. The scale is the vault's own when
    one of its units is a reference and one contradicts the shipped unit that answers to the same symbol.
    """
    known = {entry.key: _unit(entry) for entry in entries}
    own = [item for item in known.values() if not item.shipped]
    references = {item.quantity for item in own if (item.factor, item.offset) == (1, 0)}
    if not references:
        return known
    pack = map(_unit, registry.load(SPEC, None).entries.values())
    shipped = {text: item for item in pack for text in item.exact}
    apart = {item.quantity for item in own for text in item.exact if item.quantity in references and text in shipped
             and shipped[text].quantity == item.quantity
             and (shipped[text].factor, shipped[text].offset) != (item.factor, item.offset)}
    return {key: replace(item, quantity=f"{item.quantity} on this vault's own scale")
            if not item.shipped and item.quantity in apart else item for key, item in known.items()}


def units(vault_root: Path | None) -> Mapping[str, Unit]:
    """Every active unit by key: the shipped pack and the vault's additions, which a writer may name.

    A refused overlay row leaves every other unit in force (the registry reports it as a finding), so a write never
    loses a unit because of another entry.
    """
    snapshot = registry.load(SPEC, vault_root)
    known = _in_scale(snapshot.entries.values())
    return {entry.key: known[entry.key] for entry in snapshot.active}


def held(vault_root: Path | None) -> Mapping[str, Unit]:
    """Every unit by key that a stored row may be in: the active ones, and those that the vault has deprecated."""
    entries = registry.load(SPEC, vault_root).entries
    known = _in_scale(entries.values())
    return {**units(vault_root), **{key: known[key] for key, entry in entries.items() if entry.status != "active"}}


def symbols(vault_root: Path | None) -> dict[str, str]:
    """The symbol of every unit in `held`, by key: what the read engine is given to write `shown` itself."""
    return {key: unit.symbol for key, unit in held(vault_root).items()}


def unit(vault_root: Path | None, key: str) -> Unit | None:
    """The unit with this key, also a deprecated one, or None."""
    return held(vault_root).get(key)


def shown(vault_root: Path | None, declared: Mapping[str, str]) -> dict[str, dict[str, str]]:
    """The reply members for `declared`, each returned name mapped to the unit key its field declares.

    `units` maps a name to its unit's symbol. A key the vocabulary no longer holds is never shown as a symbol: it
    goes to `unresolved_units`, so a reader sees an unknown unit and not a known one. Each member is left out when
    empty, and the vocabulary is read only when something declares a unit.
    """
    if not declared:
        return {}
    known = held(vault_root)
    symbols = {name: known[key].symbol for name, key in declared.items() if key in known}
    unresolved = {name: key for name, key in declared.items() if key not in known}
    return {**({"units": symbols} if symbols else {}), **({"unresolved_units": unresolved} if unresolved else {})}


def resolve(vault_root: Path | None, named: object, declared: Unit | None = None) -> Unit:
    """The unit that a writer names: an exact symbol or spelling first, then a key, label or alias after folding.

    A symbol never matches folded: `Mg` is not `mg`, and `K` is not `k`. A text that names two units is ambiguous and
    refused with both, never guessed. So is a shipped symbol that is also a name, or a whole word of one, of another
    shipped unit: the code `CUP` is as likely a cup. A text that a vault's unit and a shipped unit both answer to
    names the vault's, whose meaning a newer pack never changes. `declared` is the unit of the field that takes the
    value: its own names reach it there even when the vault has deprecated it, and a symbol that could mean it or
    another unit means it. An unknown unit is refused with the units whose names are spelled closest and with how to
    add one.
    """
    if not isinstance(named, str) or not named.strip():
        raise UnitError("UNIT_INVALID", "unit is a unit's symbol or name, such as \"g\" or \"gram\"")
    found = {**units(vault_root), **({} if declared is None else {declared.key: declared})}
    text = named.strip()
    symbols, answering = _answering(found, text)
    if len(symbols) > 1:
        if declared is not None and declared.key in symbols:
            return found[declared.key]
        raise UnitError("UNIT_AMBIGUOUS", f"unit {text!r} is the symbol of one unit and a name of another: write "
                                          f"the unit's name, {' or '.join(symbols)}", symbols)
    if len(matches := symbols or answering) == 1:
        return found[matches[0]]
    if matches:
        raise UnitError("UNIT_AMBIGUOUS", f"unit {text!r} could mean several units: name one by its symbol",
                        tuple(sorted(found[key].symbol for key in matches)))
    if amount := _amount(found, text):
        raise UnitError("UNIT_UNKNOWN", amount)
    near = _near(found, text, _named(text))
    # A symbol that would itself be refused as ambiguous is no way to write the unit, so its name stands alone.
    clear = {item.key for item in near if _answering(found, item.symbol)[0] == (item.key,)}
    # Closeness of spelling, not of meaning: the writer picks, so a calorie is never taken for a kilocalorie here.
    listed = ", ".join(f"{item.key} ({item.symbol})" if item.key in clear else item.key for item in near)
    meant = f"; the closest known units are {listed}" if near else ""
    money = MONEY_FOR_EACH if "/" in text or " per " in text else ""
    raise UnitError("UNIT_UNKNOWN", f"unit {text!r} is not a known unit{meant}; {ADD_UNIT}{money}",
                    tuple(item.symbol if item.key in clear else item.key for item in near))


def _answering(found: Mapping[str, Unit], text: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The keys of the units that `text` could name: as an exact symbol or spelling, and as anything they answer to.

    The first holds a second key only for a shipped symbol that is also a name of another shipped unit.
    """
    folded = _named(text)
    written = text.casefold()
    answering = [item for item in found.values()
                 if text in item.exact or folded and folded in item.names or written in item.written]
    answering = [item for item in answering if not item.shipped] or answering
    symbols = {item.key for item in answering if text in item.exact}
    if any(item.shipped for item in answering if item.key in symbols):
        symbols |= {item.key for item in found.values() if item.shipped and folded in item.words}
    return tuple(sorted(symbols)), tuple(item.key for item in answering)


def _amount(found: Mapping[str, Unit], text: str) -> str:
    """What to send in place of an amount of money for something, such as `€/month`, or "" for any other text.

    Money is what no other unit converts to. A speed is a quantity of its own, so `km/h` never becomes `km`.
    """
    signs = [mark for mark in text if unicodedata.category(mark) == "Sc"]
    head, slash, _ = text.replace(" per ", "/").partition("/")
    for part in (*signs, *([head.strip()] if slash else ())):
        symbols, answering = _answering(found, part)
        if len(symbols) < 2 and len(answering) == 1:
            only = found[answering[0]]
            if part in signs or only.shipped and sum(item.quantity == only.quantity for item in found.values()) == 1:
                return (f"unit {text!r} is more than a unit: send the unit {only.symbol} alone; what the amount is for "
                        "each goes into the field's name, such as price_per_month")
    if signs:
        return (f"unit {text!r} names no single currency: send its three-letter code, such as USD; what the amount is "
                "for each, if anything, goes into the field's name")
    return ""


def _near(found: Mapping[str, Unit], text: str, wanted: str) -> tuple[Unit, ...]:
    """The units closest to `text`, closest first: a name after folding, a symbol as it is written or in another case.

    A symbol is a short code, so most words would come close to one after folding: `years` means no Yemeni rial (YER).
    """
    if not wanted:
        return tuple(item for item in found.values() if text.casefold() in map(str.casefold, item.exact))[:NEAR_MATCHES]

    def closeness(item: Unit) -> float:
        names = (difflib.SequenceMatcher(None, wanted, name).ratio() for name in item.names)
        symbols = (1.0 if registry.token(symbol) == wanted else difflib.SequenceMatcher(None, text, symbol).ratio()
                   for symbol in item.exact)
        return max(*names, *symbols)

    scored = {item.key: closeness(item) for item in found.values()}
    near = sorted((key for key, score in scored.items() if score >= 0.6), key=lambda key: -scored[key])
    return tuple(found[key] for key in near[:NEAR_MATCHES])


def _source_decimal(value: object) -> Decimal:
    """The source value as written: a decimal string keeps its digits, a number reads through its shortest form.

    A float goes through `repr`, which is its shortest round-tripping decimal, never through `Fraction(float)`,
    which would carry the float's binary expansion as if the writer had said it.
    """
    if isinstance(value, bool):
        raise UnitError("UNIT_VALUE_INVALID", "value is a number")
    if isinstance(value, int):
        return _bounded(Decimal(value))
    if isinstance(value, float):
        if not math.isfinite(value):
            raise UnitError("UNIT_VALUE_INVALID", "value is a finite number")
        return _bounded(Decimal(repr(value)))
    if isinstance(value, str):
        try:
            parsed = Decimal(value.strip())
        except InvalidOperation:
            raise UnitError("UNIT_VALUE_INVALID", f"value {value!r} is not a decimal number") from None
        if not parsed.is_finite():
            raise UnitError("UNIT_VALUE_INVALID", "value is a finite number")
        return _bounded(parsed)
    raise UnitError("UNIT_VALUE_INVALID", "value is a number, or a decimal number written as text")


#: Bounds on a source value: past them exact arithmetic and the rounding context stop being cheap and exact. A
#: float's own range sits inside them, so only a decimal string can cross them.
MAX_SOURCE_DIGITS = 34
MAX_SOURCE_EXPONENT = 308


def _bounded(parsed: Decimal) -> Decimal:
    digits = parsed.as_tuple()
    if len(digits.digits) > MAX_SOURCE_DIGITS or abs(parsed.adjusted()) > MAX_SOURCE_EXPONENT or abs(
            digits.exponent) > MAX_SOURCE_EXPONENT + MAX_SOURCE_DIGITS:
        raise UnitError("UNIT_VALUE_INVALID", f"value has at most {MAX_SOURCE_DIGITS} digits and a magnitude "
                                              f"between 1e-{MAX_SOURCE_EXPONENT} and 1e{MAX_SOURCE_EXPONENT}")
    return parsed


def _step(value: Decimal) -> Fraction:
    """The step of the source value's last written digit: 1.713 steps by 0.001, 350 by 1, "1.50" by 0.01."""
    return Fraction(10) ** value.as_tuple().exponent


def _round(exact: Fraction, step: Fraction) -> Decimal:
    """`exact` rounded half-even to two digits below the order of `step`, the source's step in the target unit.

    One rule for every conversion: a value cannot be known finer than its source's last digit, and two more digits
    keep a round trip from losing what the source said. It reads the step, not significant digits, so an offset
    (°C to K) keeps the source's precision: 0 °C steps by 1 K and stores 273.15.
    """
    # The order of magnitude from the digits of the step's numerator and denominator, then exact comparisons: no
    # float, which over- or underflows at the bounds a source value may reach.
    magnitude = len(str(step.numerator)) - len(str(step.denominator))
    while step >= Fraction(10) ** (magnitude + 1):
        magnitude += 1
    while step < Fraction(10) ** magnitude:
        magnitude -= 1
    quantum = Decimal(1).scaleb(magnitude - EXTRA_DIGITS)
    with localcontext() as context:
        context.prec = 2 * (MAX_SOURCE_EXPONENT + MAX_SOURCE_DIGITS) + 20
        quotient = Decimal(exact.numerator) / Decimal(exact.denominator)
        return quotient.quantize(quantum, rounding=ROUND_HALF_EVEN).normalize()


def _stored_float(result: Decimal) -> float:
    """`result` as the float a number field stores, refused when it falls outside a float's normal range."""
    stored = float(result)
    if not math.isfinite(stored) or (result != 0 and abs(stored) < sys.float_info.min):
        raise UnitError("UNIT_VALUE_INVALID", "the converted value falls outside the range a number field holds; "
                                              "write it in a unit closer to the field's")
    return stored


@dataclass(frozen=True, slots=True)
class Conversion:
    """One converted value: what the row stores, and the receipt line that says where it came from."""

    stored: int | float
    source: str
    target: Unit
    from_unit: Unit

    @property
    def note(self) -> str:
        return f"stored {_shown(self.stored)} {self.target.symbol} from {self.source} {self.from_unit.symbol}"


def _shown(number: int | float) -> str:
    return format(Decimal(repr(number)) if isinstance(number, float) else Decimal(number), "f")


def convert(value: object, source: Unit, target: Unit, *, integer: bool = False) -> Conversion:
    """`value` in `source` as a number in `target`, rounded once by `_round`.

    The same unit converts nothing and keeps the value exactly as written. Another quantity is refused.
    """
    if source.quantity != target.quantity:
        raise UnitError(
            "UNIT_QUANTITY_MISMATCH",
            f"{source.symbol} measures {source.quantity}, and this field holds {target.quantity} in {target.symbol}; "
            "write it to a field of its own, which new_fields can add",
        )
    written = _source_decimal(value)
    if source.key == target.key:
        result = written
    else:
        exact = (Fraction(written) * source.factor + source.offset - target.offset) / target.factor
        result = _round(exact, _step(written) * source.factor / target.factor)
    if integer:
        if result != result.to_integral_value():
            raise UnitError("UNIT_FRACTION", f"{written} {source.symbol} is {result} {target.symbol}, "
                                             "which is not a whole number, and this field holds whole numbers")
        stored: int | float = int(result)
    else:
        stored = int(result) if result == result.to_integral_value() and abs(result) < 2**53 else _stored_float(result)
    return Conversion(stored, format(written, "f"), target, source)


def is_measured(value: object) -> bool:
    """Whether `value` has the shape of a measured value, `{value, unit}`: a format check, not a reading of it."""
    return isinstance(value, Mapping) and set(value) == {"value", "unit"}


def any_measured(values: object) -> bool:
    """Whether a row's values hold a measured value at the top level: only then does a write read the manifest."""
    return isinstance(values, Mapping) and any(is_measured(value) for value in values.values())


def convert_values(vault_root: Path | None, fields: Mapping[str, object], values: Mapping[str, object],
                   ) -> tuple[dict[str, object], tuple[str, ...]]:
    """`values` with every measured value of a unit-declaring field converted, and the receipt line of each.

    `fields` is the schema's fields by name (`FieldSpec`). A measured value aimed at a field that declares no unit
    is refused, since the stored number would lose its unit; an object field keeps its value as written. A null
    measured value stores null.
    """
    converted: dict[str, object] = dict(values)
    notes: list[str] = []
    for name, value in values.items():
        spec = fields.get(name)
        if not is_measured(value) or spec is None or getattr(spec, "type", None) not in ("number", "integer"):
            continue
        declared = getattr(spec, "unit", None)
        if declared is None:
            raise UnitError("UNIT_NOT_DECLARED", f"field {name} declares no unit, so it takes a bare number; to keep "
                                                 "this value with its unit, add a new field for it with `new_fields`, "
                                                 "which takes the unit from `{value, unit}`, since a field that holds "
                                                 "values never takes a unit")
        target = unit(vault_root, declared)
        if target is None:
            raise UnitError("UNIT_UNKNOWN", f"field {name} declares unit {declared!r}, which the vocabulary no longer holds")
        if value["value"] is None:
            converted[name] = None
            continue
        try:
            result = convert(value["value"], resolve(vault_root, value["unit"], target), target,
                             integer=spec.type == "integer")
        except UnitError as error:
            raise UnitError(error.code, f"field {name} holds {target.quantity} in {target.key} ({target.symbol}): "
                                        f"{error.reason}", error.candidates) from None
        converted[name] = result.stored
        if result.from_unit.key != target.key:
            notes.append(f"{name}: {result.note}")
    return converted, tuple(notes)
